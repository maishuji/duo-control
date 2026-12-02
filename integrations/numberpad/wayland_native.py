"""Read-only native Wayland registry discovery for the optional backend.

Only ``wl_display`` and ``wl_registry`` are used. This module never binds a
seat, keyboard, pointer, xdg-shell object, or input event source. It is an
identity/protocol discovery boundary, not a Wayland input implementation.
"""

from __future__ import annotations

import ctypes
import ctypes.util
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import math
import os
import re
import select
import time


class WaylandNativeError(RuntimeError):
    """Raised when the bounded native Wayland registry probe cannot run safely."""


class WaylandDisplayEventPump:
    """Dispatch one bounded batch of prepared events on a selected display."""

    def __init__(self, library, *,
                 select_fn: Callable[..., tuple[list[int], list[int], list[int]]] = select.select,
                 clock: Callable[[], float] = time.monotonic):
        required = (
            "wl_display_prepare_read", "wl_display_read_events",
            "wl_display_cancel_read", "wl_display_dispatch_pending",
            "wl_display_flush",
        )
        if any(not callable(getattr(library, name, None)) for name in required):
            raise TypeError("Wayland display event API required")
        if not callable(select_fn) or not callable(clock):
            raise TypeError("select and monotonic clock callbacks required")
        self._library = library
        self._select = select_fn
        self._clock = clock

    def wait_for_events(self, display, fd: int, *, timeout: float) -> bool:
        """Wait for and dispatch events; return false only on bounded timeout."""
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 < timeout <= 2.0):
            raise ValueError("bounded positive Wayland display timeout required")
        if type(fd) is not int or fd < 0:
            raise ValueError("valid Wayland display file descriptor required")
        deadline = self._clock() + timeout
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return False
            if self._library.wl_display_prepare_read(display) != 0:
                if self._library.wl_display_dispatch_pending(display) < 0:
                    raise WaylandNativeError("Wayland pending event dispatch failed")
                continue
            prepared = True
            try:
                if self._library.wl_display_flush(display) < 0:
                    raise WaylandNativeError("Wayland display flush failed")
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return False
                try:
                    readable, _writable, exceptional = self._select(
                        [fd], [], [fd], remaining,
                    )
                except InterruptedError:
                    continue
                if exceptional:
                    raise WaylandNativeError("Wayland display descriptor failed")
                if not readable:
                    return False
                read_result = self._library.wl_display_read_events(display)
                prepared = False
                if read_result < 0:
                    raise WaylandNativeError("Wayland display event read failed")
                if self._library.wl_display_dispatch_pending(display) < 0:
                    raise WaylandNativeError("Wayland pending event dispatch failed")
                return True
            finally:
                if prepared:
                    self._library.wl_display_cancel_read(display)


@dataclass(frozen=True, slots=True)
class WaylandGlobal:
    """One compositor-advertised global registry entry."""

    name: int
    interface: str
    version: int


@dataclass(frozen=True, slots=True)
class WaylandRegistrySnapshot:
    """Read-only registry evidence captured from one compositor connection."""

    display: str
    globals: tuple[WaylandGlobal, ...]

    def interfaces(self, interface: str) -> tuple[WaylandGlobal, ...]:
        """Return globals with an exact protocol interface name."""
        if type(interface) is not str or not interface:
            raise ValueError("non-empty Wayland interface required")
        return tuple(item for item in self.globals if item.interface == interface)


_GLOBAL_RE = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True, slots=True)
class WaylandNativeKeymapSnapshot:
    """One compositor-delivered XKB keymap blob for a selected seat."""

    display: str
    seat_global: WaylandGlobal
    format: int
    keymap: bytes
    sha256: str


class _WlInterface(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("version", ctypes.c_int),
        ("method_count", ctypes.c_int),
        ("methods", ctypes.c_void_p),
        ("event_count", ctypes.c_int),
        ("events", ctypes.c_void_p),
    ]


