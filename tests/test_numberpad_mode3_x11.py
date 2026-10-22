"""Pure full-stack MODE3 tests: real adapters/runtime, synthetic XInput properties."""

import subprocess
import time
import unittest
from dataclasses import replace
from threading import Event
from unittest import mock

from test_numberpad_driver_adapter import Mode3MemoryDriver

from integrations.numberpad.controller import (
    Controller,
    Outcome,
    Snapshot,
    State,
    TappingPolicy,
)
from integrations.numberpad.dispatcher import Dispatcher
from integrations.numberpad.driver_adapter import Mode3DriverAdapter
from integrations.numberpad.x11_tapping import X11TappingAdapter

OFF = ("/usr/bin/xinput", "set-prop", "17", "--type=int", "--format=8",
       "libinput Tapping Enabled", "0")
ON = ("/usr/bin/xinput", "set-prop", "17", "--type=int", "--format=8",
      "libinput Tapping Enabled", "1")
READ = ("/usr/bin/xinput", "list-props", "17")


class SyntheticXInput:
    def __init__(self, driver, tapping):
        self.driver = driver
        self.current = b"1" if tapping else b"0"
        self.calls = []
        self.exit_after_apply = 0
        self.ignore_set = False
        self.default_only = False

    def __call__(self, argv, *, timeout, max_output_bytes):
        if argv not in (OFF, ON, READ) or (timeout, max_output_bytes) != (2.0, 65536):
            raise AssertionError("Unexpected XInput invocation or bounds")
        self.driver.call(argv)  # Shared-lock assertion and transport/setting ordering.
        self.calls.append(argv)
        if argv != READ:
            if not self.ignore_set:
                self.current = argv[-1].encode()
            return subprocess.CompletedProcess(argv, self.exit_after_apply, b"", b"synthetic setter")
        default = self.current if self.default_only else (b"1" if self.current == b"0" else b"0")
        output = b"Device 'Synthetic pad':\n\tlibinput Tapping Enabled Default (301): " + default + b"\n"
        if not self.default_only:
            output += b"\tlibinput Tapping Enabled (300): " + self.current + b"\n"
        return subprocess.CompletedProcess(argv, 0, output, b"")


