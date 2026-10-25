import os
import stat
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

from integrations.numberpad.linux_observation import (
    EVIOCGLED_REQUEST,
    EVIOCGKEY_REQUEST,
    InputIdentityError,
    LinuxKeyConflictReader,
    LinuxNumLockStatusProvider,
    LinuxPhysicalKeyboardInventory,
    XInputTouchpadStatusProvider,
    make_linux_observation_reader,
)
from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings
from integrations.numberpad.observation_reader import ConflictEvidence, SourceEvidence
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.x11_tapping import TappingError


IDENTITY = ("runtime-1", "touchpad-life-1")
TOUCHPAD = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/platform/touchpad/input20",
    "ASUE touchpad", 0x18, 0x04F3, 0x31F7, 120, 13, 72,
)
KEYBOARD = DeviceIdentity(
    "/dev/input/event9", "/sys/devices/platform/touchpad/input21",
    "ASUE keyboard", 0x18, 0x04F3, 0x31F7, 121, 13, 73,
)


def inventory(enabled="1", *, node="/dev/input/event8", product="1267, 12791",
              name="ASUE touchpad"):
    return (f"Device '{name}':\n"
            f"\tDevice Enabled (195):\t{enabled}\n"
            f"\tDevice Node (321):\t\"{node}\"\n"
            f"\tDevice Product ID (322):\t{product}\n").encode()


class Resolver:
    def __init__(self, identities=()):
        self.identities = list(identities) or [TOUCHPAD]
        self.calls = []

    def resolve(self, event_path: str) -> DeviceIdentity:
        self.calls.append(event_path)
        return self.identities.pop(0) if len(self.identities) > 1 else self.identities[0]


class Runner:
    def __init__(self, output):
        self.output = output
        self.calls = []

    def __call__(self, argv, **limits):
        self.calls.append((argv, limits))
        return subprocess.CompletedProcess(argv, 0, self.output, b"")


