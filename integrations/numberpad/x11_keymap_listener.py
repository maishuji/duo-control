# SPDX-License-Identifier: GPL-2.0-only
"""Isolated X11 MappingNotify-only observer process.

This helper selects no keyboard or window input events. It receives the core
MappingNotify broadcast, refreshes its Xlib cache, and writes only fixed protocol
markers. Running separately contains Xlib's fatal I/O-error behavior if the server
connection is lost.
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


class _XEvent(ctypes.Union):
    _fields_ = (
        ("type", ctypes.c_int),
        ("mapping", _XMappingEvent),
        ("_padding", ctypes.c_long * 24),
    )


def _is_relevant_mapping(event: _XEvent) -> bool:
    """Accept nonempty keyboard/modifier map notifications, never key events."""
    mapping = event.mapping
    return (event.type == _MAPPING_NOTIFY
            and mapping.request in (_MAPPING_MODIFIER, _MAPPING_KEYBOARD)
            and mapping.count > 0)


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
                    if _is_relevant_mapping(event):
                        if mapping.request == _MAPPING_KEYBOARD:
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
