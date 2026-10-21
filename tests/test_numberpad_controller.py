"""Fake-only controller tests: no installed driver imports or live operations."""

from dataclasses import FrozenInstanceError
from threading import Barrier, Event, Lock, Thread
import unittest

from integrations.numberpad.controller import (
    Controller, Outcome, Snapshot, State, TappingObservation,
)


class FakeBackend:
    """Only in-memory preferences and request bookkeeping, not device readback."""

    def __init__(self, tapping=True):
        self._preference_lock = Lock()
        self._tapping = tapping
        self._revision = 0
        self.device_requested = None
        self.calls = []
        self.counts = {}
        self.failures = {}
        self.before_failures = {}
        self.read_values = []
        self.writes_take_effect = True
        self.before_write = None

    @property
    def tapping(self):
        with self._preference_lock:
            return self._tapping

    @tapping.setter
    def tapping(self, value):
        # External writes, even same-value writes, participate in the same stream.
        with self._preference_lock:
            self._tapping = value
            self._revision += 1

    def observation(self):
        with self._preference_lock:
            return TappingObservation(self._tapping, self._revision)

    def record(self, name, *args, apply=None):
        self.calls.append((name, *args))
        count = self.counts.get(name, 0) + 1
        self.counts[name] = count
        failure = self.before_failures.get((name, count))
        if failure is not None:
            raise failure
        if apply is not None:
            apply()
        failure = self.failures.get((name, count))
        if failure is not None:
            raise failure

    def capture_tapping(self):
        self.record("capture")
        return self.observation()

    def read_tapping(self):
        self.record("read")
        return self.read_values.pop(0) if self.read_values else self.observation()

    def compare_and_write_tapping(self, expected, enabled):
        if self.before_write is not None:
            self.before_write(expected, enabled)
        with self._preference_lock:
            current = TappingObservation(self._tapping, self._revision)
            if current != expected:
                self.record("write", enabled)
                return None

            def apply():
                if self.writes_take_effect:
                    self._tapping = enabled
                    self._revision += 1

            self.record("write", enabled, apply=apply)
            # writes_take_effect=False deliberately violates the backend contract
            # to exercise the controller's defensive readback verification.
            return TappingObservation(enabled, expected.revision + 1)

    def set_device_enabled(self, enabled):
        self.record("device", enabled, apply=lambda: setattr(self, "device_requested", enabled))


class EventBackend(FakeBackend):
    """Hold one selected call until the test explicitly releases it."""

    def __init__(self, phase="device", count=1):
        super().__init__()
        self.phase = phase
        self.block_count = count
        self.entered = Event()
        self.release = Event()

    def record(self, name, *args, apply=None):
        if name == self.phase and self.counts.get(name, 0) + 1 == self.block_count:
            self.entered.set()
            if not self.release.wait(5):
                raise TimeoutError("fake backend was not released by the test")
        super().record(name, *args, apply=apply)


