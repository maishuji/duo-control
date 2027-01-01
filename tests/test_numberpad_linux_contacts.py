"""Identity-bound Linux type-B contact snapshot acquisition."""

import os
import stat
import struct
from types import SimpleNamespace
import unittest

from integrations.numberpad.linux_contacts import (
    ABS_MT_SLOT,
    ABS_MT_TRACKING_ID,
    BTN_TOUCH,
    EVIOCGKEY_REQUEST,
    LinuxTypeBContactProvider,
    TypeBContactSnapshot,
)
from integrations.numberpad.linux_observation import InputIdentityError
from integrations.numberpad.source_identity import DeviceIdentity


class Resolver:
    def __init__(self, values):
        self.values = iter(values)
        self.paths = []

    def resolve(self, path):
        self.paths.append(path)
        return next(self.values)


class LinuxTypeBContactProviderTests(unittest.TestCase):
    def setUp(self):
        self.identity = ("runtime-instance", "touchpad-lifetime")
        self.device = DeviceIdentity(
            "/dev/input/event3", "/sys/devices/platform/touchpad", "selected touchpad",
            3, 0x04F3, 0x31F7, 102, 13, 3,
        )
        self.closed = []
        self.opened = []
        self.stat = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(13, 3))

    def provider(self, ioctl, *, resolver=None, reports_touch=True, clock=lambda: 10.0):
        resolver = resolver or Resolver((self.device, self.device))
        return LinuxTypeBContactProvider(
            self.identity, self.device, slot_count=2, reports_touch=reports_touch,
            resolver=resolver, clock=clock,
            open_device=lambda path, flags: (self.opened.append((path, flags)), 41)[1],
            stat_fd=lambda fd: self.stat,
            ioctl=ioctl,
            close_fd=self.closed.append,
        )

    @staticmethod
    def fill_slots(buffer, values):
        struct.pack_into("@3i", buffer, 0, ABS_MT_TRACKING_ID, *values)

    @staticmethod
    def fill_current_slot(buffer, value):
        struct.pack_into("@6i", buffer, 0, value, 0, 1, 0, 0, 0)

    def test_captures_repeated_slots_current_slot_and_touch(self):
        requests = []
        def ioctl(fd, request, buffer, mutate):
            self.assertEqual((fd, mutate), (41, True))
            requests.append(request)
            if len(requests) in (1, 4):
                self.fill_slots(buffer, (7, -1))
            elif len(requests) == 2:
                self.fill_current_slot(buffer, 1)
            else:
                buffer[BTN_TOUCH // 8] |= 1 << (BTN_TOUCH % 8)
            return len(buffer) if request == EVIOCGKEY_REQUEST else 0

        provider = self.provider(ioctl)
        snapshot = provider(timeout=1)

        self.assertEqual(snapshot, TypeBContactSnapshot(
            "runtime-instance", "touchpad-lifetime", self.device,
            (7, -1), 1, 1, 10.0,
        ))
        self.assertEqual(len(requests), 4)
        self.assertEqual(self.closed, [41])
        self.assertEqual(self.opened[0][0], self.device.event_path)
        self.assertTrue(self.opened[0][1] & os.O_NONBLOCK)

    def test_omits_key_state_when_btn_touch_is_not_supported(self):
        requests = []
        def ioctl(fd, request, buffer, mutate):
            requests.append(request)
            if len(requests) in (1, 3):
                self.fill_slots(buffer, (-1, -1))
            else:
                self.fill_current_slot(buffer, 0)
            return len(buffer) if request == EVIOCGKEY_REQUEST else 0

        snapshot = self.provider(ioctl, reports_touch=False)(timeout=1)
        self.assertIsNone(snapshot.touch)
        self.assertEqual(len(requests), 3)

    def test_rejects_changed_slots_identity_and_wrong_opened_device(self):
        def changing(fd, request, buffer, mutate):
            if len(calls) == 0:
                self.fill_slots(buffer, (5, -1))
            elif len(calls) == 1:
                self.fill_current_slot(buffer, 0)
            elif len(calls) == 2:
                buffer[BTN_TOUCH // 8] |= 1 << (BTN_TOUCH % 8)
            else:
                self.fill_slots(buffer, (6, -1))
            calls.append(request)
            return len(buffer) if request == EVIOCGKEY_REQUEST else 0

        calls = []
        with self.assertRaisesRegex(InputIdentityError, "changed during contact snapshot"):
            self.provider(changing)(timeout=1)
        self.assertEqual(self.closed, [41])

        self.closed.clear()
        other = DeviceIdentity(
            "/dev/input/event3", "/sys/devices/platform/replaced", "replaced touchpad",
            3, 0x04F3, 0x31F7, 999, 13, 3,
        )
        with self.assertRaisesRegex(InputIdentityError, "identity changed"):
            self.provider(lambda *args: 0, resolver=Resolver((other,)))(timeout=1)
        self.assertEqual(self.closed, [])

        self.stat = SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=os.makedev(13, 4))
        with self.assertRaisesRegex(InputIdentityError, "dev_t"):
            self.provider(lambda *args: 0)(timeout=1)
        self.assertEqual(self.closed, [41])

    def test_rejects_malformed_or_incoherent_snapshot_and_closes_fd(self):
        cases = (
            ((4, 4), 0, 1),
            ((4, -1), 2, 1),
            ((-1, -1), 0, 1),
            ((4, -1), 0, 0),
        )
        for slots, current, touch in cases:
            with self.subTest(slots=slots, current=current, touch=touch):
                self.closed.clear()
                call = [0]
                def ioctl(fd, request, buffer, mutate):
                    index = call[0]
                    call[0] += 1
                    if index in (0, 3):
                        self.fill_slots(buffer, slots)
                    elif index == 1:
                        self.fill_current_slot(buffer, current)
                    elif touch:
                        buffer[BTN_TOUCH // 8] |= 1 << (BTN_TOUCH % 8)
                    return len(buffer) if request == EVIOCGKEY_REQUEST else 0
                with self.assertRaises(ValueError):
                    self.provider(ioctl)(timeout=1)
                self.assertEqual(self.closed, [41])

    def test_rejects_bad_timeout_clock_and_ioctl_result(self):
        with self.assertRaises(ValueError):
            self.provider(lambda *args: 0)(timeout=0)
        with self.assertRaises(OSError):
            self.provider(lambda *args: 1)(timeout=1)
        self.assertEqual(self.closed, [41])

        self.closed.clear()
        def valid(fd, request, buffer, mutate):
            if request & 0xFF == 0x0A:
                self.fill_slots(buffer, (-1, -1))
            elif request & 0xFF == 0x6F:
                self.fill_current_slot(buffer, 0)
            return len(buffer) if request == EVIOCGKEY_REQUEST else 0
        with self.assertRaises(ValueError):
            self.provider(valid, reports_touch=False, clock=lambda: float("nan"))(timeout=1)
        self.assertEqual(self.closed, [41])


if __name__ == "__main__":
    unittest.main()
