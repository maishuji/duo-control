"""Fake-backed read-only ABS geometry tests; never consume an event stream."""

import os
import stat
import struct
from types import SimpleNamespace
import unittest

from integrations.numberpad.layout_profile import GX650RX_GX551_PROFILE
from integrations.numberpad.linux_geometry import (
    EVIOCGABS_X_REQUEST,
    EVIOCGABS_Y_REQUEST,
    InputIdentityError,
    LinuxTouchpadGeometryProvider,
)
from integrations.numberpad.source_identity import DeviceIdentity


IDENTITY = ("runtime-1", "touchpad-life-1")
TOUCHPAD = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/platform/touchpad/input20",
    "ASUE touchpad", 0x18, 0x04F3, 0x31F7, 120, 13, 72,
)


class Resolver:
    def __init__(self, identities=()):
        self.identities = list(identities) or [TOUCHPAD]
        self.calls = []

    def resolve(self, event_path: str) -> DeviceIdentity:
        self.calls.append(event_path)
        return self.identities.pop(0) if len(self.identities) > 1 else self.identities[0]


class LinuxTouchpadGeometryProviderTests(unittest.TestCase):
    def provider(self, *, axis_info=None, identities=(), ioctl_result=0, ioctl_error=None,
                 descriptor=None, clock=lambda: 42.5):
        resolver = Resolver(identities)
        calls, closed = [], []
        axis_info = axis_info or {
            EVIOCGABS_X_REQUEST: (10, 0, 1000, 0, 0, 10),
            EVIOCGABS_Y_REQUEST: (20, -50, 950, 0, 0, 10),
        }
        descriptor = descriptor or SimpleNamespace(
            st_mode=stat.S_IFCHR | 0o600, st_rdev=os.makedev(13, 72))

        def ioctl(fd, request, buffer, mutate):
            calls.append((fd, request, len(buffer), mutate))
            if ioctl_error is not None:
                raise ioctl_error
            buffer[:] = struct.pack("@6i", *axis_info[request])
            return ioctl_result

        provider = LinuxTouchpadGeometryProvider(
            IDENTITY, TOUCHPAD, GX650RX_GX551_PROFILE,
            resolver=resolver, clock=clock,
            open_device=lambda path, flags: calls.append((path, flags)) or 42,
            stat_fd=lambda fd: descriptor,
            ioctl=ioctl,
            close_fd=closed.append,
        )
        return provider, calls, resolver, closed

    def test_reads_axis_metadata_read_only_and_derives_pinned_cell_geometry(self):
        provider, calls, resolver, closed = self.provider()
        result = provider(timeout=0.25)
        self.assertEqual((result.instance, result.lifetime, result.device),
                         (*IDENTITY, TOUCHPAD))
        self.assertEqual((result.x.minimum, result.x.maximum), (0, 1000))
        self.assertEqual((result.y.minimum, result.y.maximum), (-50, 950))
        self.assertEqual((result.min_x, result.max_x), (20, 980))
        self.assertEqual((result.min_y, result.max_y), (-50, 950))
        self.assertEqual((result.rows, result.columns), (5, 4))
        self.assertEqual((result.cell_width, result.cell_height), (240.0, 200.0))
        self.assertEqual(calls[0], (TOUCHPAD.event_path,
            os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)))
        self.assertEqual(calls[1:], [
            (42, EVIOCGABS_X_REQUEST, 24, True),
            (42, EVIOCGABS_Y_REQUEST, 24, True),
        ])
        self.assertEqual(resolver.calls, [TOUCHPAD.event_path, TOUCHPAD.event_path])
        self.assertEqual(closed, [42])

    def test_wrong_selected_model_and_opened_device_are_refused(self):
        with self.assertRaises(InputIdentityError):
            LinuxTouchpadGeometryProvider(
                IDENTITY, DeviceIdentity("/dev/input/event8", TOUCHPAD.sysfs_path,
                    TOUCHPAD.name, TOUCHPAD.bustype, 1, 2, 120, 13, 72),
                GX650RX_GX551_PROFILE, resolver=Resolver(), clock=lambda: 1)
        descriptor = SimpleNamespace(st_mode=stat.S_IFREG | 0o600,
                                     st_rdev=os.makedev(13, 72))
        provider, calls, _, closed = self.provider(descriptor=descriptor)
        with self.assertRaises(InputIdentityError):
            provider(timeout=0.25)
        self.assertEqual(len(calls), 1)
        self.assertEqual(closed, [42])

    def test_identity_change_before_or_during_ioctl_fails_closed(self):
        other = DeviceIdentity(
            TOUCHPAD.event_path, "/sys/devices/replacement/input20", TOUCHPAD.name,
            TOUCHPAD.bustype, TOUCHPAD.vendor, TOUCHPAD.product, 999, 13, 72)
        for identities, expected_ioctl_count, expected_closed in (
                ((other,), 0, []), ((TOUCHPAD, other), 2, [42])):
            provider, calls, _, closed = self.provider(identities=identities)
            with self.subTest(identities=identities), self.assertRaises(InputIdentityError):
                provider(timeout=0.25)
            self.assertEqual(sum(isinstance(call[0], int) for call in calls[1:]),
                             expected_ioctl_count)
            self.assertEqual(closed, expected_closed)

    def test_invalid_axis_ranges_ioctl_results_and_clock_are_not_published(self):
        bad_ranges = {
            EVIOCGABS_X_REQUEST: (0, 0, 0, 0, 0, 0),
            EVIOCGABS_Y_REQUEST: (0, -50, 950, 0, 0, 10),
        }
        provider, _, _, closed = self.provider(axis_info=bad_ranges)
        with self.assertRaises(ValueError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

        provider, _, _, closed = self.provider(ioctl_result=-1)
        with self.assertRaises(OSError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

        provider, _, _, closed = self.provider(ioctl_error=OSError("denied"))
        with self.assertRaises(OSError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

        provider, _, _, closed = self.provider(clock=lambda: float("nan"))
        with self.assertRaises(ValueError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

    def test_invalid_timeout_fails_before_identity_or_device_access(self):
        provider, calls, resolver, closed = self.provider()
        for timeout in (0, 10, float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                provider(timeout=timeout)
        self.assertEqual(calls, [])
        self.assertEqual(resolver.calls, [])
        self.assertEqual(closed, [])


if __name__ == "__main__":
    unittest.main()