class Mode3X11IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.spawn = mock.patch.object(subprocess, "Popen", side_effect=AssertionError("No processes"))
        self.spawn.start()
        self.addCleanup(self.spawn.stop)

    def make(self, *, tapping=True, state=State.DISABLED, refused=False):
        driver = Mode3MemoryDriver(state, tapping)
        runner = SyntheticXInput(driver, tapping)
        x11 = X11TappingAdapter(17, device_name="Synthetic pad", lifetime_id="synthetic-lifetime", runner=runner)
        driver.hooks = replace(driver.hooks, set_tapping_enabled=x11.set_tapping_enabled,
                               read_tapping_enabled=x11.read_tapping_enabled)
        driver.adapter = Mode3DriverAdapter(driver.hooks, mutation_lock=driver.lock)
        if refused:
            driver.observation = replace(driver.observation, mode3_profile_ready=False)
        controller = Controller(driver.adapter, state, tapping_policy=TappingPolicy.DRIVER_MODE3)
        runtime = Dispatcher(controller)
        self.addCleanup(lambda: self.assertTrue(runtime.close(2), "worker did not stop"))
        return driver, runner, runtime

    def submit(self, runtime, enabled):
        results, done = [], Event()

        def completed(result):
            results.append(result)
            done.set()

        runtime.submit(enabled, runtime.instance, runtime.query().generation, completed)
        self.assertTrue(done.wait(2), "command did not complete")
        deadline = time.monotonic() + 2
        while runtime.query().busy and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertEqual(runtime.query(), results[0].snapshot)
        return results[0]

    def assert_fault(self, driver, result, generation=2):
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertIs(result.snapshot.state, State.UNKNOWN)
        self.assertEqual(result.snapshot.generation, generation)
        self.assertFalse(result.snapshot.busy)
        self.assertIsNotNone(result.snapshot.error)
        self.assertTrue(driver.adapter.uncertain)

    def test_cycle_reads_current_not_opposite_default_and_forces_on_even_if_originally_off(self):
        for initial in (False, True):
            with self.subTest(initial=initial):
                driver, runner, runtime = self.make(tapping=initial)
                enabled = self.submit(runtime, True)
                self.assertIs(enabled.outcome, Outcome.APPLIED_UNVERIFIED)
                self.assertEqual(enabled.snapshot, Snapshot(State.ENABLED, False, 2, None))
                self.assertEqual(runner.current, b"0")
                self.assertIs(driver.transport_state, State.ENABLED)
                self.assertEqual(driver.events, ["observe", OFF, READ, "enable", "commit", "observe"])
                driver.observation = replace(driver.observation, owned_keys_down=1)
                disabled = self.submit(runtime, False)
                self.assertIs(disabled.outcome, Outcome.APPLIED_UNVERIFIED)
                self.assertEqual(disabled.snapshot, Snapshot(State.DISABLED, False, 4, None))
                self.assertEqual(runner.current, b"1")
                self.assertIs(driver.transport_state, State.DISABLED)
                self.assertEqual(driver.events[6:], ["observe", "release", "observe", "disable",
                                                     ON, READ, "commit", "observe"])
                self.assertEqual(driver.released_keys, [0])
                self.assertFalse(driver.adapter.uncertain)

    def test_setter_nonzero_exit_after_apply_is_uncertain_without_read_retry_or_rollback(self):
        driver, runner, runtime = self.make()
        runner.exit_after_apply = 7
        result = self.submit(runtime, True)
        self.assert_fault(driver, result)
        self.assertEqual(runner.current, b"0")
        self.assertEqual(runner.calls, [OFF])
        self.assertEqual(driver.events, ["observe", OFF])
        self.assertIs(driver.transport_state, State.DISABLED)
        self.assertIn("exit status 7", result.snapshot.error)
        refused = self.submit(runtime, True)
        self.assertIs(refused.outcome, Outcome.REFUSED)
        self.assertEqual(refused.snapshot, result.snapshot)
        self.assertEqual(runner.calls, [OFF])

    def test_readback_mismatch_is_uncertain_despite_successful_setter_and_matching_default(self):
        driver, runner, runtime = self.make()
        runner.ignore_set = True
        result = self.submit(runtime, True)
        self.assert_fault(driver, result)
        self.assertEqual(runner.current, b"1")
        self.assertEqual(driver.events, ["observe", OFF, READ])
        self.assertIs(driver.transport_state, State.DISABLED)
        self.assertIn("Tapping readback", result.snapshot.error)

    def test_default_only_is_not_accepted_as_current_readback(self):
        driver, runner, runtime = self.make()
        runner.default_only = True
        result = self.submit(runtime, True)
        self.assert_fault(driver, result)
        self.assertEqual(runner.current, b"0")
        self.assertEqual(driver.events, ["observe", OFF, READ])
        self.assertIs(driver.transport_state, State.DISABLED)
        self.assertIn("Missing libinput Tapping Enabled", result.snapshot.error)

    def test_disable_failure_never_prematurely_turns_tapping_on(self):
        driver, runner, runtime = self.make()
        self.assertIs(self.submit(runtime, True).outcome, Outcome.APPLIED_UNVERIFIED)
        driver.failures["disable"] = OSError("synthetic disable failure")
        result = self.submit(runtime, False)
        self.assert_fault(driver, result, generation=4)
        self.assertEqual(runner.current, b"0")
        self.assertEqual(runner.calls, [OFF, READ])
        self.assertEqual(driver.events[6:], ["observe", "release", "observe", "disable"])
        self.assertIs(driver.transport_state, State.ENABLED)
        self.assertIs(driver.observation.state, State.ENABLED)
        self.assertIn("synthetic disable failure", result.snapshot.error)

    def test_unknown_and_typed_admission_refusal_never_invoke_xinput(self):
        for state, refused, generation in ((State.UNKNOWN, False, 0), (State.DISABLED, True, 2)):
            with self.subTest(state=state):
                driver, runner, runtime = self.make(state=state, refused=refused)
                result = self.submit(runtime, True)
                self.assertIs(result.outcome, Outcome.REFUSED)
                self.assertIs(result.snapshot.state, state)
                self.assertEqual(result.snapshot.generation, generation)
                self.assertFalse(result.snapshot.busy)
                self.assertEqual(runner.current, b"1")
                self.assertEqual(runner.calls, [])
                self.assertEqual(driver.events, ["observe"] if refused else [])
                self.assertFalse(driver.adapter.uncertain)
                if refused:
                    self.assertIn("without mutation", result.reason)


if __name__ == "__main__":
    unittest.main()