class ControllerTests(unittest.TestCase):
    def controller(self, *, tapping=True, state=State.DISABLED):
        backend = FakeBackend(tapping)
        return Controller(backend, initial_state=state), backend

    def request(self, controller, enabled):
        return controller.set_enabled(enabled, controller.snapshot().generation)

    def reconcile(self, controller, state):
        return controller.reconcile_from_trusted_driver(
            state, controller.snapshot().generation
        )

    def assert_result(self, result, outcome, state, *, error=False):
        self.assertIs(result.outcome, outcome)
        self.assertIs(result.snapshot.state, state)
        self.assertFalse(result.snapshot.busy)
        self.assertTrue(result.reason)
        self.assertEqual(result.snapshot.error is not None, error)

    def test_default_unknown_never_infers_state_or_calls_backend(self):
        backend = FakeBackend()
        controller = Controller(backend)
        self.assertEqual(controller.snapshot(), Snapshot(State.UNKNOWN, False, 0, None))
        for desired in (True, False):
            result = self.request(controller, desired)
            self.assert_result(result, Outcome.REFUSED, State.UNKNOWN)
            self.assertIn("reconcil", result.reason.lower())
        self.assertEqual(backend.calls, [])

    def test_snapshot_is_immutable_and_trusted_initial_state_requires_no_io(self):
        for state in State:
            with self.subTest(state=state):
                controller, backend = self.controller(state=state)
                snapshot = controller.snapshot()
                self.assertIs(snapshot.state, state)
                with self.assertRaises(FrozenInstanceError):
                    snapshot.busy = True
                self.assertEqual(backend.calls, [])

    def test_known_desired_state_is_a_true_noop_in_both_directions(self):
        for state, desired in ((State.DISABLED, False), (State.ENABLED, True)):
            with self.subTest(state=state):
                controller, backend = self.controller(state=state)
                before = controller.snapshot()
                result = self.request(controller, desired)
                self.assert_result(result, Outcome.UNCHANGED, state)
                self.assertEqual(result.snapshot, before)
                self.assertEqual(backend.calls, [])

    def test_activation_captures_disables_checks_and_requests_without_input(self):
        controller, backend = self.controller()
        result = self.request(controller, True)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.ENABLED)
        self.assertEqual(backend.calls, [
            ("capture",), ("write", False), ("read",), ("device", True),
        ])
        self.assertFalse(backend.tapping)
        self.assertEqual(result.snapshot.generation, 2)
        self.assertEqual(controller.snapshot(), result.snapshot)
        self.assertIn("physical", result.reason.lower())
        calls = backend.calls.copy()
        self.assert_result(self.request(controller, True), Outcome.UNCHANGED, State.ENABLED)
        self.assertEqual(backend.calls, calls)

    def test_already_disabled_tapping_is_never_written_or_spuriously_enabled(self):
        controller, backend = self.controller(tapping=False)
        self.assert_result(self.request(controller, True), Outcome.APPLIED_UNVERIFIED, State.ENABLED)
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, [("capture",), ("device", True), ("device", False)])
        self.assertFalse(backend.tapping)

    def test_deactivation_restores_only_captured_controller_owned_value(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, [
            ("read",), ("device", False), ("read",), ("write", True), ("read",),
        ])
        self.assertTrue(backend.tapping)
        self.assertEqual(result.snapshot.generation, 4)
        backend.calls.clear()
        self.assert_result(self.request(controller, False), Outcome.UNCHANGED, State.DISABLED)
        self.assertEqual(backend.calls, [])

    def test_initial_enabled_has_no_invented_tapping_restoration_ownership(self):
        controller, backend = self.controller(tapping=False, state=State.ENABLED)
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, [("device", False)])
        self.assertFalse(backend.tapping)

    def test_external_preference_is_preserved(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.tapping = True
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, [("read",), ("device", False)])
        self.assertTrue(backend.tapping)
        self.assertIn("preserv", result.reason.lower())

    def test_external_preference_changed_during_device_call_is_rechecked(self):
        controller, backend = self.controller()
        self.request(controller, True)
        original_set = backend.set_device_enabled

        def externally_changed(enabled):
            original_set(enabled)
            backend.tapping = True

        backend.set_device_enabled = externally_changed
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, [("read",), ("device", False), ("read",)])
        self.assertTrue(backend.tapping)
        self.assertIn("preserv", result.reason.lower())

    def test_external_aba_before_deactivation_invalidates_ownership(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.tapping = True
        backend.tapping = False
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertFalse(backend.tapping)
        self.assertNotIn(("write", True), backend.calls)
        self.assertIn("preserv", result.reason.lower())

    def test_observed_ownership_loss_survives_failed_disable_and_reconciliation(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.tapping = True
        backend.failures[("device", 2)] = OSError("disable failed")
        self.assert_result(self.request(controller, False), Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.reconcile(controller, State.ENABLED)
        backend.tapping = False
        backend.calls.clear()
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertFalse(backend.tapping)
        # Ownership must already have been relinquished, not merely fail a later check.
        self.assertEqual(backend.calls, [("device", False)])

    def test_unprintable_backend_exception_clears_busy_and_allows_reconciliation(self):
        class UnprintableError(Exception):
            def __str__(self):
                raise RuntimeError("formatting failed")

        controller, backend = self.controller()
        backend.failures[("device", 1)] = UnprintableError()
        result = self.request(controller, True)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertIn("UnprintableError", result.snapshot.error)
        self.assert_result(self.reconcile(controller, State.ENABLED), Outcome.APPLIED_UNVERIFIED, State.ENABLED)

    def test_exception_message_with_failing_format_cannot_wedge_controller(self):
        class UnformattableString(str):
            def __format__(self, spec):
                raise SystemExit("message formatting failed")

        class UnprintableError(Exception):
            def __str__(self):
                return UnformattableString("unsafe message")

        controller, backend = self.controller()
        backend.failures[("device", 1)] = UnprintableError()
        result = self.request(controller, True)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertIn("UnprintableError", result.snapshot.error)
        self.assert_result(self.reconcile(controller, State.ENABLED), Outcome.APPLIED_UNVERIFIED, State.ENABLED)

    def test_unprintable_interrupt_preserves_original_exception_and_clears_busy(self):
        class UnprintableInterrupt(KeyboardInterrupt):
            def __str__(self):
                raise SystemExit("formatting interrupted")

        controller, backend = self.controller()
        interrupt = UnprintableInterrupt()
        backend.failures[("device", 1)] = interrupt
        with self.assertRaises(UnprintableInterrupt) as caught:
            self.request(controller, True)
        self.assertIs(caught.exception, interrupt)
        snapshot = controller.snapshot()
        self.assertIs(snapshot.state, State.UNKNOWN)
        self.assertFalse(snapshot.busy)
        self.assertIn("UnprintableInterrupt", snapshot.error)
        self.assert_result(self.reconcile(controller, State.ENABLED), Outcome.APPLIED_UNVERIFIED, State.ENABLED)

    def test_each_activation_captures_fresh_preference(self):
        controller, backend = self.controller()
        self.request(controller, True)
        self.request(controller, False)
        backend.tapping = False
        backend.calls.clear()
        self.request(controller, True)
        self.request(controller, False)
        self.assertEqual(backend.calls, [("capture",), ("device", True), ("device", False)])
        self.assertFalse(backend.tapping)

    def test_stale_generation_refuses_even_a_noop_and_reconciliation_without_io(self):
        controller, backend = self.controller()
        self.request(controller, True)
        before = controller.snapshot()
        calls = backend.calls.copy()
        for desired in (True, False):
            result = controller.set_enabled(desired, 0)
            self.assert_result(result, Outcome.CONFLICT, State.ENABLED)
            self.assertEqual(result.snapshot, before)
        result = controller.reconcile_from_trusted_driver(State.DISABLED, 0)
        self.assert_result(result, Outcome.CONFLICT, State.ENABLED)
        self.assertEqual(controller.snapshot(), before)
        self.assertEqual(backend.calls, calls)

    def test_capture_error_refuses_without_mutation_retaining_reported_state(self):
        controller, backend = self.controller()
        backend.failures[("capture", 1)] = OSError("capture unavailable")
        result = self.request(controller, True)
        self.assert_result(result, Outcome.REFUSED, State.DISABLED, error=True)
        self.assertIn("capture unavailable", result.snapshot.error)
        self.assertEqual(backend.calls, [("capture",)])
        self.assertEqual(result.snapshot.generation, 2)
        self.assert_result(self.request(controller, True), Outcome.APPLIED_UNVERIFIED, State.ENABLED)

    def test_deactivation_preflight_read_error_refuses_before_device_write(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.failures[("read", 2)] = OSError("preflight unavailable")
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.REFUSED, State.ENABLED, error=True)
        self.assertEqual(backend.calls, [("read",)])
        self.assertFalse(backend.tapping)
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertTrue(backend.tapping)

    def test_tapping_write_can_apply_then_raise_without_retry_or_rollback(self):
        controller, backend = self.controller()
        backend.failures[("write", 1)] = OSError("setting may have applied")
        result = self.request(controller, True)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertIn("setting may have applied", result.snapshot.error)
        self.assertFalse(backend.tapping)
        self.assertIsNone(backend.device_requested)
        self.assertEqual(backend.calls, [("capture",), ("write", False)])

    def test_activation_setting_readback_error_or_mismatch_is_uncertain(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                controller, backend = self.controller()
                if mismatch:
                    backend.writes_take_effect = False
                else:
                    backend.failures[("read", 1)] = OSError("readback unavailable")
                result = self.request(controller, True)
                self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                self.assertEqual(backend.calls, [("capture",), ("write", False), ("read",)])
                if mismatch:
                    self.assertIn("mismatch", result.snapshot.error.lower())

    def test_device_transport_failure_in_either_direction_is_uncertain(self):
        for desired, initial in ((True, State.DISABLED), (False, State.ENABLED)):
            with self.subTest(desired=desired):
                controller, backend = self.controller(tapping=False, state=initial)
                backend.failures[("device", 1)] = OSError("transport may have applied")
                result = self.request(controller, desired)
                self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                self.assertIs(backend.device_requested, desired)
                expected = [("capture",)] if desired else []
                self.assertEqual(backend.calls, expected + [("device", desired)])

    def test_deactivation_device_failure_never_attempts_restore(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.failures[("device", 2)] = OSError("disable transport failed")
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertEqual(backend.calls, [("read",), ("device", False)])
        self.assertFalse(backend.tapping)

    def test_restore_recheck_failure_after_device_mutation_is_uncertain(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.failures[("read", 3)] = OSError("restore recheck failed")
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertEqual(backend.calls, [("read",), ("device", False), ("read",)])
        self.assertFalse(backend.tapping)

    def test_restore_write_or_verification_failure_is_uncertain_without_rollback(self):
        for failure in ("write", "read", "mismatch"):
            with self.subTest(failure=failure):
                controller, backend = self.controller()
                self.request(controller, True)
                backend.calls.clear()
                if failure == "write":
                    backend.failures[("write", 2)] = OSError("restore may have applied")
                elif failure == "read":
                    backend.failures[("read", 4)] = OSError("restore readback failed")
                else:
                    backend.writes_take_effect = False
                result = self.request(controller, False)
                self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                expected = [("read",), ("device", False), ("read",), ("write", True)]
                if failure != "write":
                    expected.append(("read",))
                self.assertEqual(backend.calls, expected)
                self.assertIs(backend.tapping, failure != "mismatch")

    def test_uncertainty_blocks_all_sets_until_explicit_trusted_reconciliation(self):
        controller, backend = self.controller()
        backend.failures[("device", 1)] = OSError("lost acknowledgment")
        self.request(controller, True)
        before = controller.snapshot()
        calls = backend.calls.copy()
        for desired in (True, False):
            result = self.request(controller, desired)
            self.assert_result(result, Outcome.REFUSED, State.UNKNOWN, error=True)
            self.assertEqual(result.snapshot, before)
        result = self.reconcile(controller, State.ENABLED)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.ENABLED)
        self.assertGreater(result.snapshot.generation, before.generation)
        self.assertEqual(backend.calls, calls)
        self.assert_result(self.request(controller, True), Outcome.UNCHANGED, State.ENABLED)
        self.assertEqual(backend.calls, calls)
        # Enabled reconciliation retains capture/ownership from the uncertain attempt.
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertTrue(backend.tapping)

    def test_default_unknown_can_be_reconciled_without_backend_calls(self):
        controller, backend = self.controller(state=State.UNKNOWN)
        result = self.reconcile(controller, State.DISABLED)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(result.snapshot.generation, 1)
        self.assertEqual(backend.calls, [])
        self.assert_result(self.request(controller, False), Outcome.UNCHANGED, State.DISABLED)
        self.assertEqual(backend.calls, [])
        self.assert_result(self.request(controller, True), Outcome.APPLIED_UNVERIFIED, State.ENABLED)

    def test_reconciliation_to_unknown_is_refused_without_changing_snapshot(self):
        controller, backend = self.controller()
        before = controller.snapshot()
        result = self.reconcile(controller, State.UNKNOWN)
        self.assert_result(result, Outcome.REFUSED, State.DISABLED)
        self.assertEqual(result.snapshot, before)
        self.assertEqual(backend.calls, [])

    def test_disabled_reconciliation_relinquishes_old_capture_to_trusted_driver(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.failures[("device", 2)] = OSError("disable uncertain")
        self.request(controller, False)
        # The trusted driver, not reconciliation, has resolved preference handling.
        backend.tapping = False
        calls = backend.calls.copy()
        self.assert_result(self.reconcile(controller, State.DISABLED), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertEqual(backend.calls, calls)
        backend.calls.clear()
        self.request(controller, True)
        self.request(controller, False)
        self.assertEqual(backend.calls, [("capture",), ("device", True), ("device", False)])
        self.assertFalse(backend.tapping)

    def test_non_observation_backend_read_is_an_error_not_truthy_state(self):
        for phase in ("capture", "read"):
            with self.subTest(phase=phase):
                controller, backend = self.controller()
                if phase == "capture":
                    backend.capture_tapping = lambda: True
                else:
                    backend.read_values = ["false"]
                result = self.request(controller, True)
                expected = Outcome.REFUSED if phase == "capture" else Outcome.UNCERTAIN
                state = State.DISABLED if phase == "capture" else State.UNKNOWN
                self.assert_result(result, expected, state, error=True)
                self.assertIn("TappingObservation", result.snapshot.error)

    def test_tapping_observations_are_immutable_and_strictly_typed(self):
        observation = TappingObservation(False, 7)
        with self.assertRaises(FrozenInstanceError):
            observation.revision = 8
        for enabled, revision, error in (
            (1, 0, TypeError), (None, 0, TypeError),
            (False, True, TypeError), (False, 1.0, TypeError),
            (False, -1, ValueError),
        ):
            with self.subTest(enabled=enabled, revision=revision), self.assertRaises(error):
                TappingObservation(enabled, revision)

    def test_fake_conditional_write_rejects_aba_and_same_value_writes(self):
        for aba in (False, True):
            with self.subTest(aba=aba):
                backend = FakeBackend()
                captured = backend.capture_tapping()
                if aba:
                    backend.tapping = False
                backend.tapping = True
                self.assertIsNone(backend.compare_and_write_tapping(captured, False))
                self.assertTrue(backend.tapping)
                current = backend.observation()
                written = backend.compare_and_write_tapping(current, False)
                self.assertEqual(written, TappingObservation(False, current.revision + 1))
                self.assertEqual(backend.read_tapping(), written)

    def test_same_value_external_write_also_invalidates_restoration(self):
        controller, backend = self.controller()
        self.request(controller, True)
        backend.tapping = False
        backend.calls.clear()
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertFalse(backend.tapping)
        self.assertEqual(backend.calls, [("read",), ("device", False)])

    def test_activation_conditional_conflict_refuses_without_device_request(self):
        controller, backend = self.controller()

        def external_aba(expected, enabled):
            backend.tapping = False
            backend.tapping = True

        backend.before_write = external_aba
        result = self.request(controller, True)
        self.assert_result(result, Outcome.REFUSED, State.DISABLED)
        self.assertTrue(backend.tapping)
        self.assertIsNone(backend.device_requested)
        self.assertEqual(backend.calls, [("capture",), ("write", False)])
        self.assertIn("changed", result.reason.lower())

    def test_restore_conditional_conflict_preserves_external_aba_after_recheck(self):
        controller, backend = self.controller()
        self.request(controller, True)

        def external_aba(expected, enabled):
            backend.tapping = True
            backend.tapping = False

        backend.before_write = external_aba
        backend.calls.clear()
        result = self.request(controller, False)
        self.assert_result(result, Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertFalse(backend.tapping)
        self.assertEqual(backend.calls, [
            ("read",), ("device", False), ("read",), ("write", True),
        ])
        self.assertIn("preserv", result.reason.lower())

    def test_aba_during_device_disable_is_rechecked(self):
        controller, backend = self.controller()
        self.request(controller, True)
        original_set = backend.set_device_enabled

        def external_aba(enabled):
            original_set(enabled)
            backend.tapping = True
            backend.tapping = False

        backend.set_device_enabled = external_aba
        backend.calls.clear()
        self.assert_result(self.request(controller, False), Outcome.APPLIED_UNVERIFIED, State.DISABLED)
        self.assertFalse(backend.tapping)
        self.assertEqual(backend.calls, [("read",), ("device", False), ("read",)])

    def test_activation_verification_aba_revokes_returned_token(self):
        controller, backend = self.controller()
        original_read = backend.read_tapping

        def external_aba():
            backend.tapping = True
            backend.tapping = False
            return original_read()

        backend.read_tapping = external_aba
        self.assert_result(self.request(controller, True), Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertIsNone(backend.device_requested)
        backend.read_tapping = original_read
        self.reconcile(controller, State.ENABLED)
        backend.calls.clear()
        self.request(controller, False)
        self.assertFalse(backend.tapping)
        self.assertEqual(backend.calls, [("device", False)])

    def test_failed_activation_write_never_invents_ownership_without_returned_token(self):
        for applied in (False, True):
            with self.subTest(applied=applied):
                controller, backend = self.controller()
                failures = backend.failures if applied else backend.before_failures
                failures[("write", 1)] = OSError("no acknowledged token")
                self.assert_result(self.request(controller, True), Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                self.assertIs(backend.tapping, not applied)
                self.assertIsNone(backend.device_requested)
                self.reconcile(controller, State.ENABLED)
                backend.tapping = False
                backend.calls.clear()
                self.request(controller, False)
                self.assertFalse(backend.tapping)
                self.assertEqual(backend.calls, [("device", False)])

    def test_device_failure_before_mutation_still_requires_reconciliation(self):
        controller, backend = self.controller(tapping=False)
        backend.before_failures[("device", 1)] = OSError("transport refused before write")
        result = self.request(controller, True)
        self.assert_result(result, Outcome.UNCERTAIN, State.UNKNOWN, error=True)
        self.assertIsNone(backend.device_requested)
        self.assertEqual(backend.calls, [("capture",), ("device", True)])

    def test_failed_restore_relinquishes_token_before_attempt(self):
        for applied in (False, True):
            with self.subTest(applied=applied):
                controller, backend = self.controller()
                self.request(controller, True)
                failures = backend.failures if applied else backend.before_failures
                failures[("write", 2)] = OSError("restore failed")
                self.assert_result(self.request(controller, False), Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                self.assertIs(backend.tapping, applied)
                self.reconcile(controller, State.ENABLED)
                backend.calls.clear()
                self.request(controller, False)
                self.assertEqual(backend.calls, [("device", False)])

    def test_invalid_conditional_write_tokens_cannot_grant_ownership(self):
        for token in (False, TappingObservation(True, 1), TappingObservation(False, 0)):
            with self.subTest(token=token):
                controller, backend = self.controller()
                backend.compare_and_write_tapping = lambda expected, enabled: token
                self.assert_result(self.request(controller, True), Outcome.UNCERTAIN, State.UNKNOWN, error=True)
                self.assertIsNone(backend.device_requested)
                self.reconcile(controller, State.ENABLED)
                backend.calls.clear()
                self.request(controller, False)
                self.assertEqual(backend.calls, [("device", False)])

    def test_preflight_interrupts_retain_state_and_original_exception(self):
        class UnprintableInterrupt(KeyboardInterrupt):
            def __str__(self):
                raise RuntimeError("cannot format interrupt")

        for phase in ("capture", "read"):
            with self.subTest(phase=phase):
                controller, backend = self.controller()
                if phase == "read":
                    self.request(controller, True)
                before = controller.snapshot()
                interrupt = UnprintableInterrupt()
                backend.failures[(phase, backend.counts.get(phase, 0) + 1)] = interrupt
                backend.calls.clear()
                with self.assertRaises(UnprintableInterrupt) as caught:
                    self.request(controller, phase == "capture")
                self.assertIs(caught.exception, interrupt)
                after = controller.snapshot()
                self.assertIs(after.state, before.state)
                self.assertFalse(after.busy)
                self.assertEqual(after.generation, before.generation + 2)
                self.assertIn("UnprintableInterrupt", after.error)
                self.assertEqual(backend.calls, [(phase,)])
                self.assert_result(self.request(controller, phase == "capture"), Outcome.APPLIED_UNVERIFIED,
                                   State.ENABLED if phase == "capture" else State.DISABLED)

    def test_invalid_arguments_never_call_backend(self):
        controller, backend = self.controller()
        for desired in (None, 0, 1, "false"):
            with self.subTest(desired=desired), self.assertRaises(TypeError):
                controller.set_enabled(desired, 0)
        for generation in (None, True, 1.0, "0"):
            with self.subTest(generation=generation), self.assertRaises(TypeError):
                controller.set_enabled(True, generation)
        with self.assertRaises(ValueError):
            controller.set_enabled(True, -1)
        with self.assertRaises(TypeError):
            Controller(backend, initial_state=True)
        with self.assertRaises(TypeError):
            controller.reconcile_from_trusted_driver(True, 0)
        self.assertEqual(backend.calls, [])
        self.assertEqual(controller.snapshot(), Snapshot(State.DISABLED, False, 0, None))

    def test_interrupt_after_write_marks_unknown_releases_busy_and_propagates(self):
        controller, backend = self.controller()
        backend.failures[("device", 1)] = KeyboardInterrupt("cancelled")
        with self.assertRaises(KeyboardInterrupt):
            self.request(controller, True)
        snapshot = controller.snapshot()
        self.assertIs(snapshot.state, State.UNKNOWN)
        self.assertFalse(snapshot.busy)
        self.assertIn("KeyboardInterrupt", snapshot.error)
        self.assert_result(self.request(controller, False), Outcome.REFUSED, State.UNKNOWN, error=True)

    def test_simultaneous_requests_admit_exactly_one_backend_operation(self):
        backend = EventBackend("capture")
        controller = Controller(backend, State.DISABLED)
        start = Barrier(3)
        rejected = Event()
        results = []
        errors = []

        def execute():
            try:
                start.wait(2)
                result = controller.set_enabled(True, 0)
                results.append(result)
                if result.outcome is Outcome.BUSY:
                    rejected.set()
            except BaseException as error:
                errors.append(error)

        workers = [Thread(target=execute, daemon=True) for _ in range(2)]
        for worker in workers:
            worker.start()
        try:
            start.wait(2)
            self.assertTrue(backend.entered.wait(2))
            self.assertTrue(rejected.wait(2), "competing request did not return BUSY")
            self.assertEqual(controller.snapshot(), Snapshot(State.DISABLED, True, 1, None))
        finally:
            backend.release.set()
            for worker in workers:
                worker.join(2)
        self.assertFalse(errors)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertCountEqual([result.outcome for result in results], [Outcome.BUSY, Outcome.APPLIED_UNVERIFIED])
        self.assertEqual(backend.calls, [
            ("capture",), ("write", False), ("read",), ("device", True),
        ])
        self.assertEqual(controller.snapshot(), Snapshot(State.ENABLED, False, 2, None))

    def test_backend_calls_do_not_block_query_or_competing_requests(self):
        for phase, count, deactivate in (
            ("capture", 1, False), ("write", 1, False),
            ("read", 1, False), ("device", 1, False),
            ("read", 2, True), ("device", 2, True),
            ("read", 3, True), ("write", 2, True), ("read", 4, True),
        ):
            with self.subTest(phase=phase, count=count, deactivate=deactivate):
                self.assert_backend_responsive(phase, count, deactivate)

    def assert_backend_responsive(self, phase, count, deactivate):
        backend = EventBackend(phase, count)
        controller = Controller(backend, initial_state=State.DISABLED)
        if deactivate:
            self.request(controller, True)
        before_operation = controller.snapshot()
        desired = State.DISABLED if deactivate else State.ENABLED
        results = []
        errors = []

        def activate():
            try:
                results.append(controller.set_enabled(not deactivate, before_operation.generation))
            except BaseException as error:
                errors.append(error)

        worker = Thread(target=activate, daemon=True)
        worker.start()
        probe_done = Event()
        observed = []

        def probe():
            try:
                snapshot = controller.snapshot()
                calls = backend.calls.copy()
                observed.append((snapshot, calls, [
                    controller.set_enabled(False, snapshot.generation),
                    controller.set_enabled(True, 0),
                    controller.reconcile_from_trusted_driver(State.DISABLED, snapshot.generation),
                ], backend.calls.copy()))
            except BaseException as error:
                errors.append(error)
            finally:
                probe_done.set()

        probe_thread = None
        try:
            self.assertTrue(backend.entered.wait(2), "operation never reached selected fake call")
            probe_thread = Thread(target=probe, daemon=True)
            probe_thread.start()
            self.assertTrue(probe_done.wait(1), "query/request blocked behind fake backend call")
            self.assertFalse(errors)
            snapshot, before, rejected, after = observed[0]
            self.assertEqual(snapshot, Snapshot(before_operation.state, True, before_operation.generation + 1, None))
            self.assertEqual(before, after)
            for result in rejected:
                self.assertIs(result.outcome, Outcome.BUSY)
                self.assertEqual(result.snapshot, snapshot)
                self.assertTrue(result.reason)
        finally:
            backend.release.set()
            worker.join(2)
            if probe_thread is not None:
                probe_thread.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors)
        self.assertEqual(len(results), 1)
        self.assert_result(results[0], Outcome.APPLIED_UNVERIFIED, desired)
        self.assertEqual(results[0].snapshot.generation, before_operation.generation + 2)
        calls = backend.calls.copy()
        for generation in (before_operation.generation, before_operation.generation + 1):
            result = controller.set_enabled(False, generation)
            self.assert_result(result, Outcome.CONFLICT, desired)
        self.assertEqual(backend.calls, calls)
        self.assertEqual(controller.snapshot(), results[0].snapshot)


if __name__ == "__main__":
    unittest.main()
