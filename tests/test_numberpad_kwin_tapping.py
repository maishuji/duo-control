"""Fake D-Bus only: tests never mutate the live KWin touchpad setting."""

import subprocess
import unittest
from typing import cast

from integrations.numberpad.kwin_tapping import KWinTappingAdapter, KWinTappingError
from integrations.numberpad.source_identity import DeviceIdentity


DEVICE = DeviceIdentity(
    "/dev/input/event3", "/sys/devices/fake/touchpad", "Synthetic touchpad",
    3, 0x04F3, 0x31F7, 7, 13, 8,
)
PROPERTIES = {
    "sysName": b"(<'event3'>,)\n",
    "name": b"(<'Synthetic touchpad'>,)\n",
    "vendor": b"(<uint32 1267>,)\n",
    "product": b"(<uint32 12791>,)\n",
    "touchpad": b"(<true>,)\n",
    "enabled": b"(<true>,)\n",
    "tapToClick": b"(<false>,)\n",
}


class FakeResolver:
    def __init__(self, device=DEVICE):
        self.device = device
        self.calls = []

    def resolve(self, event_path):
        self.calls.append(event_path)
        return self.device


class FakeGdbus:
    def __init__(self):
        self.properties = dict(PROPERTIES)
        self.calls = []
        self.returncode = 0
        self.set_response = b"()\n"
        self.malformed_completion = False

    def __call__(self, argv, *, timeout, max_output_bytes):
        self.calls.append((argv, timeout, max_output_bytes))
        if argv[-3].endswith(".Get"):
            output = self.properties.get(argv[-1], b"")
        elif argv[-4].endswith(".Set"):
            self.properties[argv[-2]] = b"(<true>,)\n" if argv[-1] == "<true>" else b"(<false>,)\n"
            output = self.set_response
        else:
            output = b""
        args = ("wrong",) if self.malformed_completion else argv
        return subprocess.CompletedProcess(args, self.returncode, output, b"")


def adapter(*, resolver=None, runner=None):
    return KWinTappingAdapter(
        DEVICE, resolver=resolver or FakeResolver(), runner=runner or FakeGdbus(),
    )


class KWinTappingAdapterTests(unittest.TestCase):
    def test_read_checks_live_identity_and_returns_current_strict_boolean(self):
        resolver, runner = FakeResolver(), FakeGdbus()
        self.assertFalse(adapter(resolver=resolver, runner=runner).read_tapping_enabled())
        self.assertEqual(resolver.calls, [DEVICE.event_path] * 4)
        self.assertTrue(all(timeout == 1.0 and limit == 65536
                            for _, timeout, limit in runner.calls))
        self.assertEqual(runner.calls[0][0][6], "/org/kde/KWin/InputDevice/event3")

    def test_write_is_one_acknowledged_dbus_set_then_separate_readback(self):
        resolver, runner = FakeResolver(), FakeGdbus()
        bound = adapter(resolver=resolver, runner=runner)
        bound.set_tapping_enabled(False)
        self.assertTrue(runner.calls)
        setters = [call[0] for call in runner.calls if any(arg.endswith(".Set") for arg in call[0])]
        self.assertEqual(len(setters), 1)
        self.assertEqual(setters[0][-2:], ("tapToClick", "<false>"))
        self.assertFalse(bound.read_tapping_enabled())

    def test_set_requires_dbus_ack_and_does_not_retry(self):
        runner = FakeGdbus()
        runner.set_response = b"unexpected\n"
        with self.assertRaisesRegex(KWinTappingError, "acknowledge"):
            adapter(runner=runner).set_tapping_enabled(False)
        self.assertEqual(sum(any(arg.endswith(".Set") for arg in call[0])
                             for call in runner.calls), 1)

    def test_device_mismatch_fails_before_any_dbus_call(self):
        other = DeviceIdentity(
            DEVICE.event_path, DEVICE.sysfs_path, "Other pad", DEVICE.bustype,
            DEVICE.vendor, DEVICE.product, DEVICE.sysfs_inode,
            DEVICE.device_major, DEVICE.device_minor,
        )
        resolver, runner = FakeResolver(other), FakeGdbus()
        with self.assertRaisesRegex(KWinTappingError, "identity changed"):
            adapter(resolver=resolver, runner=runner).read_tapping_enabled()
        self.assertEqual(runner.calls, [])

    def test_ambiguous_or_changed_kwin_properties_fail_closed(self):
        for prop, output in (
            ("tapToClick", b"(<0>,)\n"),
            ("sysName", b"(<'event8'>,)\n"),
            ("name", b"(<'Other pad'>,)\n"),
            ("vendor", b"(<uint32 1>,)\n"),
            ("touchpad", b"(<false>,)\n"),
            ("enabled", b"(<false>,)\n"),
        ):
            with self.subTest(prop=prop):
                runner = FakeGdbus()
                runner.properties[prop] = output
                with self.assertRaises(KWinTappingError):
                    adapter(runner=runner).read_tapping_enabled()

    def test_failed_call_and_malformed_runner_completion_are_not_retried(self):
        for failure in ("returncode", "completion"):
            with self.subTest(failure=failure):
                runner = FakeGdbus()
                if failure == "returncode":
                    runner.returncode = 1
                else:
                    runner.malformed_completion = True
                with self.assertRaises(KWinTappingError):
                    adapter(runner=runner).set_tapping_enabled(False)
                self.assertEqual(len(runner.calls), 1)

    def test_invalid_timeout_and_non_boolean_set_do_not_call_dbus(self):
        runner = FakeGdbus()
        bound = adapter(runner=runner)
        for timeout in (0, -1, 2.1, float("inf"), True, "1"):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                bound.read_tapping_enabled(timeout=cast(float, timeout))
        with self.assertRaises(TypeError):
            bound.set_tapping_enabled(cast(bool, 0))
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
