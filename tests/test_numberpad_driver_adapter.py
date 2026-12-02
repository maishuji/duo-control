"""Synthetic driver-owned hooks only; no driver source, services or device I/O."""

import unittest
from dataclasses import FrozenInstanceError, replace
from threading import Event, Lock, RLock, Thread
from typing import Any, cast

from integrations.numberpad import controller as controller_core
from integrations.numberpad import driver_adapter as adapter_core
from integrations.numberpad.controller import Controller, Outcome, State, TappingPolicy
from integrations.numberpad.dispatcher import Dispatcher
from integrations.numberpad.driver_adapter import (
    AdapterRefused,
    DriverAdapter,
    DriverHooks,
    DriverObservation,
    HookContractError,
)


class MemoryDriver:
    """Model already-split driver hooks and an acknowledged owned-key ledger."""

    def __init__(self, state=State.DISABLED):
        self.lock = RLock()
        self.observation = DriverObservation(
            state=state, ownership_ready=True, preserve_profile_ready=True,
            input_ready=True, system_numlock=True, active_contacts=0,
            owned_keys_down=0, conflicting_keys_down=0,
        )
        self.events = []
        self.failures = {}
        self.after_failures = {}
        self.actions = {}
        self.returns = {}
        self.tapping = True
        self.system_numlock: bool | None = True
        self.config = {"enabled": False, "touchpad_mode": 3}
        self.transport_state = state
        self.released_keys = []
        self.hooks = DriverHooks(
            observe=self.observe, enable_transport=self.enable_transport,
            disable_transport=self.disable_transport,
            release_owned_keys=self.release_owned_keys,
            commit_enabled=self.commit_enabled,
        )
        self.adapter = DriverAdapter(self.hooks, mutation_lock=self.lock)

    def call(self, name, apply=None):
        if not cast(Any, self.lock)._is_owned():
            raise AssertionError("hook ran outside injected driver lock")
        # Hook/producer code may reacquire the very same lock.
        with self.lock:
            self.events.append(name)
            if name in self.failures:
                raise self.failures[name]
            if name in self.actions:
                self.actions[name]()
            if apply is not None:
                apply()
            if name in self.after_failures:
                raise self.after_failures[name]
            return self.returns.get(name)

    def observe(self):
        self.call("observe")
        return self.observation

    def enable_transport(self):
        return self.call("enable", lambda: setattr(self, "transport_state", State.ENABLED))

    def disable_transport(self):
        return self.call("disable", lambda: setattr(self, "transport_state", State.DISABLED))

    def release_owned_keys(self):
        def acknowledged_release():
            count = self.observation.owned_keys_down
            if count is None:
                raise AssertionError("synthetic release needs a known ledger")
            self.released_keys.extend(range(count))
            self.observation = replace(self.observation, owned_keys_down=0)
        return self.call("release", acknowledged_release)

    def commit_enabled(self, enabled):
        state = State.ENABLED if enabled else State.DISABLED
        return self.call("commit", lambda: setattr(
            self, "observation", replace(self.observation, state=state),
        ))


