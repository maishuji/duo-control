"""Read-only validation of compositor-delivered XKB keymap blobs."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import ctypes.util
import hashlib


class WaylandXkbError(ValueError):
    """Raised when a compositor keymap cannot be parsed safely."""


@dataclass(frozen=True, slots=True)
class WaylandXkbEvidence:
    """Validated XKB keymap identity and basic key-name evidence."""

    format: int
    sha256: str
    size_bytes: int
    named_keycodes: tuple[tuple[str, int], ...]


class NativeXkbValidator:
    """Parse one in-memory keymap with libxkbcommon and never change state."""

    def __init__(self, library=None):
        if library is None:
            name = ctypes.util.find_library("xkbcommon")
            if not name:
                raise WaylandXkbError("libxkbcommon is unavailable")
            try:
                library = ctypes.CDLL(name)
            except OSError as error:
                raise WaylandXkbError("cannot load libxkbcommon") from error
        self._library = library
        required = (
            "xkb_context_new", "xkb_context_unref", "xkb_keymap_new_from_string",
            "xkb_keymap_unref", "xkb_keymap_key_by_name",
        )
        if any(not hasattr(library, name) for name in required):
            raise WaylandXkbError("libxkbcommon lacks the required parse API")
        library.xkb_context_new.argtypes = [ctypes.c_uint32]
        library.xkb_context_new.restype = ctypes.c_void_p
        library.xkb_context_unref.argtypes = [ctypes.c_void_p]
        library.xkb_context_unref.restype = None
        library.xkb_keymap_new_from_string.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32,
        ]
        library.xkb_keymap_new_from_string.restype = ctypes.c_void_p
        library.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
        library.xkb_keymap_unref.restype = None
        library.xkb_keymap_key_by_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        library.xkb_keymap_key_by_name.restype = ctypes.c_uint32

    def validate(self, keymap: bytes, *, format: int = 1) -> WaylandXkbEvidence:
        if type(keymap) is not bytes or not keymap or len(keymap) > 4 * 1024 * 1024:
            raise WaylandXkbError("bounded non-empty XKB keymap bytes required")
        if format != 1:
            raise WaylandXkbError("only XKB v1 keymap format is supported")
        context = self._library.xkb_context_new(0)
        if not context:
            raise WaylandXkbError("xkb context creation failed")
        keymap_handle = None
        try:
            keymap_handle = self._library.xkb_keymap_new_from_string(
                context, keymap + b"\0", format, 0,
            )
            if not keymap_handle:
                raise WaylandXkbError("compositor XKB keymap parse failed")
            evidence = []
            for name in ("AE01", "AE02", "KP1", "KP2", "KP5", "KPEnter"):
                keycode = self._library.xkb_keymap_key_by_name(keymap_handle, name.encode())
                if keycode not in (0, 0xFFFFFFFF):
                    evidence.append((name, keycode))
            if not evidence:
                raise WaylandXkbError("parsed XKB keymap has no reviewed named keys")
            return WaylandXkbEvidence(
                format, hashlib.sha256(keymap).hexdigest(), len(keymap), tuple(evidence),
            )
        finally:
            if keymap_handle:
                self._library.xkb_keymap_unref(keymap_handle)
            self._library.xkb_context_unref(context)