class NativeWaylandRegistry:
    """Capture registry metadata without binding any compositor-owned input."""

    def __init__(self, library=None):
        if library is None:
            name = ctypes.util.find_library("wayland-client")
            if not name:
                raise WaylandNativeError("libwayland-client is unavailable")
            try:
                library = ctypes.CDLL(name)
            except OSError as error:
                raise WaylandNativeError("cannot load libwayland-client") from error
        self._library = library
        self._configure()

    def capture(self, display: str | None = None) -> WaylandRegistrySnapshot:
        """Connect, round-trip the registry once, then disconnect immediately."""
        if display is not None and (type(display) is not str or not display or len(display) > 256):
            raise ValueError("bounded Wayland display name required")
        display_bytes = display.encode() if display is not None else None
        connection = self._library.wl_display_connect(display_bytes)
        if not connection:
            raise WaylandNativeError("Wayland display connection failed")
        globals_seen: list[WaylandGlobal] = []
        callback_errors: list[str] = []
        callbacks = self._callbacks(globals_seen, callback_errors)
        registry = None
        try:
            registry_interface = _WlInterface.in_dll(
                self._library, "wl_registry_interface",
            )
            registry = self._get_registry(connection)
            if not registry:
                raise WaylandNativeError("Wayland registry acquisition failed")
            listener = (ctypes.c_void_p * 2)(
                ctypes.cast(callbacks[0], ctypes.c_void_p),
                ctypes.cast(callbacks[1], ctypes.c_void_p),
            )
            result = self._library.wl_proxy_add_listener(
                registry, listener, ctypes.c_void_p(),
            )
            if result != 0:
                raise WaylandNativeError("Wayland registry listener installation failed")
            if self._library.wl_display_roundtrip(connection) < 0:
                raise WaylandNativeError("Wayland registry roundtrip failed")
            if callback_errors:
                raise WaylandNativeError(callback_errors[0])
            result = tuple(sorted(globals_seen, key=lambda item: item.name))
            if not result:
                raise WaylandNativeError("Wayland registry returned no globals")
            return WaylandRegistrySnapshot(display or "default", result)
        finally:
            self._library.wl_display_disconnect(connection)

    def capture_keymap(self, display: str | None = None) -> WaylandNativeKeymapSnapshot:
        """Bind one advertised seat, receive only its initial keymap, then close.

        The keyboard proxy is created solely to obtain compositor-owned keymap
        data. Keyboard key/enter/leave/modifier callbacks are installed as
        inert sinks and no surface or pointer proxy is created.
        """
        connection = self._connect(display)
        globals_seen: list[WaylandGlobal] = []
        callback_errors: list[str] = []
        registry_callbacks = self._callbacks(globals_seen, callback_errors)
        try:
            registry = self._get_registry(connection)
            listener = (ctypes.c_void_p * 2)(
                ctypes.cast(registry_callbacks[0], ctypes.c_void_p),
                ctypes.cast(registry_callbacks[1], ctypes.c_void_p),
            )
            if self._library.wl_proxy_add_listener(registry, listener, ctypes.c_void_p()) != 0:
                raise WaylandNativeError("Wayland registry listener installation failed")
            if self._library.wl_display_roundtrip(connection) < 0:
                raise WaylandNativeError("Wayland registry roundtrip failed")
            if callback_errors:
                raise WaylandNativeError(callback_errors[0])
            seats = [item for item in globals_seen if item.interface == "wl_seat"]
            if len(seats) != 1:
                raise WaylandNativeError("exactly one advertised Wayland seat is required")
            seat_global = seats[0]
            seat_interface = _WlInterface.in_dll(self._library, "wl_seat_interface")
            seat = self._library.wl_proxy_marshal_flags(
                registry, 0, ctypes.byref(seat_interface),
                min(seat_global.version, 7), 0, seat_global.name,
                seat_interface.name, min(seat_global.version, 7), None,
            )
            if not seat:
                raise WaylandNativeError("Wayland seat bind failed")
            keymap_state = {"format": None, "data": None, "error": None}
            seat_callbacks = self._seat_callbacks()
            seat_listener = (ctypes.c_void_p * 2)(
                ctypes.cast(seat_callbacks[0], ctypes.c_void_p),
                ctypes.cast(seat_callbacks[1], ctypes.c_void_p),
            )
            if self._library.wl_proxy_add_listener(seat, seat_listener, ctypes.c_void_p()) != 0:
                raise WaylandNativeError("Wayland seat listener installation failed")
            keyboard_interface = _WlInterface.in_dll(self._library, "wl_keyboard_interface")
            keyboard = self._library.wl_proxy_marshal_flags(
                seat, 1, ctypes.byref(keyboard_interface),
                min(seat_global.version, 7), 0, None,
            )
            if not keyboard:
                raise WaylandNativeError("Wayland keyboard bind failed")
            keyboard_callbacks = self._keyboard_callbacks(keymap_state)
            keyboard_listener = (ctypes.c_void_p * 6)(
                *(ctypes.cast(callback, ctypes.c_void_p) for callback in keyboard_callbacks)
            )
            if self._library.wl_proxy_add_listener(keyboard, keyboard_listener, ctypes.c_void_p()) != 0:
                raise WaylandNativeError("Wayland keyboard listener installation failed")
            if self._library.wl_display_roundtrip(connection) < 0:
                raise WaylandNativeError("Wayland keymap roundtrip failed")
            if keymap_state["error"]:
                raise WaylandNativeError(keymap_state["error"])
            if keymap_state["data"] is None:
                raise WaylandNativeError("Wayland compositor did not deliver an initial keymap")
            data = keymap_state["data"]
            return WaylandNativeKeymapSnapshot(
                display or "default", seat_global, keymap_state["format"], data,
                hashlib.sha256(data).hexdigest(),
            )
        finally:
            self._library.wl_display_disconnect(connection)

    def _connect(self, display):
        if display is not None and (type(display) is not str or not display or len(display) > 256):
            raise ValueError("bounded Wayland display name required")
        connection = self._library.wl_display_connect(display.encode() if display else None)
        if not connection:
            raise WaylandNativeError("Wayland display connection failed")
        return connection

    def _get_registry(self, connection):
        registry_interface = _WlInterface.in_dll(self._library, "wl_registry_interface")
        return self._library.wl_proxy_marshal_flags(
            connection, 1, ctypes.byref(registry_interface), 1, 0, None,
        )

    def _seat_callbacks(self):
        capability_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)
        name_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)
        return capability_type(lambda *_args: None), name_type(lambda *_args: None)

    @staticmethod
    def _keyboard_callbacks(state):
        keymap_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_int32, ctypes.c_uint32,
        )
        enter_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_void_p,
        )
        leave_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        )
        key_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        )
        modifiers_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        )
        repeat_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32,
        )

        def keymap(_data, _keyboard, format_value, fd, size):
            if format_value != 1 or size == 0 or size > 4 * 1024 * 1024:
                state["error"] = "unsupported or oversized Wayland XKB keymap"
                try:
                    os.close(fd)
                except OSError:
                    pass
                return
            try:
                # Some compositors deliver a seekable memfd with a non-zero
                # inherited offset; reset only the private keymap descriptor.
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                except OSError:
                    pass
                chunks = bytearray()
                deadline = time.monotonic() + 1.0
                while len(chunks) < size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        state["error"] = "Wayland XKB keymap read timed out"
                        return
                    ready, _, _ = select.select([fd], [], [], remaining)
                    if not ready:
                        state["error"] = "Wayland XKB keymap fd was not readable"
                        return
                    chunk = os.read(fd, min(64 * 1024, size - len(chunks)))
                    if not chunk:
                        state["error"] = (
                            f"Wayland XKB keymap was truncated ({len(chunks)}/{size} bytes)"
                        )
                        return
                    chunks.extend(chunk)
                state["format"] = format_value
                state["data"] = bytes(chunks)
            except OSError as error:
                state["error"] = f"Wayland XKB keymap read failed: {error}"
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass

        return (
            keymap_type(keymap),
            enter_type(lambda *_args: None),
            leave_type(lambda *_args: None),
            key_type(lambda *_args: None),
            modifiers_type(lambda *_args: None),
            repeat_type(lambda *_args: None),
        )

    def _configure(self):
        required = (
            "wl_display_connect", "wl_display_disconnect", "wl_display_roundtrip",
            "wl_proxy_add_listener", "wl_proxy_marshal_flags",
            "wl_display_prepare_read", "wl_display_read_events",
            "wl_display_cancel_read", "wl_display_dispatch_pending",
            "wl_display_flush",
        )
        if any(not hasattr(self._library, name) for name in required):
            raise WaylandNativeError("libwayland-client lacks the required registry API")
        self._library.wl_display_connect.argtypes = [ctypes.c_char_p]
        self._library.wl_display_connect.restype = ctypes.c_void_p
        self._library.wl_display_disconnect.argtypes = [ctypes.c_void_p]
        self._library.wl_display_disconnect.restype = None
        self._library.wl_proxy_marshal_flags.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_WlInterface),
            ctypes.c_uint32, ctypes.c_uint32,
        ]
        self._library.wl_proxy_marshal_flags.restype = ctypes.c_void_p
        # The generated wl_display_get_registry wrapper is an inline function;
        # capture it through the public marshal primitive and wl_registry symbol.
        self._library.wl_display_roundtrip.argtypes = [ctypes.c_void_p]
        self._library.wl_display_roundtrip.restype = ctypes.c_int
        self._library.wl_proxy_add_listener.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
        ]
        self._library.wl_proxy_add_listener.restype = ctypes.c_int
        self._library.wl_display_prepare_read.argtypes = [ctypes.c_void_p]
        self._library.wl_display_prepare_read.restype = ctypes.c_int
        self._library.wl_display_read_events.argtypes = [ctypes.c_void_p]
        self._library.wl_display_read_events.restype = ctypes.c_int
        self._library.wl_display_cancel_read.argtypes = [ctypes.c_void_p]
        self._library.wl_display_cancel_read.restype = None
        self._library.wl_display_dispatch_pending.argtypes = [ctypes.c_void_p]
        self._library.wl_display_dispatch_pending.restype = ctypes.c_int
        self._library.wl_display_flush.argtypes = [ctypes.c_void_p]
        self._library.wl_display_flush.restype = ctypes.c_int

    @staticmethod
    def _callbacks(globals_seen, callback_errors):
        global_cb_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_uint32,
        )
        remove_cb_type = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        )

        def global_cb(_data, _registry, name, interface, version):
            try:
                decoded = interface.decode("ascii")
            except (AttributeError, UnicodeDecodeError):
                callback_errors.append("Wayland registry interface is not ASCII")
                return
            if (not _GLOBAL_RE.fullmatch(decoded) or version < 1
                    or name > 0xFFFFFFFF):
                callback_errors.append("Wayland registry entry is malformed")
                return
            globals_seen.append(WaylandGlobal(name, decoded, version))

        def remove_cb(_data, _registry, _name):
            # Removal cannot affect this one-shot snapshot after roundtrip; the
            # next selected lifetime must capture a fresh registry instead.
            return None

        return global_cb_type(global_cb), remove_cb_type(remove_cb)
