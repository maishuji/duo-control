"""Read-only X11 transport-peer experiment; never grants routing write authority."""

import ctypes
import ctypes.util
import os
import socket
import struct
import unittest


PEER_CREDENTIALS = struct.Struct("3i")


def unix_peer(stream):
    """Report the connected local transport peer, not session authorization."""
    if stream.family != socket.AF_UNIX:
        raise ValueError("X11 transport is not a local Unix socket")
    pid, uid, gid = PEER_CREDENTIALS.unpack(
        stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size)
    )
    if pid <= 0 or uid < 0 or gid < 0:
        raise ValueError("invalid local peer credentials")
    return pid, uid, gid


def authenticated_xlib_peer():
    """Read SO_PEERCRED from the *same* socket Xlib authenticated against."""
    library = ctypes.util.find_library("X11")
    if library is None:
        raise RuntimeError("libX11 is unavailable")
    xlib = ctypes.CDLL(library)
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = ctypes.c_void_p
    xlib.XConnectionNumber.argtypes = [ctypes.c_void_p]
    xlib.XConnectionNumber.restype = ctypes.c_int
    xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xlib.XCloseDisplay.restype = ctypes.c_int
    display = xlib.XOpenDisplay(None)
    if not display:
        raise RuntimeError("Xlib could not authenticate the configured display")
    try:
        fd = xlib.XConnectionNumber(display)
        if fd < 0:
            raise ValueError("Xlib connection has no file descriptor")
        stream = socket.socket(fileno=fd)
        try:
            return unix_peer(stream)
        finally:
            stream.detach()  # Xlib alone owns and closes this descriptor.
    finally:
        xlib.XCloseDisplay(display)


class X11PeerTests(unittest.TestCase):
    def test_non_unix_transport_cannot_provide_local_peer(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stream:
            with self.assertRaisesRegex(ValueError, "not a local Unix socket"):
                unix_peer(stream)

    def test_local_pair_reports_current_process(self):
        left, right = socket.socketpair(socket.AF_UNIX)
        with left, right:
            self.assertEqual(unix_peer(left), (os.getpid(), os.getuid(), os.getgid()))

    def test_authenticated_xlib_connections_have_same_local_peer(self):
        if os.environ.get("DUO_TEST_X11_PEER") != "READ_ONLY_LOCAL_X11":
            self.skipTest("explicit local X11 read-only probe not requested")
        if os.environ.get("XDG_SESSION_TYPE") != "x11" or not os.environ.get("DISPLAY"):
            self.skipTest("no declared local X11 session")
        first = authenticated_xlib_peer()
        second = authenticated_xlib_peer()
        self.assertEqual(first, second, "server changed between independent connections")


if __name__ == "__main__":
    unittest.main()
