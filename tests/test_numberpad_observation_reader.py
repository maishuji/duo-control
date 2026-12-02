import unittest

from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings
from integrations.numberpad.observation_reader import (
    ConflictEvidence,
    IdentityBoundObservationReader,
    IdentityLossError,
    SourceEvidence,
)
from integrations.numberpad.source_identity import DeviceIdentity


def device(event_number, sysfs_suffix, vendor):
    return DeviceIdentity(
        event_path=f"/dev/input/event{event_number}",
        sysfs_path=f"/sys/devices/platform/test/{sysfs_suffix}",
        name=f"test input {sysfs_suffix}",
        bustype=3,
        vendor=vendor,
        product=0x31F7,
        sysfs_inode=100 + event_number,
        device_major=13,
        device_minor=event_number,
    )


class IdentityBoundObservationReaderTests(unittest.TestCase):
    identity = ("driver-instance", "selected-lifetime")
    keyboard = device(2, "keyboard", 0x0B05)
    touchpad = device(3, "touchpad", 0x04F3)

    def evidence(self, reading, captured_at=10, identity=None, source=None):
        source_identity = identity or self.identity
        return SourceEvidence(source_identity[0], source_identity[1],
                              source or self.keyboard, reading, captured_at)

    def reader(self, read_numlock, read_touchpad, *, read_conflicts=None, clock=lambda: 11):
        return IdentityBoundObservationReader(
            self.identity, self.keyboard, self.touchpad,
            read_numlock, read_touchpad, clock=clock,
            conflict_devices=(self.keyboard,), read_conflicts=read_conflicts,
        )

    def test_returns_only_evidence_bound_to_expected_identity(self):
        reader = self.reader(
            lambda timeout: self.evidence(Reading.ON, 9),
            lambda timeout: self.evidence(Reading.OFF, 10, source=self.touchpad),
        )

        self.assertEqual(reader(timeout=0.25), SourceReadings(Reading.ON, Reading.OFF, 9))

    def test_mixed_evidence_timestamps_keep_oldest_timestamp(self):
        reader = self.reader(
            lambda timeout: self.evidence(Reading.ON, 12),
            lambda timeout: self.evidence(Reading.ON, 11, source=self.touchpad),
            clock=lambda: 13,
        )

        self.assertEqual(reader(timeout=0.25).captured_at, 11)

    def test_different_source_lifetime_is_error_not_off(self):
        wrong = (self.identity[0], "replacement-lifetime")
        reader = self.reader(
            lambda timeout: self.evidence(Reading.OFF, identity=wrong),
            lambda timeout: self.evidence(Reading.ON, source=self.touchpad),
        )

        result = reader(timeout=0.25)
        self.assertIs(result.system_numlock, Reading.ERROR)
        self.assertIs(result.touchpad_enabled, Reading.ON)

    def test_correct_driver_lifetime_but_wrong_physical_device_is_error(self):
        reader = self.reader(
            lambda timeout: self.evidence(Reading.ON),
            lambda timeout: self.evidence(Reading.OFF, source=self.keyboard),
        )

        result = reader(timeout=0.25)
        self.assertIs(result.system_numlock, Reading.ON)
        self.assertIs(result.touchpad_enabled, Reading.ERROR)

    def test_conflict_evidence_is_bound_to_complete_keyboard_inventory(self):
        evidence = ConflictEvidence(*self.identity, (self.keyboard,), 2, 8)
        reader = self.reader(
            lambda timeout: self.evidence(Reading.ON, 9),
            lambda timeout: self.evidence(Reading.ON, 10, source=self.touchpad),
            read_conflicts=lambda timeout: evidence,
        )

        sample = reader(timeout=0.25)
        self.assertEqual(sample.conflicting_keys_down, 2)
        self.assertEqual(sample.captured_at, 8)

    def test_unknown_or_wrong_inventory_conflicts_never_become_all_clear(self):
        correct = ConflictEvidence(*self.identity, (self.keyboard,), 0, 10)
        wrong = ConflictEvidence(*self.identity, (self.touchpad,), 0, 10)
        for conflict, expected in ((None, None), (wrong, None), (correct, 0)):
            reader = self.reader(
                lambda timeout: self.evidence(Reading.ON, 9),
                lambda timeout: self.evidence(Reading.ON, 10, source=self.touchpad),
                read_conflicts=lambda timeout, conflict=conflict: conflict,
            )
            with self.subTest(conflict=conflict):
                self.assertEqual(reader(timeout=0.25).conflicting_keys_down, expected)

    def test_identity_loss_retires_owner_and_is_still_reported_as_error(self):
        retired = []
        def lost(timeout):
            raise IdentityLossError("replacement")

        reader = IdentityBoundObservationReader(
            self.identity, self.keyboard, self.touchpad,
            lost,
            lambda timeout: self.evidence(Reading.ON, source=self.touchpad),
            clock=lambda: 11, conflict_devices=(self.keyboard,),
            read_conflicts=lambda timeout: None,
            on_identity_lost=lambda: retired.append(True),
        )
        sample = reader(timeout=0.25)
        self.assertIs(sample.system_numlock, Reading.ERROR)
        self.assertIs(sample.touchpad_enabled, Reading.ON)
        self.assertIsNone(sample.conflicting_keys_down)
        self.assertEqual(retired, [True])

    def test_source_failure_is_isolated_as_error(self):
        def fail(timeout):
            raise OSError("read denied")

        reader = self.reader(fail,
            lambda timeout: self.evidence(Reading.OFF, source=self.touchpad))

        result = reader(timeout=0.25)
        self.assertIs(result.system_numlock, Reading.ERROR)
        self.assertIs(result.touchpad_enabled, Reading.OFF)

    def test_unknown_remains_unknown(self):
        reader = self.reader(
            lambda timeout: self.evidence(Reading.UNKNOWN),
            lambda timeout: self.evidence(Reading.ON, source=self.touchpad),
        )

        self.assertIs(reader(timeout=0.25).system_numlock, Reading.UNKNOWN)

    def test_malformed_result_is_error_not_off(self):
        reader = self.reader(lambda timeout: False,
            lambda timeout: self.evidence(Reading.ON, source=self.touchpad))

        self.assertIs(reader(timeout=0.25).system_numlock, Reading.ERROR)

    def test_both_sources_receive_the_bound_timeout(self):
        calls = []
        reader = self.reader(
            lambda timeout: (calls.append(("numlock", timeout)), self.evidence(Reading.ON))[1],
            lambda timeout: (calls.append(("touchpad", timeout)),
                             self.evidence(Reading.ON, source=self.touchpad))[1],
        )

        reader(timeout=0.25)
        self.assertEqual(calls, [("numlock", 0.25), ("touchpad", 0.25)])

    def test_bad_identity_and_timeout_are_rejected_at_construction_or_call(self):
        with self.assertRaises(ValueError):
            IdentityBoundObservationReader(("", "life"), self.keyboard, self.touchpad,
                                           lambda *_: None, lambda *_: None, clock=lambda: 1)
        with self.assertRaises(ValueError):
            DeviceIdentity("/dev/input/event0", "/sys/devices/../devices/other",
                           "bad", 3, 1, 1, 1, 13, 0)
        reader = self.reader(lambda timeout: None, lambda timeout: None)
        with self.assertRaises(ValueError):
            reader(timeout=0)


if __name__ == "__main__":
    unittest.main()
