"""Fake-only producer lifetimes; no devices, services or real reader processes."""

import math
import unittest
from dataclasses import FrozenInstanceError, replace
from threading import Event, Thread, current_thread
from unittest import mock

from integrations.numberpad.controller import State
from integrations.numberpad.observation_policy import Action, Epoch, Evaluator, Observation, Policy, Reading
from integrations.numberpad.observation_producer import (
    MAX_SEQUENCE,
    Metrics,
    ObservationProducer,
    OwnerContext,
    SourceReadings,
    TickResult,
)


class FakeOwner:
    def __init__(self):
        self.seed = Observation(
            Epoch("instance", "lifetime", 0, 0), sequence=99, captured_at=100,
            mode=State.ENABLED, busy=False, awake=True, active_contacts=0,
            owned_keys_down=0, conflicting_keys_down=0, last_activity_at=50,
        )
        self.policy = Policy(revision=0)
        self.calls = []
        self.consume_action = None
        self.capture_action = None

    def capture(self):
        self.calls.append("capture")
        if self.capture_action:
            self.capture_action()
        return OwnerContext(self.seed, self.policy)

    def consume(self, observation, policy, now):
        self.calls.append((observation, policy, now))
        if self.consume_action:
            self.consume_action(observation, policy, now)

    @property
    def consumed(self):
        return [call for call in self.calls if isinstance(call, tuple)]