class LinuxNumLockStatusProviderTests(unittest.TestCase):
    def provider(self, *, led_byte=1, resolver=None, ioctl_error=None,
                 ioctl_result=2, clock=lambda: 20):
        resolver = resolver or Resolver((KEYBOARD,))
        calls = []
        def ioctl(fd, request, buffer, mutate):
            calls.append((fd, request, len(buffer), mutate))
            if ioctl_error is not None:
                raise ioctl_error
            buffer[0] = led_byte
            return ioctl_result
        descriptor = SimpleNamespace(st_mode=stat.S_IFCHR | 0o600,
                                     st_rdev=os.makedev(13, 73))
        closed = []
        provider = LinuxNumLockStatusProvider(
            IDENTITY, KEYBOARD, resolver=resolver, clock=clock,
            open_device=lambda path, flags: calls.append((path, flags)) or 42,
            stat_fd=lambda fd: descriptor,
            ioctl=ioctl,
            close_fd=closed.append,
        )
        return provider, calls, resolver, closed

    def test_reads_led_status_from_read_only_fd_without_consuming_events(self):
        for led_byte, expected in ((1, Reading.ON), (0, Reading.OFF)):
            provider, calls, resolver, closed = self.provider(led_byte=led_byte)
            evidence = provider(timeout=0.25)
            self.assertIs(evidence.reading, expected)
            self.assertEqual((evidence.instance, evidence.lifetime, evidence.device),
                             (*IDENTITY, KEYBOARD))
            self.assertEqual(calls[0], (KEYBOARD.event_path,
                os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)))
            self.assertEqual(calls[1], (42, EVIOCGLED_REQUEST, 2, True))
            self.assertEqual(resolver.calls, [KEYBOARD.event_path, KEYBOARD.event_path])
            self.assertEqual(closed, [42])

    def test_identity_and_descriptor_mismatch_fail_without_ioctl(self):
        other = DeviceIdentity(
            KEYBOARD.event_path, KEYBOARD.sysfs_path, KEYBOARD.name,
            KEYBOARD.bustype, KEYBOARD.vendor, KEYBOARD.product, 121, 13, 99,
        )
        provider, calls, _, closed = self.provider(resolver=Resolver((other,)))
        with self.assertRaises(InputIdentityError):
            provider(timeout=0.25)
        self.assertEqual(len(calls), 0)
        self.assertEqual(closed, [])

        provider, calls, _, closed = self.provider()
        provider._stat_fd = lambda fd: SimpleNamespace(
            st_mode=stat.S_IFREG | 0o600, st_rdev=os.makedev(13, 73))
        with self.assertRaises(InputIdentityError):
            provider(timeout=0.25)
        self.assertEqual(len(calls), 1)
        self.assertEqual(closed, [42])

    def test_unexpected_ioctl_result_is_not_interpreted_as_off(self):
        provider, _, _, closed = self.provider(ioctl_result=0)
        with self.assertRaises(OSError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

    def test_ioctl_failure_and_hotplug_drift_propagate_and_close_fd(self):
        failure = OSError("EVIOCGLED denied")
        provider, _, _, closed = self.provider(ioctl_error=failure)
        with self.assertRaises(OSError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

        other = DeviceIdentity(
            KEYBOARD.event_path, "/sys/devices/replacement/input21", KEYBOARD.name,
            KEYBOARD.bustype, KEYBOARD.vendor, KEYBOARD.product, 999, 13, 73,
        )
        provider, _, _, closed = self.provider(resolver=Resolver((KEYBOARD, other)))
        with self.assertRaises(InputIdentityError):
            provider(timeout=0.25)
        self.assertEqual(closed, [42])

    def test_invalid_timeout_fails_before_resolution_or_open(self):
        provider, calls, resolver, closed = self.provider()
        for timeout in (0, 2.1, float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                provider(timeout=timeout)
        self.assertEqual(calls, [])
        self.assertEqual(resolver.calls, [])
        self.assertEqual(closed, [])


class LinuxPhysicalKeyboardTests(unittest.TestCase):
    def test_inventory_includes_all_physical_key_devices_and_excludes_virtual(self):
        second = DeviceIdentity("/dev/input/event10", "/sys/devices/usb/keyboard", "USB keyboard",
                                3, 1, 2, 200, 13, 74)
        entries = ("/sys/class/input/event9", "/sys/class/input/event10",
                   "/sys/class/input/event11")
        paths = {"event9": "/sys/devices/platform/keyboard",
                 "event10": "/sys/devices/usb/keyboard",
                 "event11": "/sys/devices/virtual/input/input42"}
        bitmap = {"event9": "00000000 00000001", "event10": "00000001",
                  "event11": "00000001"}
        resolver = Resolver((KEYBOARD, second))
        discovery = LinuxPhysicalKeyboardInventory(
            resolver=resolver, list_events=lambda: entries,
            realpath=lambda path: paths[path.split("/")[-2]],
            read_text=lambda path: bitmap[path.parts[4]] if path.name == "key" else "",
        )
        self.assertEqual(discovery.discover(KEYBOARD), (KEYBOARD, second))
        self.assertEqual(resolver.calls, [KEYBOARD.event_path, second.event_path])

    def test_inventory_fails_closed_on_missing_selected_or_malformed_data(self):
        discovery = LinuxPhysicalKeyboardInventory(
            resolver=Resolver((KEYBOARD,)), list_events=lambda: ("/sys/class/input/event8",),
            realpath=lambda path: "/sys/devices/virtual/input/input8",
            read_text=lambda path: "00000001",
        )
        with self.assertRaises(InputIdentityError):
            discovery.discover(KEYBOARD)
        with self.assertRaises(InputIdentityError):
            LinuxPhysicalKeyboardInventory(
                resolver=Resolver((KEYBOARD,)), list_events=lambda: ("/sys/class/input/event9",),
                realpath=lambda path: "/sys/devices/platform/keyboard",
                read_text=lambda path: "garbage",
            ).discover(KEYBOARD)

    def test_key_conflict_reader_queries_every_identity_and_closes_every_fd(self):
        second = DeviceIdentity("/dev/input/event10", "/sys/devices/usb/keyboard", "USB keyboard",
                                3, 1, 2, 200, 13, 74)
        resolver = Resolver((KEYBOARD, KEYBOARD, second, second))
        closed, opened, calls = [], [], []
        states = (bytes([0b00000101]) + bytes(95), bytes([0b00000010]) + bytes(95))
        def ioctl(fd, request, buffer, mutate):
            calls.append((fd, request, len(buffer), mutate))
            buffer[:] = states[fd - 40]
            return 96
        reader = LinuxKeyConflictReader(
            IDENTITY, (KEYBOARD, second), resolver=resolver, clock=lambda: 21,
            open_device=lambda path, flags: opened.append((path, flags)) or 40 + len(opened) - 1,
            stat_fd=lambda fd: SimpleNamespace(st_mode=stat.S_IFCHR | 0o600,
                st_rdev=os.makedev(13, 73 if fd == 40 else 74)),
            ioctl=ioctl, close_fd=closed.append,
        )
        evidence = reader(timeout=0.5)
        self.assertEqual(evidence.keys_down, 3)
        self.assertEqual(evidence.devices, (KEYBOARD, second))
        self.assertTrue(all(call[1:] == (EVIOCGKEY_REQUEST, 96, True) for call in calls))
        self.assertEqual(closed, [40, 41])
        self.assertEqual(len(resolver.calls), 4)


class LinuxObservationReaderFactoryTests(unittest.TestCase):
    def test_factory_binds_complete_inventory_and_all_read_only_sources(self):
        identity = ("runtime", "life")
        second = DeviceIdentity("/dev/input/event10", "/sys/devices/usb/keyboard", "USB keyboard",
                                3, 1, 2, 200, 13, 74)
        devices = (KEYBOARD, second)
        seen = []
        class Inventory:
            def discover(self, selected):
                seen.append(("inventory", selected))
                return devices
        def provider(kind, result):
            def construct(*args, **kwargs):
                seen.append((kind, args, kwargs))
                return lambda *, timeout: result
            return construct
        with mock.patch("integrations.numberpad.linux_observation.LinuxNumLockStatusProvider",
                        provider("numlock", SourceEvidence(*identity, KEYBOARD, Reading.ON, 9))), \
             mock.patch("integrations.numberpad.linux_observation.XInputTouchpadStatusProvider",
                        provider("touchpad", SourceEvidence(*identity, TOUCHPAD, Reading.OFF, 10))), \
             mock.patch("integrations.numberpad.linux_observation.LinuxKeyConflictReader",
                        provider("conflicts", ConflictEvidence(*identity, devices, 2, 8))):
            reader = make_linux_observation_reader(
                identity, KEYBOARD, TOUCHPAD, xinput_id=20, xinput_name="ASUE touchpad",
                clock=lambda: 11, on_identity_lost=lambda: None,
                resolver=Resolver(), keyboard_inventory=Inventory())
        self.assertEqual(reader(timeout=0.5),
                         SourceReadings(Reading.ON, Reading.OFF, 8, conflicting_keys_down=2))
        self.assertEqual([item[0] for item in seen],
                         ["inventory", "numlock", "touchpad", "conflicts"])
        self.assertEqual(seen[0], ("inventory", KEYBOARD))
        self.assertEqual(seen[3][1][1], devices)
        self.assertEqual(reader.lifetime_monitor.devices,
                         tuple(sorted((*devices, TOUCHPAD),
                                      key=lambda item: int(item.event_path.removeprefix("/dev/input/event")))))


class XInputTouchpadStatusProviderTests(unittest.TestCase):
    def provider(self, output, *, resolver=None, clock=lambda: 12.5):
        runner = Runner(output)
        resolver = resolver or Resolver()
        provider = XInputTouchpadStatusProvider(
            IDENTITY, TOUCHPAD, xinput_id=20, xinput_name="ASUE touchpad",
            resolver=resolver, clock=clock, runner=runner,
        )
        return provider, runner, resolver

    def test_reads_status_only_for_matching_current_device(self):
        for text, expected in (("1", Reading.ON), ("0", Reading.OFF)):
            provider, runner, resolver = self.provider(inventory(text))
            evidence = provider(timeout=0.25)
            self.assertIs(evidence.reading, expected)
            self.assertEqual((evidence.instance, evidence.lifetime, evidence.device),
                             (*IDENTITY, TOUCHPAD))
            self.assertEqual(evidence.captured_at, 12.5)
            self.assertEqual(resolver.calls, [TOUCHPAD.event_path, TOUCHPAD.event_path])
            self.assertEqual(runner.calls, [(
                ("/usr/bin/xinput", "list-props", "20"),
                {"timeout": 0.25, "max_output_bytes": 65536},
            )])

    def test_rejects_wrong_xinput_node_or_product_without_inventing_off(self):
        for output in (inventory(node="/dev/input/event9"), inventory(product="1, 2")):
            provider, _, _ = self.provider(output)
            with self.subTest(output=output), self.assertRaises(InputIdentityError):
                provider(timeout=0.25)

    def test_rejects_live_sysfs_identity_drift_before_and_during_query(self):
        other = DeviceIdentity(
            "/dev/input/event8", "/sys/devices/other/input20", "ASUE touchpad",
            0x18, 0x04F3, 0x31F7, 999, 13, 72,
        )
        for identities, expected_calls in (((other,), 0), ((TOUCHPAD, other), 1)):
            provider, runner, _ = self.provider(inventory(), resolver=Resolver(identities))
            with self.subTest(identities=identities), self.assertRaises(InputIdentityError):
                provider(timeout=0.25)
            self.assertEqual(len(runner.calls), expected_calls)

    def test_malformed_xinput_and_invalid_clock_fail_closed(self):
        provider, _, _ = self.provider(b"not an inventory")
        with self.assertRaises(TappingError):
            provider(timeout=0.25)
        provider, _, _ = self.provider(inventory(), clock=lambda: float("nan"))
        with self.assertRaises(ValueError):
            provider(timeout=0.25)

    def test_invalid_timeout_refused_before_any_external_read(self):
        provider, runner, resolver = self.provider(inventory())
        for timeout in (0, 2.1, float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                provider(timeout=timeout)
        self.assertEqual(runner.calls, [])
        self.assertEqual(resolver.calls, [])


if __name__ == "__main__":
    unittest.main()
