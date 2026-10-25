"""Real selected owner/policy/producer, synthetic source and external resources."""

import unittest
from dataclasses import replace
from threading import Event, Thread
from unittest import mock

import test_numberpad_controlled_driver as fixtures

from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.controller import State
from integrations.numberpad.observation_policy import Action, Reading
from integrations.numberpad.observation_producer import SourceReadings, TickResult
from integrations.numberpad.observation_reader import (
    ConflictEvidence,
    IdentityLossError,
    SourceEvidence,
)


class ObservationRuntimeTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime

    def bound(self, *, enabled=False, **preferences):
        b, ns, ui, bus, settings = self.runtime(enabled=False)
        fixtures.listener_dependencies(ns)
        self.clock = [100]
        b._clock = lambda: self.clock[0]
        b.apply_configuration(DriverConfiguration(model_backlight_levels=("0x01", "0x08"),
            **preferences), expected_revision=0)
        b.resynchronize((-1, -1), current_slot=0)
        if enabled:
            ns["numlock"] = True  # Trusted fixture bookkeeping, not saved flags.
            b.dispatcher.reconcile_from_trusted_driver(State.ENABLED, b.dispatcher.query().generation)
        self.sample = SourceReadings(Reading.ON, Reading.ON, 100, conflicting_keys_down=0)
        self.read_action = None
        self.reads = []

        def read(epoch, *, timeout):
            self.assertFalse(b._owns_lock())
            self.reads.append(epoch)
            if self.read_action:
                return self.read_action()
            return self.sample

        producer = b.bind_observations(read, interval=60, read_timeout=1, max_observation_age=2)
        self.addCleanup(producer.stop, 2)
        return b, ns, ui, bus, settings, producer

    def wait_command(self, b):
        with b.dispatcher._condition:
            self.assertTrue(b.dispatcher._condition.wait_for(lambda: b.dispatcher._job is None, 2))

    def activity(self, b):
        with b.event(fixtures.event(3, 53, 50)):
            pass
        with b.event(fixtures.event(0, 0, 0)):
            pass

    def test_binding_requires_configuration_and_only_one_owner(self):
        b, _, _, _, _ = self.runtime(enabled=False)
        with self.assertRaises(RuntimeError):
            b.bind_observations(lambda *a, **k: self.fail("reader invoked"))
        b, _, _, _, _, producer = self.bound()
        with self.assertRaises(RuntimeError):
            b.bind_observations(lambda *a, **k: self.fail("second reader"))
        self.assertFalse(self.reads)
        self.assertEqual(producer.metrics.ticks_started, 0)

    def test_selected_owner_starts_one_worker_once_without_binding_io(self):
        b, _, _, _, _, producer = self.bound()
        self.assertEqual(self.reads, [])
        read_started = Event()
        sample = SourceReadings(Reading.OFF, Reading.ON, 100, conflicting_keys_down=0)
        self.read_action = lambda: (read_started.set(), sample)[1]
        self.assertTrue(b.start_observations())
        self.assertFalse(b.start_observations())
        self.assertTrue(read_started.wait(1))
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(producer.metrics.ticks_started, 1)
        self.wait_command(b)
        self.assertFalse(b.close(0))
        self.assertTrue(producer._quiescent.wait(1))
        self.assertTrue(b.close(1))
        self.assertFalse(b.start_observations())
        self.assertEqual(len(self.reads), 1)

    def test_close_while_worker_reader_is_blocked_discards_late_result(self):
        b, _, _, _, _, producer = self.bound()
        entered, release = Event(), Event()
        def read():
            entered.set()
            release.wait(2)
            return self.sample
        self.read_action = read
        self.assertTrue(b.start_observations())
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(b.close(0))
            release.set()
            self.assertTrue(producer._quiescent.wait(2))
            self.assertTrue(b.close(1))
            self.assertIsNone(b.observe().system_numlock)
            self.assertEqual(producer.metrics.ticks_consumed, 0)
        finally:
            release.set()

    def test_owner_reader_factory_binds_both_selected_device_identities(self):
        b, _, _, _, _, _ = self.bound()
        calls = []
        def evidence(device, reading):
            return SourceEvidence(b.dispatcher.instance, b.selection.lifetime,
                                 device, reading, 100)
        reader = b.make_observation_reader(
            lambda timeout: (calls.append(("keyboard", timeout)),
                             evidence(b.selection.keyboard_device, Reading.ON))[1],
            lambda timeout: (calls.append(("touchpad", timeout)),
                             evidence(b.selection.touchpad_device, Reading.OFF))[1],
            conflict_devices=(b.selection.keyboard_device,),
            read_conflicts=lambda timeout: (
                calls.append(("conflicts", timeout)),
                ConflictEvidence(b.dispatcher.instance, b.selection.lifetime,
                                 (b.selection.keyboard_device,), 0, 100),
            )[1],
        )
        self.assertEqual(calls, [])
        self.assertEqual(reader(timeout=0.25),
                         SourceReadings(Reading.ON, Reading.OFF, 100, conflicting_keys_down=0))
        self.assertEqual(calls, [("keyboard", 0.25), ("touchpad", 0.25), ("conflicts", 0.25)])

    def test_identity_loss_permanently_retires_selected_observation_lifetime(self):
        b, _, _, _, _, producer = self.bound()
        def lost(timeout):
            raise IdentityLossError("keyboard replacement")
        reader = b.make_observation_reader(
            lost,
            lambda timeout: SourceEvidence(
                b.dispatcher.instance, b.selection.lifetime, b.selection.touchpad_device,
                Reading.ON, 100),
            conflict_devices=(b.selection.keyboard_device,),
            read_conflicts=lambda timeout: ConflictEvidence(
                b.dispatcher.instance, b.selection.lifetime,
                (b.selection.keyboard_device,), 0, 100),
        )
        sample = reader(timeout=0.25)
        self.assertIs(sample.system_numlock, Reading.ERROR)
        self.assertTrue(b._producer_closing.is_set())
        self.assertFalse(b.start_observations())
        self.assertIs(producer.run_once(), TickResult.CLOSED)

    def test_policy_mode_request_stays_refused_until_whole_source_ready(self):
        b, ns, ui, bus, settings, producer = self.bound()
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.wait_command(b)
        self.assertIs(b.dispatcher.query().state, State.DISABLED)
        self.assertFalse(ui.batches or bus.events or settings)
        # Completion retires source evidence even for a refused request.
        self.assertIsNone(b.observe().system_numlock)
        self.assertFalse(b.observe().ownership_ready)
        self.assertFalse(b.observe().mode3_profile_ready)
        self.assertFalse(ns["numlock"])

    def test_sources_expire_without_falling_back_to_legacy_boolean(self):
        b, ns, _, _, _, producer = self.bound(sys_numlock_enables_numpad=False)
        self.assertIsNone(b.observe().system_numlock)
        self.assertTrue(ns["_controlled_system_numlock"])
        producer.run_once()
        self.assertIs(b.observe().system_numlock, True)
        self.clock[0] = 103
        self.assertIsNone(b.observe().system_numlock)
        self.sample = SourceReadings(Reading.ERROR, Reading.UNKNOWN, 103)
        producer.run_once()
        self.assertIsNone(b.observe().system_numlock)

    def test_no_idle_from_saved_activity_or_polling(self):
        b, ns, _, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        ns["last_event_time"] = 0
        producer.run_once()
        self.clock[0] = 200
        self.sample = replace(self.sample, captured_at=200)
        producer.run_once()
        self.assertFalse(bus.events)
        self.assertFalse(ns["is_idled"])
        self.assertIsNone(b._last_activity_at)

    def test_idle_after_actual_activity_commits_only_once_and_wakes_on_input(self):
        b, ns, _, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        self.activity(b)
        self.clock[0] = 102
        self.sample = replace(self.sample, captured_at=102)
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertTrue(ns["is_idled"])
        writes = tuple(bus.values)
        self.assertEqual(len(writes), 1)
        producer.run_once()
        self.assertEqual(tuple(bus.values), writes)
        self.assertEqual(b._last_activity_at, 100)
        ns["cancel_idle_numpad"]()
        self.assertFalse(ns["is_idled"])

    def test_inactivity_disable_wins_and_does_not_fall_back_to_idle(self):
        b, ns, _, bus, settings, producer = self.bound(enabled=True, idle_enabled=True,
            idle_time=1, disable_due_inactivity_time=1)
        self.activity(b)
        self.clock[0] = 102
        self.sample = replace(self.sample, captured_at=102)
        producer.run_once()
        self.wait_command(b)
        self.assertFalse(bus.events or settings)
        self.assertFalse(ns["is_idled"])
        self.assertIs(b.dispatcher.query().state, State.ENABLED)

    def test_same_timestamp_activity_during_read_discards_old_idle(self):
        b, ns, _, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        self.activity(b)
        self.clock[0] = 102
        self.sample = replace(self.sample, captured_at=102)
        self.read_action = lambda: (self.activity(b), self.sample)[1]
        producer.run_once()
        self.assertFalse(ns["is_idled"] or bus.events)
        self.assertEqual(b._last_activity_at, 102)

    def test_syn_during_reader_invalidates_even_with_identical_scalar_state(self):
        b, ns, _, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        self.activity(b)
        self.clock[0] = 102
        self.sample = replace(self.sample, captured_at=102)
        def read():
            with b.event(fixtures.event(0, 0, 0)):
                pass
            return self.sample
        self.read_action = read
        producer.run_once()
        self.assertFalse(ns["is_idled"] or bus.events)
        self.assertEqual(b._last_activity_at, 100)

    def test_config_reload_during_reader_cannot_act_against_new_revision(self):
        b, _, ui, bus, settings, producer = self.bound()
        def reload():
            b.apply_configuration(DriverConfiguration(), expected_revision=1)
            b.resynchronize((-1, -1), current_slot=0)
            return self.sample
        self.read_action = reload
        producer.run_once()
        self.assertEqual(b.configuration_revision, 2)
        self.assertIsNone(b.observe().system_numlock)
        self.assertFalse(b.dispatcher.query().busy or ui.batches or bus.events or settings)

    def test_busy_dirty_contacts_owned_keys_and_conflicts_discard_idle(self):
        for condition in ("contact", "dirty", "lost", "owned", "conflict", "unknown_conflict"):
            with self.subTest(condition=condition):
                b, ns, _ui, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
                self.activity(b)
                self.clock[0] = 102
                self.sample = replace(self.sample, captured_at=102)
                if condition == "contact":
                    b.resynchronize((9, -1), current_slot=0)
                elif condition == "dirty":
                    with b.event(fixtures.event(3, 53, 50)):
                        pass
                elif condition == "lost":
                    b.contacts.invalidate()
                elif condition == "owned":
                    ns["abs_mt_slot_numpad_key"][0] = b._codes[79]
                    ns["pressed_numpad_key"]()
                elif condition == "conflict":
                    ns["_controlled_conflicting_keys_down"] = 1
                else:
                    ns["_controlled_conflicting_keys_down"] = None
                before = tuple(bus.events)
                producer.run_once()
                self.assertFalse(ns["is_idled"])
                self.assertEqual(tuple(bus.events), before)

    def test_old_activity_observation_is_single_use_even_after_aba(self):
        b, _, _, bus, _, _producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        self.activity(b)
        self.clock[0] = 102
        owner = b._observation_owner
        assert owner is not None
        context = owner.capture()
        observation = replace(context.seed, sequence=1,
            system_numlock=Reading.ON, touchpad_enabled=Reading.ON)
        self.activity(b)
        self.assertIs(owner.consume(observation, context.policy, 102).action, Action.NONE)
        # Returning scalar fields to the old values must not revive a consumed tick.
        b._last_activity_at = observation.last_activity_at
        b._runtime_revision = observation.runtime_revision
        self.assertIs(owner.consume(observation, context.policy, 102).action, Action.NONE)
        self.assertFalse(bus.events)

    def test_mode_reservation_revalidates_activity_config_and_clock(self):
        for change in ("activity", "config", "expiry", "close"):
            with self.subTest(change=change):
                b, _, _, bus, settings, producer = self.bound()
                submit = b.dispatcher._submit_checked
                def delayed(*args, change=change, b=b, submit=submit, **kwargs):
                    if change == "activity":
                        self.activity(b)
                    elif change == "config":
                        b.apply_configuration(DriverConfiguration(), expected_revision=1)
                        b.resynchronize((-1, -1), current_slot=0)
                    elif change == "expiry":
                        self.clock[0] = 103
                    else:
                        b.close(0)
                    return submit(*args, **kwargs)
                with mock.patch.object(b.dispatcher, "_submit_checked", side_effect=delayed):
                    self.assertIs(producer.run_once(), TickResult.CONSUMED)
                self.assertFalse(b.dispatcher.query().busy or bus.events or settings)

    def test_lock_contention_discards_tick_without_waiting_or_reading(self):
        b, _, _, _, _, producer = self.bound()
        entered, release = Event(), Event()
        def hold():
            with b._lock:
                entered.set()
                release.wait(2)
        thread = Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertIs(producer.run_once(), TickResult.FAILED)
            self.assertFalse(self.reads)
        finally:
            release.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_close_during_read_returns_pending_and_drops_late_knowledge(self):
        b, _, _, bus, settings, producer = self.bound()
        entered, release = Event(), Event()
        def read():
            entered.set()
            release.wait(2)
            return self.sample
        self.read_action = read
        results = []
        thread = Thread(target=lambda: results.append(producer.run_once()))
        thread.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(b.close(0))
            release.set()
            thread.join(2)
            self.assertEqual(results, [TickResult.CLOSED])
            self.assertTrue(b.close(1))
            self.assertIsNone(b.observe().system_numlock)
            self.assertFalse(bus.events or settings)
        finally:
            release.set()
            thread.join(2)

    def test_failed_idle_keeps_acknowledged_awake_and_faults_without_retry(self):
        b, ns, _, bus, _, producer = self.bound(enabled=True, idle_enabled=True, idle_time=1)
        self.activity(b)
        self.clock[0] = 102
        self.sample = replace(self.sample, captured_at=102)
        with mock.patch.dict(ns, _send_transport=mock.Mock(side_effect=OSError("write failed"))):
            self.assertIs(producer.run_once(), TickResult.FAILED)
        self.assertFalse(ns["is_idled"])
        self.assertTrue(b._faulted)
        self.assertIs(producer.run_once(), TickResult.FAILED)
        self.assertEqual(producer.metrics.consume_errors, 1)
        self.assertFalse(bus.events)


if __name__ == "__main__":
    unittest.main()