class ObservationProducerTests(unittest.TestCase):
    def setUp(self):
        self.owner = FakeOwner()
        self.read_calls = []
        self.read_action = None
        self.sample = SourceReadings(Reading.ON, Reading.OFF, captured_at=99,
                                     conflicting_keys_down=0)
        self.producers = []
        self.releases = []
        self.threads = []
        self.addCleanup(self.cleanup_workers)

    def cleanup_workers(self):
        for release in self.releases:
            release.set()
        for producer in self.producers:
            self.assertTrue(producer.stop(timeout=2))
        for thread in self.threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def reader(self, epoch, *, timeout):
        self.read_calls.append((epoch, timeout))
        self.owner.calls.append("read")
        if self.read_action:
            return self.read_action()
        return self.sample

    def make(self, **kwargs):
        parameters = dict(instance="instance", lifetime="lifetime", interval=60,
                          read_timeout=2, clock=lambda: 100)
        parameters.update(kwargs)
        producer = ObservationProducer(self.owner, self.reader, **parameters)
        self.producers.append(producer)
        return producer

    def launch_tick(self, producer):
        results = []
        thread = Thread(target=lambda: results.append(producer.run_once()))
        self.threads.append(thread)
        thread.start()
        return thread, results

    def block_reader(self):
        entered, release = Event(), Event()
        self.releases.append(release)

        def read():
            entered.set()
            if not release.wait(2):
                raise AssertionError("test reader not released")
            return self.sample

        self.read_action = read
        return entered, release

    def test_construction_does_not_read_capture_or_spawn(self):
        with mock.patch("integrations.numberpad.observation_producer.Thread") as thread:
            producer = self.make()
        thread.assert_not_called()
        self.assertEqual(self.owner.calls, [])
        self.assertEqual(self.read_calls, [])
        self.assertEqual(producer.metrics, Metrics())

    def test_one_tick_captures_before_reads_and_preserves_oldest_evidence(self):
        producer = self.make()
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(self.owner.calls[:2], ["capture", "read"])
        observation, policy, now = self.owner.consumed[0]
        self.assertEqual(self.read_calls, [(self.owner.seed.epoch, 2)])
        self.assertEqual(observation.epoch, self.owner.seed.epoch)
        self.assertEqual(observation.sequence, 0)  # Not the seed's 99.
        self.assertEqual(observation.captured_at, 99)  # Not fresh now=100.
        self.assertEqual(observation.last_activity_at, 50)
        self.assertIs(observation.mode, State.ENABLED)
        self.assertIs(observation.system_numlock, Reading.ON)
        self.assertIs(observation.touchpad_enabled, Reading.OFF)
        self.assertEqual(observation.conflicting_keys_down, 0)
        self.assertIs(policy, self.owner.policy)
        self.assertEqual(now, 100)
        self.assertEqual(producer.metrics.ticks_started, 1)
        self.assertEqual(producer.metrics.ticks_consumed, 1)

    def test_older_runtime_capture_is_not_replaced_by_newer_source_timestamp(self):
        self.sample = replace(self.sample, captured_at=100)
        self.owner.seed = replace(self.owner.seed, captured_at=98)
        self.assertIs(self.make().run_once(), TickResult.CONSUMED)
        self.assertEqual(self.owner.consumed[0][0].captured_at, 98)

    def test_epoch_policy_runtime_and_activity_are_detached_before_read(self):
        old_seed, old_policy = self.owner.seed, self.owner.policy

        def change_owner():
            self.owner.seed = replace(old_seed, epoch=replace(old_seed.epoch, generation=2,
                                                             config_revision=1),
                                      mode=State.DISABLED, last_activity_at=100)
            self.owner.policy = replace(old_policy, revision=1)
            return self.sample

        self.read_action = change_owner
        self.assertIs(self.make().run_once(), TickResult.CONSUMED)
        observation, policy, _ = self.owner.consumed[0]
        self.assertEqual(observation.epoch, old_seed.epoch)
        self.assertIs(observation.mode, old_seed.mode)
        self.assertEqual(observation.last_activity_at, old_seed.last_activity_at)
        self.assertIs(policy, old_policy)

    def test_sequence_increases_through_policy_and_generation_changes(self):
        producer = self.make()
        for revision in range(3):
            self.owner.seed = replace(self.owner.seed, epoch=replace(
                self.owner.seed.epoch, generation=revision * 2, config_revision=revision))
            self.owner.policy = replace(self.owner.policy, revision=revision)
            self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual([call[0].sequence for call in self.owner.consumed], [0, 1, 2])
        self.assertTrue(all(call[0].last_activity_at == 50 for call in self.owner.consumed))

    def test_cached_source_is_not_given_fake_freshness_at_owner_evaluation(self):
        self.sample = replace(self.sample, captured_at=90)
        evaluator, decisions = Evaluator(), []
        self.owner.consume_action = lambda observation, policy, now: decisions.append(
            evaluator.evaluate(observation, policy, current=self.owner.seed.epoch, now=now))
        self.assertIs(self.make().run_once(), TickResult.CONSUMED)
        self.assertIs(decisions[0].action, Action.NONE)
        self.assertIn("expired", decisions[0].reason)
        self.assertEqual(decisions[0].captured_at, 90)

    def test_future_source_time_cannot_be_hidden_by_older_runtime_capture(self):
        self.sample = replace(self.sample, captured_at=101)
        producer = self.make()
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        observation, _, _ = self.owner.consumed[0]
        self.assertIs(observation.system_numlock, Reading.ERROR)
        self.assertIs(observation.touchpad_enabled, Reading.ERROR)
        self.assertEqual(producer.metrics.read_errors, 1)

    def test_future_runtime_time_cannot_be_hidden_by_older_source_capture(self):
        self.owner.seed = replace(self.owner.seed, captured_at=101)
        producer = self.make()
        self.assertIs(producer.run_once(), TickResult.FAILED)
        self.assertFalse(self.read_calls or self.owner.consumed)
        self.assertEqual(producer.metrics.capture_errors, 1)

    def test_read_errors_are_error_not_off_and_do_not_retain_exception_text(self):
        for failure in (OSError("secret path"), TimeoutError("secret"), KeyboardInterrupt(), SystemExit()):
            with self.subTest(failure=type(failure).__name__):
                def fail():
                    raise failure
                self.read_action = fail
                producer = self.make()
                self.assertIs(producer.run_once(), TickResult.CONSUMED)
                observation, _, _ = self.owner.consumed[-1]
                self.assertIs(observation.system_numlock, Reading.ERROR)
                self.assertIs(observation.touchpad_enabled, Reading.ERROR)
                self.assertEqual(observation.captured_at, 100)
                self.assertEqual(producer.metrics.read_errors, 1)
                self.assertNotIn("secret", repr(producer.metrics))
                self.assertNotIn("secret", repr(vars(producer)))

    def test_malformed_reader_result_becomes_error_evidence(self):
        self.read_action = lambda: (False, False, 100)
        producer = self.make()
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertIs(self.owner.consumed[0][0].system_numlock, Reading.ERROR)
        self.assertEqual(producer.metrics.read_errors, 1)

    def test_over_budget_reader_is_not_claimed_cancelled_or_successful(self):
        producer = self.make(clock=mock.Mock(side_effect=[100, 103]))
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        observation, _, now = self.owner.consumed[0]
        self.assertIs(observation.system_numlock, Reading.ERROR)
        self.assertEqual((observation.captured_at, now), (100, 103))
        self.assertEqual(producer.metrics.read_errors, 1)

    def test_no_parallel_tick_and_no_backlog_while_reader_is_delayed(self):
        entered, release = self.block_reader()
        producer = self.make()
        thread, results = self.launch_tick(producer)
        self.assertTrue(entered.wait(1))
        self.assertIs(producer.run_once(), TickResult.BUSY)
        self.assertFalse(producer.start())
        self.assertEqual(len(self.read_calls), 1)
        release.set()
        thread.join(2)
        self.assertEqual(results, [TickResult.CONSUMED])
        self.assertEqual(len(self.owner.consumed), 1)
        self.assertEqual(producer.metrics.busy_ticks, 1)

    def test_stop_during_read_is_bounded_and_discards_late_result(self):
        entered, release = self.block_reader()
        producer = self.make()
        thread, results = self.launch_tick(producer)
        self.assertTrue(entered.wait(1))
        self.assertFalse(producer.stop(timeout=0))
        self.assertIs(producer.run_once(), TickResult.CLOSED)
        self.assertFalse(producer.start())
        release.set()
        thread.join(2)
        self.assertEqual(results, [TickResult.CLOSED])
        self.assertEqual(self.owner.consumed, [])
        self.assertTrue(producer.stop(timeout=1))

    def test_stop_during_capture_prevents_reader_and_consumer(self):
        producer = self.make()
        self.owner.capture_action = lambda: self.assertFalse(producer.stop(timeout=1))
        self.assertIs(producer.run_once(), TickResult.CLOSED)
        self.assertEqual(self.read_calls, [])
        self.assertEqual(self.owner.consumed, [])

    def test_stop_from_clock_before_consume_prevents_owner_call(self):
        producer = self.make()
        calls = []

        def clock():
            calls.append(1)
            if len(calls) == 2:
                self.assertFalse(producer.stop(timeout=1))
            return 100

        producer = self.make(clock=clock)
        self.assertIs(producer.run_once(), TickResult.CLOSED)
        self.assertEqual(self.owner.consumed, [])

    def test_callbacks_execute_without_producer_mutex(self):
        producer = self.make()
        checkpoints = []

        def probe(name):
            # A separate thread must be able to take the producer mutex while
            # this callback is executing; reentrant-lock tests would miss this.
            done = Event()
            thread = Thread(target=lambda: (producer.metrics, done.set()))
            self.threads.append(thread)
            thread.start()
            self.assertTrue(done.wait(1), name)
            checkpoints.append(name)

        self.owner.capture_action = lambda: probe("capture")
        self.read_action = lambda: (probe("read"), self.sample)[1]
        self.owner.consume_action = lambda *args: probe("consume")
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(checkpoints, ["capture", "read", "consume"])

    def test_capture_and_consumer_baseexceptions_are_contained_without_retries(self):
        producer = self.make()
        for phase, counter in (("capture", "capture_errors"), ("consume", "consume_errors")):
            for failure in (RuntimeError("private"), KeyboardInterrupt(), SystemExit()):
                with self.subTest(phase=phase, failure=type(failure).__name__):
                    def fail(*args):
                        raise failure
                    self.owner.capture_action = fail if phase == "capture" else None
                    self.owner.consume_action = fail if phase == "consume" else None
                    before = getattr(producer.metrics, counter)
                    self.assertIs(producer.run_once(), TickResult.FAILED)
                    self.assertEqual(getattr(producer.metrics, counter), before + 1)
        self.assertEqual(producer.metrics.ticks_started, 6)
        self.assertEqual(len(self.read_calls), 3)
        self.assertEqual(producer.metrics.ticks_consumed, 0)

    def test_invalid_capture_shape_or_revision_fails_before_reader(self):
        producer = self.make()
        for value in (None, (self.owner.seed, self.owner.policy)):
            with mock.patch.object(self.owner, "capture", return_value=value):
                self.assertIs(producer.run_once(), TickResult.FAILED)
        self.assertEqual(self.read_calls, [])
        with self.assertRaises((ValueError, TypeError)):
            OwnerContext(self.owner.seed, replace(self.owner.policy, revision=1))

    def test_bound_instance_and_lifetime_mismatch_never_reads_or_consumes(self):
        for change in ({"instance": "other"}, {"lifetime": "other"}):
            with self.subTest(change=change):
                producer = self.make()
                self.owner.seed = replace(self.owner.seed, epoch=replace(
                    Epoch("instance", "lifetime", 0, 0), **change))
                self.assertIs(producer.run_once(), TickResult.FAILED)
                self.assertEqual(producer.metrics.lifetime_errors, 1)
        self.assertEqual(self.read_calls, [])
        self.assertEqual(self.owner.consumed, [])

    def test_sequence_exhaustion_never_wraps_and_closes_admission(self):
        producer = self.make(initial_sequence=MAX_SEQUENCE)
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(self.owner.consumed[0][0].sequence, MAX_SEQUENCE)
        self.assertIs(producer.run_once(), TickResult.EXHAUSTED)
        self.assertIs(producer.run_once(), TickResult.CLOSED)
        self.assertFalse(producer.start())
        self.assertEqual(len(self.read_calls), 1)
        self.assertEqual(producer.metrics.exhaustions, 1)

    def test_metrics_are_immutable_and_saturate(self):
        producer = self.make()
        # Set the private counter near its boundary rather than run 2**64 ticks.
        producer._counts["read_errors"] = MAX_SEQUENCE
        self.read_action = mock.Mock(side_effect=OSError("not logged"))
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(producer.metrics.read_errors, MAX_SEQUENCE)
        with self.assertRaises(FrozenInstanceError):
            producer.metrics.read_errors = 0

    def test_invalid_interval_budget_identity_and_sequence_are_rejected(self):
        for name in ("interval", "read_timeout"):
            for value in (0, -1, True, "1", math.inf, math.nan, 10 ** 1000):
                with self.subTest(name=name, value=repr(value)[:20]), self.assertRaises((TypeError, ValueError)):
                    self.make(**{name: value})
        for name in ("instance", "lifetime"):
            for value in (None, "", 1):
                with self.assertRaises((TypeError, ValueError)):
                    self.make(**{name: value})
        for value in (-1, True, 1.0, MAX_SEQUENCE + 1):
            with self.assertRaises((TypeError, ValueError)):
                self.make(initial_sequence=value)

    def test_invalid_and_raising_clocks_fail_without_consumption(self):
        for value in (True, -1, math.nan, math.inf, "100", 10 ** 1000):
            for position in (0, 1):
                with self.subTest(value=repr(value)[:20], position=position):
                    clock = mock.Mock(side_effect=[value, 100] if position == 0 else [100, value])
                    producer = self.make(clock=clock)
                    before = len(self.owner.consumed)
                    self.assertIs(producer.run_once(), TickResult.FAILED)
                    self.assertEqual(len(self.owner.consumed), before)
                    self.assertEqual(producer.metrics.clock_errors, 1)
        for failure in (RuntimeError("clock secret"), KeyboardInterrupt()):
            producer = self.make(clock=mock.Mock(side_effect=failure))
            self.assertIs(producer.run_once(), TickResult.FAILED)
            self.assertEqual(producer.metrics.clock_errors, 1)

    def test_backward_clock_cannot_consume_or_poison_next_valid_tick(self):
        producer = self.make(clock=mock.Mock(side_effect=[100, 99, 100, 100]))
        self.assertIs(producer.run_once(), TickResult.FAILED)
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(self.owner.consumed[0][0].sequence, 1)
        self.assertEqual(producer.metrics.clock_errors, 1)

    def test_worker_is_unique_and_wakes_from_wait_on_stop(self):
        consumed = Event()
        self.owner.consume_action = lambda *args: consumed.set()
        producer = self.make()
        self.assertTrue(producer.start())
        self.assertFalse(producer.start())
        self.assertTrue(consumed.wait(1))
        self.assertIs(producer.run_once(), TickResult.BUSY)
        self.assertTrue(producer.stop(timeout=1))
        self.assertEqual(len(self.owner.consumed), 1)
        self.assertTrue(producer.stop(timeout=0))
        self.assertFalse(producer.start())

    def test_worker_stop_waits_for_delayed_read_without_spawning_read_thread(self):
        entered, release = self.block_reader()
        producer = self.make()
        reader_threads = []
        original = self.read_action
        self.read_action = lambda: (reader_threads.append(current_thread()), original())[1]
        self.assertTrue(producer.start())
        self.assertTrue(entered.wait(1))
        self.assertFalse(producer.stop(timeout=0))
        self.assertEqual(reader_threads, [producer._worker])
        release.set()
        self.assertTrue(producer.stop(timeout=2))
        self.assertEqual(self.owner.consumed, [])

    def test_stop_from_admitted_consumer_never_self_waits(self):
        results = []
        producer = self.make()
        self.owner.consume_action = lambda *args: results.append(producer.stop(timeout=60))
        self.assertIs(producer.run_once(), TickResult.CONSUMED)
        self.assertEqual(results, [False])
        self.assertTrue(producer.stop(timeout=0))
        self.assertIs(producer.run_once(), TickResult.CLOSED)

    def test_interrupted_stop_wait_leaves_admission_closed(self):
        entered, release = self.block_reader()
        producer = self.make()
        thread, _ = self.launch_tick(producer)
        self.assertTrue(entered.wait(1))
        with mock.patch.object(producer._quiescent, "wait", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                producer.stop(timeout=1)
        self.assertIs(producer.run_once(), TickResult.CLOSED)
        self.assertFalse(producer.start())
        release.set()
        thread.join(2)
        self.assertEqual(self.owner.consumed, [])

    def test_invalid_stop_timeout_still_closes_admission(self):
        for value in (-1, True, math.nan, math.inf, "1", 10 ** 1000):
            producer = self.make()
            with self.assertRaises((TypeError, ValueError)):
                producer.stop(timeout=value)
            self.assertIs(producer.run_once(), TickResult.CLOSED)
            self.assertFalse(producer.start())

    def test_source_and_context_values_are_frozen_and_not_boolean_coerced(self):
        with self.assertRaises(FrozenInstanceError):
            self.sample.captured_at = 100
        context = self.owner.capture()
        with self.assertRaises(FrozenInstanceError):
            context.policy = self.owner.policy
        for value in (False, 0, None):
            with self.assertRaises((TypeError, ValueError)):
                replace(self.sample, system_numlock=value)
        for value in (True, -1, math.inf, math.nan):
            with self.assertRaises((TypeError, ValueError)):
                replace(self.sample, captured_at=value)


if __name__ == "__main__":
    unittest.main()