class DriverAdapterTests(unittest.TestCase):
    def test_construction_is_inert_and_requires_all_hooks_and_real_reentrant_lock(self):
        driver = MemoryDriver()
        self.assertEqual(driver.events, [])
        for lock in (None, Lock(), object()):
            with self.subTest(lock=type(lock).__name__), self.assertRaises(TypeError):
                DriverAdapter(driver.hooks, mutation_lock=cast(Any, lock))
        with self.assertRaises(TypeError):
            DriverAdapter(cast(Any, None), mutation_lock=driver.lock)
        with self.assertRaises(TypeError):
            cast(Any, DriverHooks)(observe=driver.observe)
        for name in ("observe", "enable_transport", "disable_transport",
                     "release_owned_keys", "commit_enabled"):
            with self.subTest(hook=name), self.assertRaises(TypeError):
                replace(driver.hooks, **{name: None})
        self.assertEqual(driver.events, [])

    def test_default_observation_has_no_admission_and_is_immutable(self):
        driver = MemoryDriver()
        driver.observation = DriverObservation()
        with self.assertRaises(FrozenInstanceError):
            cast(Any, driver.observation).state = State.DISABLED
        for enabled in (True, False):
            with self.assertRaises(AdapterRefused):
                driver.adapter.set_device_enabled(enabled)
        self.assertEqual(driver.events, ["observe", "observe"])
        self.assertFalse(driver.adapter.uncertain)

    def test_each_unknown_false_or_invalid_prerequisite_refuses_without_mutation(self):
        invalid = {
            "state": (State.UNKNOWN, None, "Disabled"),
            "ownership_ready": (None, False, 1),
            "preserve_profile_ready": (None, False, 1),
            "input_ready": (None, False, 1),
            "system_numlock": (None, False, 1, "on"),
            "active_contacts": (None, -1, True, 1),
            "owned_keys_down": (None, -1, True, 1),
            "conflicting_keys_down": (None, -1, True, 1),
        }
        for name, values in invalid.items():
            for value in values:
                with self.subTest(field=name, value=value):
                    driver = MemoryDriver()
                    driver.observation = replace(driver.observation, **{name: value})
                    with self.assertRaises(AdapterRefused):
                        driver.adapter.set_device_enabled(True)
                    self.assertEqual(driver.events, ["observe"])
                    self.assertFalse(driver.adapter.uncertain)

    def test_disable_requires_ready_idle_profile_and_no_conflicting_keys(self):
        for name in ("ownership_ready", "preserve_profile_ready", "input_ready",
                     "active_contacts", "conflicting_keys_down", "owned_keys_down"):
            with self.subTest(field=name):
                driver = MemoryDriver(State.ENABLED)
                driver.observation = replace(driver.observation, **{name: None})
                with self.assertRaises(AdapterRefused):
                    driver.adapter.set_device_enabled(False)
                self.assertEqual(driver.events, ["observe"])
        for name in ("active_contacts", "conflicting_keys_down"):
            with self.subTest(field=name):
                driver = MemoryDriver(State.ENABLED)
                driver.observation = replace(driver.observation, **{name: 1})
                with self.assertRaises(AdapterRefused):
                    driver.adapter.set_device_enabled(False)
                self.assertEqual(driver.events, ["observe"])

    def test_disable_allows_numlock_off_or_unknown_without_writing_it(self):
        for numlock in (False, None):
            with self.subTest(numlock=numlock):
                driver = MemoryDriver(State.ENABLED)
                driver.system_numlock = numlock
                driver.observation = replace(driver.observation, system_numlock=numlock)
                driver.adapter.set_device_enabled(False)
                self.assertEqual(driver.events, ["observe", "release", "observe",
                                                 "disable", "commit", "observe"])
                self.assertIs(driver.system_numlock, numlock)

    def test_activation_order_is_transport_then_bookkeeping_no_preference_io(self):
        for tapping in (False, True):
            with self.subTest(tapping=tapping):
                driver = MemoryDriver()
                driver.tapping = tapping
                config = dict(driver.config)
                driver.adapter.set_device_enabled(True)
                self.assertEqual(driver.events, ["observe", "enable", "commit", "observe"])
                self.assertIs(driver.observation.state, State.ENABLED)
                self.assertIs(driver.transport_state, State.ENABLED)
                self.assertIs(driver.tapping, tapping)
                self.assertTrue(driver.system_numlock)
                self.assertEqual(driver.config, config)
                self.assertEqual(driver.released_keys, [])
                self.assertFalse(driver.adapter.uncertain)

    def test_disable_releases_owned_keys_before_device_and_success_bookkeeping(self):
        driver = MemoryDriver(State.ENABLED)
        driver.observation = replace(driver.observation, owned_keys_down=2)
        driver.actions["disable"] = lambda: self.assertEqual(driver.released_keys, [0, 1])
        driver.actions["commit"] = lambda: self.assertIs(driver.transport_state, State.DISABLED)
        driver.adapter.set_device_enabled(False)
        self.assertEqual(driver.events, ["observe", "release", "observe",
                                         "disable", "commit", "observe"])
        self.assertEqual(driver.observation.owned_keys_down, 0)
        self.assertIs(driver.observation.state, State.DISABLED)
        self.assertEqual(driver.config["enabled"], False)

    def test_noop_still_checks_admission_but_performs_no_mutations(self):
        for enabled, state in ((True, State.ENABLED), (False, State.DISABLED)):
            with self.subTest(enabled=enabled):
                driver = MemoryDriver(state)
                driver.adapter.set_device_enabled(enabled)
                self.assertEqual(driver.events, ["observe"])
                driver.adapter.close()
                with self.assertRaises(AdapterRefused):
                    driver.adapter.set_device_enabled(enabled)
                self.assertEqual(driver.events, ["observe"])

    def test_disabled_state_with_owned_keys_is_inconsistent_even_for_noop(self):
        driver = MemoryDriver()
        driver.observation = replace(driver.observation, owned_keys_down=1)
        with self.assertRaises(AdapterRefused):
            driver.adapter.set_device_enabled(False)
        self.assertEqual(driver.events, ["observe"])

    def test_preflight_is_nonmutating_and_never_reserves_future_admission(self):
        driver = MemoryDriver()
        self.assertEqual(driver.adapter.preflight(True), driver.observation)
        driver.observation = replace(driver.observation, active_contacts=1)
        with self.assertRaises(AdapterRefused):
            driver.adapter.set_device_enabled(True)
        self.assertEqual(driver.events, ["observe", "observe"])
        self.assertFalse(driver.adapter.uncertain)
        driver.observation = replace(driver.observation, active_contacts=0)
        driver.adapter.set_device_enabled(True)
        self.assertIs(driver.observation.state, State.ENABLED)

    def test_invalid_requested_values_do_not_call_hooks(self):
        for value in (None, 0, 1, "on"):
            for method in ("preflight", "set_device_enabled"):
                with self.subTest(value=value, method=method):
                    driver = MemoryDriver()
                    with self.assertRaises(TypeError):
                        getattr(driver.adapter, method)(value)
                    self.assertEqual(driver.events, [])

    def test_read_errors_propagate_original_exception_without_latching(self):
        for error in (OSError("read"), KeyboardInterrupt(), SystemExit()):
            driver = MemoryDriver()
            driver.failures["observe"] = error
            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)) as caught:
                driver.adapter.set_device_enabled(True)
            self.assertIs(caught.exception, error)
            self.assertFalse(driver.adapter.uncertain)
            self.assertEqual(driver.events, ["observe"])
            driver.failures.clear()
            driver.adapter.set_device_enabled(True)

    def test_bad_observation_is_refused_not_treated_as_truthy_evidence(self):
        for value in (None, True, {"state": State.DISABLED}):
            driver = MemoryDriver()
            driver.observation = cast(Any, value)
            with self.subTest(value=value), self.assertRaises(AdapterRefused):
                driver.adapter.set_device_enabled(True)
            self.assertFalse(driver.adapter.uncertain)
            self.assertEqual(driver.events, ["observe"])

    def test_all_mutation_failures_propagate_latch_and_never_retry_or_rollback(self):
        for stage in ("release", "enable", "disable", "commit"):
            for after in (False, True):
                for error in (OSError("uncertain"), KeyboardInterrupt(), SystemExit()):
                    with self.subTest(stage=stage, after=after, error=type(error).__name__):
                        enabling = stage == "enable"
                        driver = MemoryDriver(State.DISABLED if enabling else State.ENABLED)
                        if not enabling:
                            driver.observation = replace(driver.observation, owned_keys_down=2)
                        failures = driver.after_failures if after else driver.failures
                        failures[stage] = error
                        with self.assertRaises(type(error)) as caught:
                            driver.adapter.set_device_enabled(enabling)
                        self.assertIs(caught.exception, error)
                        self.assertTrue(driver.adapter.uncertain)
                        if stage != "commit":
                            self.assertNotIn("commit", driver.events)
                        if stage == "release":
                            self.assertNotIn("disable", driver.events)
                            self.assertEqual(driver.observation.owned_keys_down, 0 if after else 2)
                        events = list(driver.events)
                        failures.clear()
                        for enabled in (True, False):
                            with self.assertRaises(AdapterRefused):
                                driver.adapter.set_device_enabled(enabled)
                            with self.assertRaises(AdapterRefused):
                                driver.adapter.preflight(enabled)
                        self.assertEqual(driver.events, events)
                        driver.adapter.close()  # Faulted objects can still close admission.

    def test_partial_release_retains_unresolved_keys_and_prevents_disable(self):
        driver = MemoryDriver(State.ENABLED)
        driver.observation = replace(driver.observation, owned_keys_down=2)
        failure = OSError("second release flush was not acknowledged")

        def partially_release():
            driver.call("release-first-key")
            driver.released_keys.append(0)
            driver.observation = replace(driver.observation, owned_keys_down=1)
            driver.call("release-second-key")
            raise failure
        adapter = DriverAdapter(
            replace(driver.hooks, release_owned_keys=partially_release),
            mutation_lock=driver.lock,
        )
        with self.assertRaises(OSError) as caught:
            adapter.set_device_enabled(False)
        self.assertIs(caught.exception, failure)
        self.assertTrue(adapter.uncertain)
        self.assertEqual(driver.released_keys, [0])
        self.assertEqual(driver.observation.owned_keys_down, 1)
        self.assertIs(driver.observation.state, State.ENABLED)
        self.assertEqual(driver.events, ["observe", "release-first-key", "release-second-key"])
        with self.assertRaises(AdapterRefused):
            adapter.set_device_enabled(False)
        self.assertEqual(driver.observation.owned_keys_down, 1)

    def test_failure_releases_lock_and_clears_active_operation_for_driver_cleanup(self):
        for phase in ("observe", "release", "enable", "disable", "commit"):
            with self.subTest(phase=phase):
                driver = MemoryDriver(State.DISABLED if phase == "enable" else State.ENABLED)
                error = KeyboardInterrupt()
                driver.failures[phase] = error
                with self.assertRaises(KeyboardInterrupt) as caught:
                    driver.adapter.set_device_enabled(phase == "enable")
                self.assertIs(caught.exception, error)
                acquired = Event()

                def cleanup(driver=driver, acquired=acquired):
                    with driver.lock:
                        driver.adapter.close()
                        acquired.set()
                thread, errors = self.thread(cleanup)
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertTrue(acquired.is_set())
                self.assertTrue(driver.adapter.closing)

    def test_external_preference_changes_are_not_restored_on_failure_or_disable(self):
        driver = MemoryDriver()

        def external_changes():
            driver.tapping = False
            driver.config["touchpad_mode"] = 1
        driver.actions["enable"] = external_changes
        driver.adapter.set_device_enabled(True)
        driver.system_numlock = False
        driver.observation = replace(driver.observation, system_numlock=False)
        driver.after_failures["disable"] = OSError("lost completion")
        with self.assertRaises(OSError):
            driver.adapter.set_device_enabled(False)
        self.assertFalse(driver.tapping)
        self.assertFalse(driver.system_numlock)
        self.assertEqual(driver.config, {"enabled": False, "touchpad_mode": 1})
        self.assertIs(driver.observation.state, State.ENABLED)
        self.assertTrue(driver.adapter.uncertain)
        self.assertEqual(driver.events.count("commit"), 1)

    def test_release_must_acknowledge_empty_ledger_before_disable(self):
        driver = MemoryDriver(State.ENABLED)
        # An allegedly successful release that leaves a held key is not trusted.
        driver.actions["observe"] = lambda: setattr(driver, "observation", replace(
            driver.observation, owned_keys_down=1,
        ))
        with self.assertRaises(AdapterRefused):
            driver.adapter.set_device_enabled(False)
        self.assertEqual(driver.events, ["observe", "release", "observe"])
        self.assertTrue(driver.adapter.uncertain)

    def test_post_release_rechecks_every_admission_condition_and_unchanged_mode(self):
        changes = {"ownership_ready": False, "preserve_profile_ready": False,
                   "input_ready": False, "active_contacts": 1,
                   "conflicting_keys_down": 1, "state": State.DISABLED}
        for field, value in changes.items():
            with self.subTest(field=field):
                driver = MemoryDriver(State.ENABLED)
                driver.actions["release"] = lambda driver=driver, field=field, value=value: setattr(
                    driver, "observation", replace(driver.observation, **{field: value}),
                )
                with self.assertRaises(AdapterRefused):
                    driver.adapter.set_device_enabled(False)
                self.assertTrue(driver.adapter.uncertain)
                self.assertNotIn("disable", driver.events)

    def test_post_commit_requires_matching_state_and_ready_input_profile(self):
        for field, value in (("state", State.UNKNOWN), ("input_ready", False),
                             ("owned_keys_down", 1)):
            with self.subTest(field=field):
                driver = MemoryDriver()

                def observe_after_commit(driver=driver, field=field, value=value):
                    if "commit" in driver.events:
                        driver.observation = replace(driver.observation, **{field: value})
                driver.actions["observe"] = observe_after_commit
                with self.assertRaises(AdapterRefused):
                    driver.adapter.set_device_enabled(True)
                self.assertTrue(driver.adapter.uncertain)
                self.assertEqual(driver.events, ["observe", "enable", "commit", "observe"])
        driver = MemoryDriver()
        driver.hooks = replace(driver.hooks, commit_enabled=lambda enabled: None)
        adapter = DriverAdapter(driver.hooks, mutation_lock=driver.lock)
        with self.assertRaises(HookContractError):
            adapter.set_device_enabled(True)
        self.assertTrue(adapter.uncertain)

    def test_mutation_return_values_cannot_silently_report_failure_as_success(self):
        for stage in ("release", "enable", "disable", "commit"):
            with self.subTest(stage=stage):
                driver = MemoryDriver(State.DISABLED if stage == "enable" else State.ENABLED)
                driver.returns[stage] = False
                with self.assertRaises(HookContractError):
                    driver.adapter.set_device_enabled(stage == "enable")
                self.assertTrue(driver.adapter.uncertain)

    def test_post_mutation_observation_errors_latch_without_masking_interrupt(self):
        for phase in ("release", "commit"):
            for error in (OSError("observe"), KeyboardInterrupt()):
                with self.subTest(phase=phase, error=type(error).__name__):
                    driver = MemoryDriver(State.ENABLED)
                    driver.actions[phase] = lambda driver=driver, error=error: driver.failures.update(observe=error)
                    with self.assertRaises(type(error)) as caught:
                        driver.adapter.set_device_enabled(False)
                    self.assertIs(caught.exception, error)
                    self.assertTrue(driver.adapter.uncertain)

    def test_reentrant_transition_preflight_and_close_refuse_without_deadlock(self):
        for method, args in (("set_device_enabled", (False,)), ("preflight", (True,)),
                             ("close", ())):
            with self.subTest(method=method):
                driver = MemoryDriver()

                def nested_call(driver=driver, method=method, args=args):
                    with self.assertRaises(AdapterRefused):
                        getattr(driver.adapter, method)(*args)
                driver.actions["enable"] = nested_call
                driver.adapter.set_device_enabled(True)
                self.assertFalse(driver.adapter.uncertain)
                self.assertEqual(driver.events, ["observe", "enable", "commit", "observe"])

    def thread(self, target):
        errors = []

        def run():
            try:
                target()
            except BaseException as error:  # noqa: BLE001 - retain test-thread interrupts
                errors.append(error)
        thread = Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(lambda: thread.join(3))
        return thread, errors

    def test_shared_lock_excludes_transport_input_and_bookkeeping_until_completion(self):
        driver = MemoryDriver()
        entered, release, producer_attempting, producer_done = Event(), Event(), Event(), Event()
        self.addCleanup(release.set)

        def hold():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test did not release transport")
        driver.actions["enable"] = hold
        worker, errors = self.thread(lambda: driver.adapter.set_device_enabled(True))
        self.assertTrue(entered.wait(1))
        self.assertFalse(driver.lock.acquire(blocking=False))

        def producer():
            producer_attempting.set()
            with driver.lock:
                driver.call("producer-keymap-input-idle")
                producer_done.set()
        producer_thread, producer_errors = self.thread(producer)
        self.assertTrue(producer_attempting.wait(1))
        self.assertFalse(producer_done.wait(0.02))
        self.assertEqual(driver.events, ["observe", "enable"])
        release.set()
        worker.join(2)
        producer_thread.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(producer_thread.is_alive())
        self.assertEqual(errors + producer_errors, [])
        self.assertEqual(driver.events, ["observe", "enable", "commit", "observe",
                                         "producer-keymap-input-idle"])

    def test_concurrent_adapter_transitions_are_serial_not_overlapping(self):
        driver = MemoryDriver()
        entered, release, second_attempting = Event(), Event(), Event()
        self.addCleanup(release.set)

        def hold():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("transport not released")
        driver.actions["enable"] = hold
        first, errors = self.thread(lambda: driver.adapter.set_device_enabled(True))
        self.assertTrue(entered.wait(1))

        def disable():
            second_attempting.set()
            driver.adapter.set_device_enabled(False)
        second, second_errors = self.thread(disable)
        self.assertTrue(second_attempting.wait(1))
        self.assertEqual(driver.events, ["observe", "enable"])
        release.set()
        first.join(2)
        second.join(2)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors + second_errors, [])
        self.assertEqual(driver.events, ["observe", "enable", "commit", "observe",
                                         "observe", "release", "observe", "disable",
                                         "commit", "observe"])

    def test_close_waits_for_inflight_operation_then_gates_before_driver_teardown(self):
        driver = MemoryDriver()
        entered, release, close_attempting, closed = Event(), Event(), Event(), Event()
        self.addCleanup(release.set)

        def hold():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("transport not released")
        driver.actions["enable"] = hold
        worker, errors = self.thread(lambda: driver.adapter.set_device_enabled(True))
        self.assertTrue(entered.wait(1))

        def close():
            close_attempting.set()
            driver.adapter.close()
            with driver.lock:
                driver.call("teardown")
            closed.set()
        closer, close_errors = self.thread(close)
        self.assertTrue(close_attempting.wait(1))
        self.assertFalse(closed.wait(0.02))
        release.set()
        worker.join(2)
        closer.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertEqual(errors + close_errors, [])
        self.assertTrue(closed.is_set())
        self.assertEqual(driver.events, ["observe", "enable", "commit", "observe", "teardown"])
        events = list(driver.events)
        driver.adapter.close()
        for enabled in (True, False):
            with self.assertRaises(AdapterRefused):
                driver.adapter.set_device_enabled(enabled)
            with self.assertRaises(AdapterRefused):
                driver.adapter.preflight(enabled)
        self.assertEqual(driver.events, events)

    def test_owner_can_close_gate_reentrantly_while_holding_shared_lock(self):
        driver = MemoryDriver()
        with driver.lock:
            driver.adapter.close()
            with self.assertRaises(AdapterRefused):
                driver.adapter.set_device_enabled(True)
        self.assertEqual(driver.events, [])

    def test_controller_reconciliation_cannot_reopen_faulted_adapter_from_stale_memory(self):
        driver = MemoryDriver()
        driver.after_failures["enable"] = OSError("transport applied but acknowledgment lost")
        controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
        result = controller.set_enabled(True, 0)
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertIs(result.snapshot.state, State.UNKNOWN)
        self.assertTrue(driver.adapter.uncertain)
        self.assertIs(driver.transport_state, State.ENABLED)
        self.assertIs(driver.observation.state, State.DISABLED)
        events = list(driver.events)
        # Even erroneous owner reconciliation cannot turn old memory into a
        # license to repeat a possibly applied transition in this adapter.
        reconciled = controller.reconcile_from_trusted_driver(State.DISABLED, result.snapshot.generation)
        driver.after_failures.clear()
        result = controller.set_enabled(True, reconciled.snapshot.generation)
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertEqual(driver.events, events)
        self.assertTrue(driver.adapter.uncertain)

    def test_untrusted_observation_cannot_preserve_controller_known_state(self):
        valid = MemoryDriver().observation
        invalid = [None, True, {"state": State.DISABLED}, DriverObservation()]
        invalid.extend(replace(valid, state=cast(Any, state))
                       for state in (State.UNKNOWN, None, "Disabled"))
        for field in ("active_contacts", "owned_keys_down", "conflicting_keys_down"):
            invalid.extend(replace(valid, **{field: value}) for value in (None, -1, True))
        for field in ("ownership_ready", "preserve_profile_ready", "input_ready"):
            invalid.append(replace(valid, **{field: 1}))
        invalid.append(replace(valid, system_numlock=cast(Any, "on")))
        # A harmless readiness blocker must not mask invalid mode evidence.
        invalid.append(replace(valid, state=State.UNKNOWN, ownership_ready=False))
        invalid.append(replace(valid, owned_keys_down=None, ownership_ready=False))
        for enabled in (True, False):
            for observation in invalid:
                with self.subTest(enabled=enabled, observation=observation):
                    driver = MemoryDriver()
                    driver.observation = cast(Any, observation)
                    initial = State.DISABLED if enabled else State.ENABLED
                    controller = Controller(driver.adapter, initial, tapping_policy=TappingPolicy.PRESERVE)
                    result = controller.set_enabled(enabled, 0)
                    self.assertIs(result.outcome, Outcome.UNCERTAIN)
                    self.assertIs(result.snapshot.state, State.UNKNOWN)
                    self.assertEqual(result.snapshot.generation, 2)
                    self.assertFalse(result.snapshot.busy)
                    self.assertEqual(driver.events, ["observe"])
                    self.assertFalse(driver.adapter.uncertain)
                    with self.assertRaises(AdapterRefused) as caught:
                        driver.adapter.preflight(enabled)
                    self.assertNotIsInstance(caught.exception, controller_core.DeviceRequestRefused)
                    events = list(driver.events)
                    blocked = controller.set_enabled(enabled, 2)
                    self.assertIs(blocked.snapshot.state, State.UNKNOWN)
                    self.assertEqual(blocked.snapshot.generation, 2)
                    self.assertEqual(driver.events, events)

    def test_disabled_bookkeeping_with_owned_keys_is_not_a_harmless_refusal(self):
        for enabled in (True, False):
            for blocker in ({}, {"ownership_ready": False}, {"active_contacts": 1}):
                with self.subTest(enabled=enabled, blocker=blocker):
                    driver = MemoryDriver(State.DISABLED)
                    driver.observation = replace(driver.observation, owned_keys_down=1, **blocker)
                    initial = State.DISABLED if enabled else State.ENABLED
                    controller = Controller(driver.adapter, initial, tapping_policy=TappingPolicy.PRESERVE)
                    result = controller.set_enabled(enabled, 0)
                    self.assertIs(result.outcome, Outcome.UNCERTAIN)
                    self.assertIs(result.snapshot.state, State.UNKNOWN)
                    self.assertEqual(result.snapshot.generation, 2)
                    self.assertFalse(result.snapshot.busy)
                    self.assertEqual(driver.events, ["observe"])
                    self.assertEqual(driver.observation.owned_keys_down, 1)
                    self.assertFalse(driver.adapter.uncertain)
                    with self.assertRaises(AdapterRefused) as caught:
                        driver.adapter.preflight(enabled)
                    self.assertNotIsInstance(caught.exception, controller_core.DeviceRequestRefused)

    def test_harmless_preflight_retains_controller_state_and_can_retry_without_reconcile(self):
        cases = ((True, "active_contacts", 1), (True, "system_numlock", False),
                 (True, "system_numlock", None), (True, "ownership_ready", False),
                 (True, "ownership_ready", None), (True, "preserve_profile_ready", False),
                 (False, "active_contacts", 1), (False, "conflicting_keys_down", 1),
                 (False, "preserve_profile_ready", None), (False, "input_ready", False))
        for enabled, field, value in cases:
            with self.subTest(enabled=enabled, field=field):
                initial = State.DISABLED if enabled else State.ENABLED
                driver = MemoryDriver(initial)
                original = driver.observation
                driver.observation = replace(original, **{field: value})
                controller = Controller(driver.adapter, initial, tapping_policy=TappingPolicy.PRESERVE)
                result = controller.set_enabled(enabled, 0)
                self.assertIs(result.outcome, Outcome.REFUSED)
                self.assertIs(result.snapshot.state, initial)
                self.assertEqual(result.snapshot.generation, 2)
                self.assertFalse(result.snapshot.busy)
                self.assertEqual(driver.events, ["observe"])
                self.assertFalse(driver.adapter.uncertain)
                driver.observation = original
                retried = controller.set_enabled(enabled, 2)
                self.assertIs(retried.outcome, Outcome.APPLIED_UNVERIFIED)
                self.assertEqual(retried.snapshot.generation, 4)

    def test_only_adapter_validation_failures_are_typed_and_keep_original_cause(self):
        for method in ("preflight", "set_device_enabled"):
            with self.subTest(method=method):
                driver = MemoryDriver()
                driver.observation = replace(driver.observation, active_contacts=1)
                with self.assertRaises(controller_core.DeviceRequestRefused) as caught:
                    getattr(driver.adapter, method)(True)
                self.assertIsInstance(caught.exception.__cause__, AdapterRefused)
                self.assertIn("contacts", str(caught.exception))
                self.assertEqual(driver.events, ["observe"])
                self.assertFalse(driver.adapter.uncertain)

    def test_mutation_failures_remain_unknown_including_misplaced_typed_refusal(self):
        for phase in ("release", "enable", "disable", "commit"):
            for typed in (False, True):
                for after in (False, True):
                    with self.subTest(phase=phase, typed=typed, after=after):
                        enabled = phase == "enable"
                        initial = State.DISABLED if enabled else State.ENABLED
                        driver = MemoryDriver(initial)
                        error_type = controller_core.DeviceRequestRefused if typed else OSError
                        error = error_type("callback failure")
                        failures = driver.after_failures if after else driver.failures
                        failures[phase] = error
                        controller = Controller(driver.adapter, initial, tapping_policy=TappingPolicy.PRESERVE)
                        result = controller.set_enabled(enabled, 0)
                        self.assertIs(result.outcome, Outcome.UNCERTAIN)
                        self.assertIs(result.snapshot.state, State.UNKNOWN)
                        self.assertEqual(result.snapshot.generation, 2)
                        self.assertFalse(result.snapshot.busy)
                        self.assertTrue(driver.adapter.uncertain)
                        if phase != "commit":
                            self.assertNotIn("commit", driver.events)
                        events = list(driver.events)
                        failures.clear()
                        # Closing must not hide preexisting uncertainty either.
                        driver.adapter.close()
                        reconciled = controller.reconcile_from_trusted_driver(initial, 2)
                        result = controller.set_enabled(enabled, reconciled.snapshot.generation)
                        self.assertIs(result.outcome, Outcome.UNCERTAIN)
                        self.assertIs(result.snapshot.state, State.UNKNOWN)
                        self.assertEqual(driver.events, events)

    def test_post_mutation_validation_refusal_never_preserves_controller_state(self):
        for phase in ("release", "commit"):
            with self.subTest(phase=phase):
                driver = MemoryDriver(State.ENABLED)
                driver.actions[phase] = lambda driver=driver: setattr(
                    driver, "observation", replace(driver.observation, input_ready=False),
                )
                controller = Controller(driver.adapter, State.ENABLED, tapping_policy=TappingPolicy.PRESERVE)
                result = controller.set_enabled(False, 0)
                self.assertIs(result.outcome, Outcome.UNCERTAIN)
                self.assertIs(result.snapshot.state, State.UNKNOWN)
                self.assertEqual(result.snapshot.generation, 2)
                self.assertTrue(driver.adapter.uncertain)
                self.assertEqual(driver.events.count("disable"), int(phase == "commit"))

    def test_unprintable_misplaced_refusal_preserves_cause_without_formatting_it(self):
        class UnprintableRefusal(controller_core.DeviceRequestRefused):
            def __str__(self):
                raise KeyboardInterrupt("cannot format hook error")

        driver = MemoryDriver()
        error = UnprintableRefusal()
        driver.after_failures["enable"] = error
        with self.assertRaises(HookContractError) as caught:
            driver.adapter.set_device_enabled(True)
        self.assertIs(caught.exception.__cause__, error)
        self.assertTrue(driver.adapter.uncertain)
        self.assertEqual(driver.events, ["observe", "enable"])

    def test_misplaced_hook_refusal_keeps_cause_but_cannot_claim_no_mutation(self):
        for phase in ("observe", "release", "enable", "disable", "commit"):
            with self.subTest(phase=phase):
                driver = MemoryDriver(State.DISABLED if phase == "enable" else State.ENABLED)
                error = controller_core.DeviceRequestRefused("not an adapter admission decision")
                driver.failures[phase] = error
                with self.assertRaises(HookContractError) as caught:
                    driver.adapter.set_device_enabled(phase == "enable")
                self.assertIs(caught.exception.__cause__, error)
                self.assertNotIsInstance(caught.exception, controller_core.DeviceRequestRefused)
                self.assertEqual(driver.adapter.uncertain, phase != "observe")

    def test_observation_errors_remain_conservative_controller_failures(self):
        for error in (AdapterRefused("observe failed"), OSError("read failed"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                driver = MemoryDriver()
                driver.failures["observe"] = error
                controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
                if isinstance(error, Exception):
                    result = controller.set_enabled(True, 0)
                    self.assertIs(result.outcome, Outcome.UNCERTAIN)
                else:
                    with self.assertRaises(KeyboardInterrupt) as caught:
                        controller.set_enabled(True, 0)
                    self.assertIs(caught.exception, error)
                self.assertIs(controller.snapshot().state, State.UNKNOWN)
                self.assertFalse(controller.snapshot().busy)
                self.assertEqual(controller.snapshot().generation, 2)
                self.assertEqual(driver.events, ["observe"])
                self.assertFalse(driver.adapter.uncertain)

    def test_clean_closing_gate_is_harmless_but_reentrant_gate_is_not(self):
        driver = MemoryDriver()
        driver.adapter.close()
        controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
        result = controller.set_enabled(True, 0)
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertIs(result.snapshot.state, State.DISABLED)
        self.assertEqual(result.snapshot.generation, 2)
        self.assertEqual(driver.events, [])

        driver = MemoryDriver()

        def reenter():
            driver.adapter.preflight(True)
        driver.actions["enable"] = reenter
        controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
        result = controller.set_enabled(True, 0)
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertIs(result.snapshot.state, State.UNKNOWN)
        self.assertTrue(driver.adapter.uncertain)

    def test_preserve_controller_dispatcher_composition_and_refusal(self):
        driver = MemoryDriver()
        controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
        dispatcher = Dispatcher(controller)
        self.addCleanup(lambda: self.assertTrue(dispatcher.close(2)))
        done, results = Event(), []

        def completed(result):
            results.append(result)
            done.set()
        self.assertIsNone(dispatcher.submit(True, dispatcher.instance, 0, completed))
        self.assertTrue(done.wait(2))
        self.assertTrue(dispatcher.close(2))
        self.assertIs(results[0].outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertIs(results[0].snapshot.state, State.ENABLED)
        self.assertEqual(driver.events, ["observe", "enable", "commit", "observe"])
        driver.adapter.close()

        driver = MemoryDriver()
        driver.observation = replace(driver.observation, system_numlock=False)
        controller = Controller(driver.adapter, State.DISABLED, tapping_policy=TappingPolicy.PRESERVE)
        result = controller.set_enabled(True, 0)
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertIs(result.snapshot.state, State.DISABLED)
        self.assertEqual(result.snapshot.generation, 2)
        self.assertEqual(driver.events, ["observe"])
        self.assertFalse(driver.adapter.uncertain)


class Mode3MemoryDriver(MemoryDriver):
    """Explicit MODE3 tapping hooks, without CAS, revisions or preference capture."""

    def __init__(self, state=State.DISABLED, tapping=True):
        super().__init__(state)
        self.tapping = tapping
        self.observation = replace(
            self.observation, preserve_profile_ready=None, mode3_profile_ready=True,
        )
        self.hooks = adapter_core.Mode3DriverHooks(
            observe=self.observe, enable_transport=self.enable_transport,
            disable_transport=self.disable_transport,
            release_owned_keys=self.release_owned_keys, commit_enabled=self.commit_enabled,
            set_tapping_enabled=self.set_tapping_enabled,
            read_tapping_enabled=self.read_tapping_enabled,
        )
        self.adapter = adapter_core.Mode3DriverAdapter(self.hooks, mutation_lock=self.lock)

    def set_tapping_enabled(self, enabled):
        return self.call("tap-on" if enabled else "tap-off", lambda: setattr(self, "tapping", enabled))

    def read_tapping_enabled(self):
        self.call("read-tap")
        return self.returns.get("read-tap", self.tapping)


class Mode3DriverAdapterTests(unittest.TestCase):
    thread = DriverAdapterTests.thread

    def controller(self, driver):
        return Controller(driver.adapter, driver.observation.state, tapping_policy=TappingPolicy.DRIVER_MODE3)

    def assert_terminal(self, driver, controller, result):
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertIs(result.snapshot.state, State.UNKNOWN)
        self.assertEqual(result.snapshot.generation, 2)
        self.assertFalse(result.snapshot.busy)
        self.assertTrue(driver.adapter.uncertain)
        events = list(driver.events)
        self.assertIs(controller.set_enabled(True, 2).outcome, Outcome.REFUSED)
        # Reconciliation and close cannot disguise the adapter's terminal fault.
        controller.reconcile_from_trusted_driver(driver.observation.state, 2)
        driver.adapter.close()
        enabled = controller.snapshot().state is State.DISABLED
        retried = controller.set_enabled(enabled, 3)
        self.assertIs(retried.outcome, Outcome.UNCERTAIN)
        for method in (driver.adapter.preflight, driver.adapter.set_device_enabled):
            for desired in (False, True):
                with self.assertRaises(AdapterRefused) as caught:
                    method(desired)
                self.assertNotIsInstance(caught.exception, controller_core.DeviceRequestRefused)
        self.assertEqual(driver.events, events)

    def test_construction_requires_explicit_tapping_hooks_and_shared_rlock_without_io(self):
        driver = Mode3MemoryDriver()
        self.assertIsInstance(driver.hooks, DriverHooks)
        self.assertIsNone(DriverObservation().mode3_profile_ready)
        with self.assertRaises(FrozenInstanceError):
            cast(Any, driver.observation).mode3_profile_ready = False
        for name in ("observe", "enable_transport", "disable_transport", "release_owned_keys",
                     "commit_enabled", "set_tapping_enabled", "read_tapping_enabled"):
            with self.subTest(name=name), self.assertRaises(TypeError):
                replace(driver.hooks, **{name: None})
        with self.assertRaises(TypeError):
            cast(Any, adapter_core.Mode3DriverHooks)(
                observe=driver.observe, enable_transport=driver.enable_transport,
                disable_transport=driver.disable_transport,
                release_owned_keys=driver.release_owned_keys, commit_enabled=driver.commit_enabled,
            )
        with self.assertRaises(TypeError):
            adapter_core.Mode3DriverAdapter(MemoryDriver().hooks, mutation_lock=driver.lock)
        # The preserve adapter must never silently accept MODE3 hooks.
        with self.assertRaises(TypeError):
            DriverAdapter(driver.hooks, mutation_lock=driver.lock)
        for lock in (None, Lock(), object()):
            with self.assertRaises(TypeError):
                adapter_core.Mode3DriverAdapter(driver.hooks, mutation_lock=cast(Any, lock))
        self.assertEqual(driver.events, [])

    def test_full_cycle_forces_off_then_on_even_for_initial_false_without_capture(self):
        for tapping in (False, True):
            with self.subTest(tapping=tapping):
                driver = Mode3MemoryDriver(tapping=tapping)
                controller = self.controller(driver)
                config = dict(driver.config)
                for cycle in range(2):
                    result = controller.set_enabled(True, cycle * 4)
                    self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
                    self.assertFalse(driver.tapping)
                    driver.observation = replace(driver.observation, owned_keys_down=2)
                    # External changes are not captured or promised preservation.
                    driver.tapping = False
                    result = controller.set_enabled(False, cycle * 4 + 2)
                    self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
                    self.assertTrue(driver.tapping)
                self.assertEqual(driver.events, [
                    "observe", "tap-off", "read-tap", "enable", "commit", "observe",
                    "observe", "release", "observe", "disable", "tap-on", "read-tap", "commit", "observe",
                ] * 2)
                self.assertIsNone(driver.observation.preserve_profile_ready)
                self.assertEqual(driver.released_keys, [0, 1, 0, 1])
                self.assertEqual(driver.config, config)
                self.assertTrue(driver.system_numlock)
                self.assertFalse(driver.adapter.uncertain)

    def test_initial_enabled_disable_forces_on_without_inventing_initial_preference(self):
        for tapping in (False, True):
            driver = Mode3MemoryDriver(State.ENABLED, tapping)
            driver.observation = replace(driver.observation, system_numlock=None)
            result = self.controller(driver).set_enabled(False, 0)
            self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
            self.assertTrue(driver.tapping)
            self.assertEqual(driver.events, ["observe", "release", "observe", "disable",
                                             "tap-on", "read-tap", "commit", "observe"])

    def test_noops_are_bookkeeping_not_tapping_repair(self):
        for enabled, state in ((True, State.ENABLED), (False, State.DISABLED)):
            driver = Mode3MemoryDriver(state, tapping=enabled)
            controller = self.controller(driver)
            before = controller.snapshot()
            self.assertIs(controller.set_enabled(enabled, 0).outcome, Outcome.UNCHANGED)
            self.assertEqual(controller.snapshot(), before)
            self.assertEqual(driver.events, [])
            self.assertIs(driver.tapping, enabled)
            driver.adapter.set_device_enabled(enabled)
            self.assertEqual(driver.events, ["observe"])
            self.assertIs(driver.tapping, enabled)

    def test_profiles_are_distinct_and_preserve_adapter_stays_strict(self):
        for ready in (None, False):
            driver = Mode3MemoryDriver()
            driver.observation = replace(driver.observation, mode3_profile_ready=ready,
                                         preserve_profile_ready=True)
            with self.assertRaises(controller_core.DeviceRequestRefused):
                driver.adapter.set_device_enabled(True)
            self.assertEqual(driver.events, ["observe"])
            driver = MemoryDriver()
            driver.observation = replace(driver.observation, mode3_profile_ready=True,
                                         preserve_profile_ready=ready)
            with self.assertRaises(controller_core.DeviceRequestRefused):
                driver.adapter.set_device_enabled(True)
            self.assertEqual(driver.events, ["observe"])

    def test_harmless_preflight_blockers_retain_state_and_can_retry(self):
        cases = [(name, value) for name in ("ownership_ready", "mode3_profile_ready", "input_ready")
                 for value in (None, False)]
        cases += [("active_contacts", 1), ("conflicting_keys_down", 1)]
        for enabled in (False, True):
            blockers = cases + ([("system_numlock", None), ("system_numlock", False)] if enabled else [])
            for name, value in blockers:
                with self.subTest(enabled=enabled, name=name, value=value):
                    driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED)
                    original = driver.observation
                    controller = self.controller(driver)
                    driver.observation = replace(original, **{name: value})
                    result = controller.set_enabled(enabled, 0)
                    self.assertIs(result.outcome, Outcome.REFUSED)
                    self.assertIs(result.snapshot.state, original.state)
                    self.assertEqual(result.snapshot.generation, 2)
                    self.assertEqual(driver.events, ["observe"])
                    self.assertFalse(driver.adapter.uncertain)
                    driver.observation = original
                    self.assertIs(controller.set_enabled(enabled, 2).outcome, Outcome.APPLIED_UNVERIFIED)

    def test_preflight_does_not_reserve_admission_and_never_reads_tapping(self):
        driver = Mode3MemoryDriver()
        self.assertEqual(driver.adapter.preflight(True), driver.observation)
        driver.observation = replace(driver.observation, active_contacts=1)
        with self.assertRaises(controller_core.DeviceRequestRefused):
            driver.adapter.set_device_enabled(True)
        self.assertEqual(driver.events, ["observe", "observe"])
        self.assertFalse(driver.adapter.uncertain)

    def test_malformed_mode3_evidence_is_not_harmless_refusal(self):
        for changes in ({"mode3_profile_ready": 1}, {"state": State.UNKNOWN},
                        {"owned_keys_down": 1}, {"active_contacts": True},
                        {"input_ready": 1}, {"system_numlock": "on"}):
            driver = Mode3MemoryDriver()
            controller = self.controller(driver)
            driver.observation = replace(driver.observation, ownership_ready=False, **changes)
            result = controller.set_enabled(True, 0)
            self.assertIs(result.outcome, Outcome.UNCERTAIN)
            self.assertIs(result.snapshot.state, State.UNKNOWN)
            self.assertEqual(driver.events, ["observe"])
            self.assertFalse(driver.adapter.uncertain)

    def test_setter_failure_before_and_after_effect_is_terminal_in_both_directions(self):
        for enabled in (False, True):
            for after in (False, True):
                for error in (OSError("setter"), controller_core.DeviceRequestRefused("misplaced")):
                    with self.subTest(enabled=enabled, after=after, error=type(error).__name__):
                        driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED,
                                                   tapping=enabled)
                        controller = self.controller(driver)
                        failures = driver.after_failures if after else driver.failures
                        stage = "tap-off" if enabled else "tap-on"
                        failures[stage] = error
                        result = controller.set_enabled(enabled, 0)
                        self.assertIs(driver.tapping, not enabled if after else enabled)
                        self.assertEqual(driver.events, ["observe", "tap-off"] if enabled else
                                         ["observe", "release", "observe", "disable", "tap-on"])
                        self.assert_terminal(driver, controller, result)

    def test_setter_requires_none_ack_and_readback_requires_actual_matching_bool(self):
        for enabled in (False, True):
            stage = "tap-off" if enabled else "tap-on"
            for name, values in ((stage, (False, True, 0, "ok")),
                                 ("read-tap", (None, 0, 1, "false", [], {}, enabled))):
                for value in values:
                    with self.subTest(enabled=enabled, name=name, value=value):
                        driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED)
                        controller = self.controller(driver)
                        driver.returns[name] = value
                        result = controller.set_enabled(enabled, 0)
                        self.assertNotIn("commit", driver.events)
                        if enabled:
                            self.assertNotIn("enable", driver.events)
                        if name == stage:
                            self.assertNotIn("read-tap", driver.events)
                        self.assert_terminal(driver, controller, result)

    def test_readback_errors_and_interrupts_latch_without_rollback(self):
        for enabled in (False, True):
            for stage in ("tap-off" if enabled else "tap-on", "read-tap"):
                for error in (OSError("read"), KeyboardInterrupt(), SystemExit()):
                    with self.subTest(enabled=enabled, stage=stage, error=type(error).__name__):
                        driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED)
                        driver.after_failures[stage] = error
                        controller = self.controller(driver)
                        if isinstance(error, Exception):
                            result = controller.set_enabled(enabled, 0)
                            self.assert_terminal(driver, controller, result)
                        else:
                            with self.assertRaises(type(error)) as caught:
                                controller.set_enabled(enabled, 0)
                            self.assertIs(caught.exception, error)
                            self.assertIs(controller.snapshot().state, State.UNKNOWN)
                            self.assertFalse(controller.snapshot().busy)
                            self.assertTrue(driver.adapter.uncertain)
                        self.assertIs(driver.tapping, not enabled)
                        self.assertNotIn("commit", driver.events)
                        self.assertEqual(driver.events.count("tap-off") + driver.events.count("tap-on"), 1)

    def test_transport_input_and_commit_failures_never_restore_or_prematurely_reenable(self):
        cases = ((True, "enable"), (True, "commit"), (False, "release"),
                 (False, "disable"), (False, "commit"))
        for enabled, stage in cases:
            for after in (False, True):
                for error in (OSError("mutation"), controller_core.DeviceRequestRefused("misplaced")):
                    with self.subTest(enabled=enabled, stage=stage, after=after, error=type(error).__name__):
                        driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED,
                                                   tapping=enabled)
                        controller = self.controller(driver)
                        failures = driver.after_failures if after else driver.failures
                        failures[stage] = error
                        result = controller.set_enabled(enabled, 0)
                        if enabled or stage != "commit":
                            self.assertFalse(driver.tapping)
                            self.assertNotIn("tap-on", driver.events)
                        else:
                            self.assertTrue(driver.tapping)
                        if stage == "release":
                            self.assertNotIn("disable", driver.events)
                        self.assert_terminal(driver, controller, result)

    def test_post_release_checks_prevent_transport_and_tapping_on(self):
        for changes in ({"mode3_profile_ready": False}, {"active_contacts": 1},
                        {"input_ready": False}, {"conflicting_keys_down": 1},
                        {"ownership_ready": False}, {"state": State.DISABLED},
                        {"owned_keys_down": 1}):
            driver = Mode3MemoryDriver(State.ENABLED, tapping=False)
            controller = self.controller(driver)

            def change_observation(driver=driver, changes=changes):
                if "release" in driver.events:
                    driver.observation = replace(driver.observation, **changes)
            driver.actions["observe"] = change_observation
            result = controller.set_enabled(False, 0)
            self.assertIs(result.outcome, Outcome.UNCERTAIN)
            self.assertTrue(driver.adapter.uncertain)
            self.assertFalse(driver.tapping)
            self.assertEqual(driver.events, ["observe", "release", "observe"])

    def test_completion_requires_matching_mode_ready_profile_and_empty_ledger(self):
        for changes in ({"state": State.DISABLED}, {"mode3_profile_ready": False},
                        {"input_ready": False}, {"owned_keys_down": 1}):
            driver = Mode3MemoryDriver()
            controller = self.controller(driver)

            def change_observation(driver=driver, changes=changes):
                if "commit" in driver.events:
                    driver.observation = replace(driver.observation, **changes)
            driver.actions["observe"] = change_observation
            result = controller.set_enabled(True, 0)
            self.assertIs(result.outcome, Outcome.UNCERTAIN)
            self.assertIs(result.snapshot.state, State.UNKNOWN)
            self.assertTrue(driver.adapter.uncertain)
            self.assertFalse(driver.tapping)
            self.assertEqual(driver.events, ["observe", "tap-off", "read-tap", "enable", "commit", "observe"])

    def test_hook_cannot_supply_harmless_refusal_even_before_mutation(self):
        for stage in ("observe", "tap-off", "read-tap", "enable", "commit"):
            driver = Mode3MemoryDriver()
            error = controller_core.DeviceRequestRefused("not adapter admission")
            driver.failures[stage] = error
            with self.assertRaises(HookContractError) as caught:
                driver.adapter.set_device_enabled(True)
            self.assertIs(caught.exception.__cause__, error)
            self.assertEqual(driver.adapter.uncertain, stage != "observe")

    def test_clean_close_is_harmless_and_reentrancy_at_tapping_step_is_not(self):
        driver = Mode3MemoryDriver()
        driver.adapter.close()
        result = self.controller(driver).set_enabled(True, 0)
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertEqual(driver.events, [])
        driver = Mode3MemoryDriver()
        controller = self.controller(driver)
        driver.actions["tap-off"] = lambda: driver.adapter.preflight(True)
        result = controller.set_enabled(True, 0)
        self.assert_terminal(driver, controller, result)

    def test_shared_lock_covers_tapping_readback_through_checked_completion(self):
        for stage in ("tap-off", "read-tap", "tap-on"):
            with self.subTest(stage=stage):
                enabled = stage != "tap-on"
                driver = Mode3MemoryDriver(State.DISABLED if enabled else State.ENABLED)
                entered, release, attempted, done = Event(), Event(), Event(), Event()
                self.addCleanup(release.set)

                def hold(entered=entered, release=release):
                    entered.set()
                    if not release.wait(3):
                        raise TimeoutError("test did not release tapping hook")
                driver.actions[stage] = hold
                worker, errors = self.thread(
                    lambda driver=driver, enabled=enabled: driver.adapter.set_device_enabled(enabled),
                )
                self.assertTrue(entered.wait(1))
                self.assertFalse(driver.lock.acquire(blocking=False))

                def producer(driver=driver, attempted=attempted, done=done):
                    attempted.set()
                    with driver.lock:
                        driver.call("producer")
                        done.set()
                other, other_errors = self.thread(producer)
                try:
                    self.assertTrue(attempted.wait(1))
                    self.assertFalse(done.wait(0.02))
                finally:
                    release.set()
                    worker.join(2)
                    other.join(2)
                self.assertFalse(worker.is_alive())
                self.assertFalse(other.is_alive())
                self.assertEqual(errors + other_errors, [])
                self.assertEqual(driver.events[-3:], ["commit", "observe", "producer"])


if __name__ == "__main__":
    unittest.main()
