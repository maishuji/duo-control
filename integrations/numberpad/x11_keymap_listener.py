# SPDX-License-Identifier: GPL-2.0-only
"""Isolated X11 core/XKB keymap-notification observer process.

This helper selects no keyboard, state, control, LED or window input events. It
accepts the core MappingNotify broadcast and explicitly selects only XkbMapNotify,
then writes fixed protocol markers. Running separately contains Xlib's fatal
I/O-error behavior if the server connection is lost.
"""

import argparse
import ctypes
import ctypes.util
import os
import select
import sys


_MAPPING_NOTIFY = 34
_MAPPING_MODIFIER = 0
_MAPPING_KEYBOARD = 1
_XKB_MAP_NOTIFY = 1
_XKB_MAP_NOTIFY_MASK = 1 << 1
_XKB_USE_CORE_KBD = 0x0100


class _XMappingEvent(ctypes.Structure):
    _fields_ = (
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("request", ctypes.c_int),
        ("first_keycode", ctypes.c_int),
        ("count", ctypes.c_int),
    )


class _XkbAnyEvent(ctypes.Structure):
    _fields_ = (
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("time", ctypes.c_ulong),
        ("xkb_type", ctypes.c_int),
        ("device", ctypes.c_int),
    )


class _XEvent(ctypes.Union):
    _fields_ = (
        ("type", ctypes.c_int),
        ("mapping", _XMappingEvent),
        ("xkb", _XkbAnyEvent),
        ("_padding", ctypes.c_long * 24),
    )


def _is_relevant_mapping(event: _XEvent, xkb_event_base: int | None = None) -> bool:
    """Accept core/XKB map notifications, never key or state events."""
    mapping = event.mapping
    core = (event.type == _MAPPING_NOTIFY
            and mapping.request in (_MAPPING_MODIFIER, _MAPPING_KEYBOARD)
            and mapping.count > 0)
    xkb = (type(xkb_event_base) is int and event.type == xkb_event_base
           and event.xkb.xkb_type == _XKB_MAP_NOTIFY)
    return core or xkb


def _open_xlib():
    name = ctypes.util.find_library("X11")
    if not name:
        raise RuntimeError("libX11 is unavailable")
    lib = ctypes.CDLL(name)
    lib.XOpenDisplay.argtypes = (ctypes.c_char_p,)
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XConnectionNumber.argtypes = (ctypes.c_void_p,)
    lib.XConnectionNumber.restype = ctypes.c_int
    lib.XPending.argtypes = (ctypes.c_void_p,)
    lib.XPending.restype = ctypes.c_int
    lib.XNextEvent.argtypes = (ctypes.c_void_p, ctypes.POINTER(_XEvent))
    lib.XNextEvent.restype = ctypes.c_int
    lib.XRefreshKeyboardMapping.argtypes = (ctypes.POINTER(_XMappingEvent),)
    lib.XRefreshKeyboardMapping.restype = ctypes.c_int
    lib.XkbQueryExtension.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    )
    lib.XkbQueryExtension.restype = ctypes.c_int
    lib.XkbSelectEvents.argtypes = (
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
    )
    lib.XkbSelectEvents.restype = ctypes.c_int
    lib.XSync.argtypes = (ctypes.c_void_p, ctypes.c_int)
    lib.XSync.restype = ctypes.c_int
    lib.XCloseDisplay.argtypes = (ctypes.c_void_p,)
    lib.XCloseDisplay.restype = ctypes.c_int
    return lib


def observe(display_name: str) -> int:
    """Connect and relay MappingNotify markers until parent closes stdin."""
    lib = _open_xlib()
    display = lib.XOpenDisplay(os.fsencode(display_name))
    if not display:
        return 2
    connection = lib.XConnectionNumber(display)
    if connection < 0:
        lib.XCloseDisplay(display)
        return 3
    opcode = ctypes.c_int()
    event_base = ctypes.c_int()
    error_base = ctypes.c_int()
    major = ctypes.c_int(1)
    minor = ctypes.c_int(0)
    if not lib.XkbQueryExtension(
            display, ctypes.byref(opcode), ctypes.byref(event_base),
            ctypes.byref(error_base), ctypes.byref(major), ctypes.byref(minor)):
        lib.XCloseDisplay(display)
        return 4
    if not lib.XkbSelectEvents(
            display, _XKB_USE_CORE_KBD, _XKB_MAP_NOTIFY_MASK, _XKB_MAP_NOTIFY_MASK):
        lib.XCloseDisplay(display)
        return 5
    lib.XSync(display, 0)
    sys.stdout.buffer.write(b"READY\n")
    sys.stdout.buffer.flush()
    try:
        while True:
            readable, _, _ = select.select((connection, sys.stdin.fileno()), (), ())
            if sys.stdin.fileno() in readable:
                command = os.read(sys.stdin.fileno(), 1)
                if not command or command == b"Q":
                    return 0
            if connection in readable:
                while lib.XPending(display):
                    event = _XEvent()
                    lib.XNextEvent(display, ctypes.byref(event))
                    mapping = event.mapping
                    if _is_relevant_mapping(event, event_base.value):
                        if event.type == _MAPPING_NOTIFY and mapping.request == _MAPPING_KEYBOARD:
                            lib.XRefreshKeyboardMapping(ctypes.byref(mapping))
                        sys.stdout.buffer.write(b"MAPPING\n")
                        sys.stdout.buffer.flush()
    finally:
        lib.XCloseDisplay(display)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--display", required=True)
    args = parser.parse_args(argv)
    if (not args.display or len(args.display) > 256 or not args.display.isprintable()
            or any(char.isspace() for char in args.display)):
        return 64
    return observe(args.display)


if __name__ == "__main__":
    raise SystemExit(main())
