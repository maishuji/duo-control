"""Explicit selected-owner composition of touch geometry and X11 keymap evidence.

This boundary is intentionally not wired to the driver input writer. It requires
caller-supplied runtime/device/display identities and permanently retires both
sources after any failed capture; it does not authenticate the X server session.
"""

import math
from dataclasses import dataclass
from threading import Lock

from .dispatcher import MAX_GENERATION
from .layout_profile import LayoutProfile, validate_layout_profile
from .linux_geometry import TouchpadGeometrySnapshot
from .source_identity import DeviceIdentity
from .x11_keymap import X11KeymapError, X11RuntimeKeymapSnapshot
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX


@dataclass(frozen=True, slots=True)
class SelectedLayoutSnapshot:
    """One indivisible, selected-lifetime geometry/keymap mapping generation."""

    instance: str
    lifetime: str
    keyboard: DeviceIdentity
    display: str
    generation: int
    geometry: TouchpadGeometrySnapshot
    keymap: X11RuntimeKeymapSnapshot
    evdev_codes: tuple[tuple[str, tuple[int, ...]], ...]


class SelectedLayoutRuntime:
    """Own and validate the composed layout evidence for one runtime lifetime.

    Geometry is re-read on refresh so device replacement is detected even when no
    X11 keymap notification occurred. A mapping or geometry change publishes only
    a complete new immutable snapshot. The owner never emits input or releases keys.
    """

    def __init__(self, identity, keyboard: DeviceIdentity, touchpad: DeviceIdentity,
                 profile: LayoutProfile, display: str, *, geometry_provider,
                 keymap_monitor):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance and lifetime required")
        if type(keyboard) is not DeviceIdentity or type(touchpad) is not DeviceIdentity:
            raise TypeError("selected keyboard and touchpad DeviceIdentity required")
        if keyboard == touchpad:
            raise ValueError("selected keyboard and touchpad must be distinct")
        validate_layout_profile(profile)
        if (touchpad.vendor, touchpad.product) != (profile.vendor_id, profile.product_id):
            raise ValueError("touchpad does not match the reviewed layout profile")
        if (type(display) is not str or not display or len(display) > 256
                or not display.isprintable() or any(char.isspace() for char in display)):
            raise ValueError("explicit bounded X11 display identity required")
        if not callable(geometry_provider):
            raise TypeError("callable identity-bound geometry provider required")
        if (not all(callable(getattr(keymap_monitor, method, None))
                    for method in ("start", "next_snapshot", "close"))
                or not isinstance(getattr(type(keymap_monitor), "current", None), property)):
            raise TypeError("startable X11 keymap monitor required")
        self._identity, self._keyboard, self._touchpad = identity, keyboard, touchpad
        self._profile, self._display = profile, display
        self._geometry_provider, self._monitor = geometry_provider, keymap_monitor
        self._lock = Lock()
        self._refresh_lock = Lock()
        self._started = self._closed = False
        self._current: SelectedLayoutSnapshot | None = None
        self._staged: SelectedLayoutSnapshot | None = None
        self._geometry_signature = None
        self._fingerprint = None
        self._generation = 0

    @property
    def binding(self):
        """Return the immutable selected-runtime/device/profile/display binding."""
        return (self._identity, self._keyboard, self._touchpad, self._profile, self._display)

    @property
    def current(self) -> SelectedLayoutSnapshot:
        with self._lock:
            if not self._started or self._closed or self._current is None:
                raise ValueError("selected layout runtime has no active snapshot")
            return self._current

    def start(self, *, timeout: float = 1.0) -> SelectedLayoutSnapshot:
        self._validate_timeout(timeout)
        with self._lock:
            if self._started or self._closed:
                raise ValueError("selected layout runtime cannot be restarted")
        complete = False
        try:
            keymap = self._monitor.start(timeout=timeout)
            geometry = self._geometry_provider(timeout=timeout)
            snapshot = self._compose(geometry, keymap)
            with self._lock:
                if self._closed:
                    raise ValueError("selected layout runtime was retired during startup")
                self._publish(snapshot)
                published = self._current
                if published is None:
                    raise ValueError("selected layout snapshot publication failed")
                self._started = True
            complete = True
            return published
        finally:
            if not complete:
                self.close()

    def prepare_refresh(self, *, timeout: float = 1.0,
                        wait_timeout: float = 0.25) -> SelectedLayoutSnapshot | None:
        """Capture a changed composite generation without publishing it.

        Callers may retain the current snapshot while contacts/owned keys are live,
        then commit this staged candidate only after their own quiescent gate passes.
        Any evidence error retires the complete source pair.
        """
        self._validate_timeout(timeout)
        self._validate_timeout(wait_timeout)
        with self._lock:
            if not self._started or self._closed or self._current is None:
                raise ValueError("selected layout runtime is not active")
        if not self._refresh_lock.acquire(blocking=False):
            raise ValueError("selected layout refresh is already in progress")
        complete = False
        try:
            changed = self._monitor.next_snapshot(timeout=wait_timeout)
            geometry = self._geometry_provider(timeout=timeout)
            keymap = self._monitor.current
            if changed is not None and (type(changed) is not X11RuntimeKeymapSnapshot
                                       or changed != keymap):
                raise X11KeymapError("keymap monitor published inconsistent change evidence")
            candidate = self._compose(geometry, keymap)
            with self._lock:
                if self._closed or not self._started or self._current is None:
                    raise ValueError("selected layout runtime was retired during refresh")
                previous = self._current.keymap
                if ((keymap.fingerprint == previous.fingerprint
                     and keymap.generation != previous.generation)
                        or (keymap.fingerprint != previous.fingerprint
                            and keymap.generation <= previous.generation)):
                    raise X11KeymapError("keymap content generation did not advance consistently")
                signature = self._geometry_signature_for(geometry)
                differs = (keymap.fingerprint != self._fingerprint
                           or signature != self._geometry_signature)
                if not differs:
                    self._staged = None
                    complete = True
                    return None
                if self._generation == MAX_GENERATION:
                    raise ValueError("selected layout generation exhausted")
                staged = SelectedLayoutSnapshot(
                    candidate.instance, candidate.lifetime, candidate.keyboard,
                    candidate.display, self._generation + 1, candidate.geometry,
                    candidate.keymap, candidate.evdev_codes,
                )
                self._staged = staged
                complete = True
                return staged
        finally:
            self._refresh_lock.release()
            if not complete:
                self.close()

    def _publish_staged(self, candidate: SelectedLayoutSnapshot) -> SelectedLayoutSnapshot:
        """Publish exactly the staged object after the owner's lifecycle gate."""
        with self._lock:
            if (not self._started or self._closed or self._current is None
                    or candidate is not self._staged):
                raise ValueError("layout candidate is stale, foreign, or no longer staged")
            if candidate.generation != self._current.generation + 1:
                raise ValueError("layout candidate generation is not the next generation")
            self._current = candidate
            self._generation = candidate.generation
            self._fingerprint = candidate.keymap.fingerprint
            self._geometry_signature = self._geometry_signature_for(candidate.geometry)
            self._staged = None
            return candidate


    def _compose(self, geometry, keymap) -> SelectedLayoutSnapshot:
        if type(geometry) is not TouchpadGeometrySnapshot:
            raise ValueError("geometry provider returned malformed evidence")
        if type(keymap) is not X11RuntimeKeymapSnapshot:
            raise X11KeymapError("keymap monitor returned malformed evidence")
        expected = (*self._identity, self._keyboard, self._display)
        if (keymap.instance, keymap.lifetime, keymap.keyboard, keymap.display) != expected:
            raise X11KeymapError("keymap evidence does not match selected runtime binding")
        if (geometry.instance, geometry.lifetime, geometry.device, geometry.profile) != (
                *self._identity, self._touchpad, self._profile):
            raise ValueError("geometry evidence does not match selected device/profile lifetime")
        if (type(keymap.generation) is not int or keymap.generation < 1
                or type(keymap.fingerprint) is not str
                or len(keymap.fingerprint) != 64
                or any(char not in "0123456789abcdef" for char in keymap.fingerprint)
                or type(keymap.captured_at) not in (int, float)):
            raise X11KeymapError("keymap evidence has an invalid generation or fingerprint")
        try:
            finite_capture_time = math.isfinite(keymap.captured_at)
        except OverflowError:
            finite_capture_time = False
        if not finite_capture_time:
            raise X11KeymapError("keymap evidence has a non-finite capture time")
        resolved = []
        for row in self._profile.keys:
            for symbol in row:
                if symbol is None or any(existing == symbol for existing, _ in resolved):
                    continue
                codes = keymap.keymap.evdev_codes_for(symbol)
                if codes is None or not codes:
                    raise X11KeymapError(f"active X11 keymap does not resolve layout symbol {symbol}")
                resolved.append((symbol, codes))
        return SelectedLayoutSnapshot(
            *self._identity, self._keyboard, self._display, 0, geometry, keymap,
            tuple(resolved),
        )

    def _publish(self, candidate: SelectedLayoutSnapshot) -> None:
        fingerprint = candidate.keymap.fingerprint
        signature = self._geometry_signature_for(candidate.geometry)
        if self._generation == 0:
            self._generation = 1
        elif fingerprint != self._fingerprint or signature != self._geometry_signature:
            if self._generation == MAX_GENERATION:
                raise ValueError("selected layout generation exhausted")
            self._generation += 1
        self._fingerprint, self._geometry_signature = fingerprint, signature
        self._current = SelectedLayoutSnapshot(
            candidate.instance, candidate.lifetime, candidate.keyboard, candidate.display,
            self._generation, candidate.geometry, candidate.keymap, candidate.evdev_codes,
        )

    @staticmethod
    def _geometry_signature_for(geometry):
        return (geometry.device, geometry.profile, geometry.x, geometry.y,
                geometry.min_x, geometry.max_x, geometry.min_y, geometry.max_y,
                geometry.rows, geometry.columns, geometry.cell_width, geometry.cell_height)

    @staticmethod
    def _validate_timeout(timeout):
        try:
            valid = (type(timeout) in (int, float) and math.isfinite(timeout)
                     and 0 < timeout <= XINPUT_QUERY_TIMEOUT_MAX)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("selected layout timeout must be positive and bounded")

    def close(self) -> None:
        """Permanently retire both sources and discard the published snapshot."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._started = False
            self._current = None
            self._staged = None
        try:
            self._monitor.close()
        finally:
            close_geometry = getattr(self._geometry_provider, "close", None)
            if callable(close_geometry):
                close_geometry()
