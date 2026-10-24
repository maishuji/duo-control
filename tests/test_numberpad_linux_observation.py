import subprocess
import unittest

from integrations.numberpad.linux_observation import (
    InputIdentityError,
    XInputTouchpadStatusProvider,
)
from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.x11_tapping import TappingError


IDENTITY = ("runtime-1", "touchpad-life-1")
TOUCHPAD = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/platform/touchpad/input20",
    "ASUE touchpad", 0x18, 0x04F3, 0x31F7, 13, 72,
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

    def resolve(self, path):
        self.calls.append(path)
        return self.identities.pop(0) if len(self.identities) > 1 else self.identities[0]


class Runner:
    def __init__(self, output):
        self.output = output
        self.calls = []

    def __call__(self, argv, **limits):
        self.calls.append((argv, limits))
        return subprocess.CompletedProcess(argv, 0, self.output, b"")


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
            0x18, 0x04F3, 0x31F7, 13, 72,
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
