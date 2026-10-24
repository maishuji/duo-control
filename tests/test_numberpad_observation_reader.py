import unittest

from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings
from integrations.numberpad.observation_reader import (
    IdentityBoundObservationReader,
    SourceEvidence,
)


class IdentityBoundObservationReaderTests(unittest.TestCase):
    identity = ("driver-instance", "selected-lifetime")

    def evidence(self, reading, captured_at=10, identity=None):
        source_identity = identity or self.identity
        return SourceEvidence(source_identity[0], source_identity[1], reading, captured_at)

    def test_returns_only_evidence_bound_to_expected_identity(self):
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: self.evidence(Reading.ON, 9),
            lambda timeout: self.evidence(Reading.OFF, 10),
            clock=lambda: 11,
        )

        self.assertEqual(reader(timeout=0.25), SourceReadings(Reading.ON, Reading.OFF, 9))

    def test_mixed_evidence_timestamps_keep_oldest_timestamp(self):
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: self.evidence(Reading.ON, 12),
            lambda timeout: self.evidence(Reading.ON, 11),
            clock=lambda: 13,
        )

        self.assertEqual(reader(timeout=0.25).captured_at, 11)

    def test_different_source_lifetime_is_error_not_off(self):
        wrong = (self.identity[0], "replacement-lifetime")
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: self.evidence(Reading.OFF, identity=wrong),
            lambda timeout: self.evidence(Reading.ON),
            clock=lambda: 11,
        )

        result = reader(timeout=0.25)
        self.assertIs(result.system_numlock, Reading.ERROR)
        self.assertIs(result.touchpad_enabled, Reading.ON)

    def test_source_failure_is_isolated_as_error(self):
        def fail(timeout):
            raise OSError("read denied")

        reader = IdentityBoundObservationReader(
            self.identity,
            fail,
            lambda timeout: self.evidence(Reading.OFF),
            clock=lambda: 11,
        )

        result = reader(timeout=0.25)
        self.assertIs(result.system_numlock, Reading.ERROR)
        self.assertIs(result.touchpad_enabled, Reading.OFF)

    def test_unknown_remains_unknown(self):
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: self.evidence(Reading.UNKNOWN),
            lambda timeout: self.evidence(Reading.ON),
            clock=lambda: 11,
        )

        self.assertIs(reader(timeout=0.25).system_numlock, Reading.UNKNOWN)

    def test_malformed_result_is_error_not_off(self):
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: False,
            lambda timeout: self.evidence(Reading.ON),
            clock=lambda: 11,
        )

        self.assertIs(reader(timeout=0.25).system_numlock, Reading.ERROR)

    def test_both_sources_receive_the_bound_timeout(self):
        calls = []
        reader = IdentityBoundObservationReader(
            self.identity,
            lambda timeout: (calls.append(("numlock", timeout)), self.evidence(Reading.ON))[1],
            lambda timeout: (calls.append(("touchpad", timeout)), self.evidence(Reading.ON))[1],
            clock=lambda: 11,
        )

        reader(timeout=0.25)
        self.assertEqual(calls, [("numlock", 0.25), ("touchpad", 0.25)])

    def test_bad_identity_and_timeout_are_rejected_at_construction_or_call(self):
        with self.assertRaises(ValueError):
            IdentityBoundObservationReader(("", "life"), lambda *_: None, lambda *_: None,
                                           clock=lambda: 1)
        reader = IdentityBoundObservationReader(
            self.identity, lambda timeout: None, lambda timeout: None, clock=lambda: 11
        )
        with self.assertRaises(ValueError):
            reader(timeout=0)


if __name__ == "__main__":
    unittest.main()
