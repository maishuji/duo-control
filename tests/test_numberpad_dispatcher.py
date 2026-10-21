"""Bounded runtime tests: supplied controllers and memory-only backends."""

import gc
import time
import unittest
import uuid
import weakref
from threading import Barrier, Event, Thread
from typing import Any, cast
from unittest import mock

from test_numberpad_controller import FakeBackend

from integrations.numberpad import dispatcher as runtime
from integrations.numberpad.controller import (
    Controller,
    Outcome,
    Result,
    Snapshot,
    State,
    TappingPolicy,
)


class DeviceOnlyBackend:
    def __init__(self):
        self.calls = []
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.failure: BaseException | None = None

    def set_device_enabled(self, enabled):
        self.entered.set()
        if not self.release.wait(5):
            raise TimeoutError("test failed to release fake device")
        self.calls.append(enabled)
        if self.failure is not None:
            raise self.failure


class Completion:
    def __init__(self):
        self.results = []
        self.done = Event()

    def __call__(self, result):
        self.results.append(result)
        self.done.set()

    def result(self):
        if not self.done.wait(2):
            raise AssertionError("request callback never arrived")
        if len(self.results) != 1:
            raise AssertionError("request callback was not exactly once")
        return self.results[0]


class DispatcherTests(unittest.TestCase):
    def make(self, *, state=State.DISABLED, backend=None, generation=0,
             controller_type=Controller):
        backend = backend if backend is not None else DeviceOnlyBackend()
        controller = controller_type(backend, state, tapping_policy=TappingPolicy.PRESERVE)
        # Boundary setup only; never mutate a controller after runtime ownership.
        controller._snapshot = Snapshot(state, False, generation, None)
        dispatcher = runtime.Dispatcher(controller)

        def cleanup():
            if isinstance(backend, DeviceOnlyBackend):
                backend.release.set()
            self.assertTrue(dispatcher.close(3), "owned worker leaked")

        self.addCleanup(cleanup)
        return dispatcher, backend, controller

    def idle(self, dispatcher):
        deadline = time.monotonic() + 2
        while dispatcher.query().busy and time.monotonic() < deadline:
            time.sleep(0.001)
        self.assertFalse(dispatcher.query().busy, "reservation stranded")

    def submit(self, dispatcher, enabled, *, instance=None, generation=None):
        completion = Completion()
        returned = dispatcher.submit(
            enabled, dispatcher.instance if instance is None else instance,
            dispatcher.query().generation if generation is None else generation,
            completion,
        )
        result = completion.result()
        if returned is not None:
            self.assertIs(returned, result)
        return result

    def test_desired_state_completion_and_noop_have_exactly_one_result(self):
        dispatcher, backend, controller = self.make()
        self.assertEqual(uuid.UUID(hex=dispatcher.instance).version, 4)
        self.assertEqual(dispatcher.query(), controller.snapshot())
        self.assertEqual(backend.calls, [])
        for enabled, state, generation in ((True, State.ENABLED, 2), (False, State.DISABLED, 4)):
            result = self.submit(dispatcher, enabled)
            self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
            self.assertEqual(result.snapshot, Snapshot(state, False, generation, None))
            self.idle(dispatcher)
            before = dispatcher.query()
            noop = self.submit(dispatcher, enabled)
            self.assertIs(noop.outcome, Outcome.UNCHANGED)
            self.assertEqual(noop.snapshot, before)
        self.assertEqual(backend.calls, [True, False])

    def test_worker_reservation_is_visible_before_controller_admission(self):
        entering, admit = Event(), Event()

        class DelayedController(Controller):
            def set_enabled(self, enabled, expected_generation):
                entering.set()
                if not admit.wait(3):
                    raise AssertionError("test failed to unblock worker admission")
                return super().set_enabled(enabled, expected_generation)

        dispatcher, backend, controller = self.make(controller_type=DelayedController)
        self.addCleanup(admit.set)
        completion = Completion()
        self.assertIsNone(dispatcher.submit(True, dispatcher.instance, 0, completion))
        self.assertTrue(entering.wait(1))
        self.assertEqual(controller.snapshot(), Snapshot(State.DISABLED, False, 0, None))
        self.assertEqual(dispatcher.query(), Snapshot(State.DISABLED, True, 1, None))
        busy = self.submit(dispatcher, False)
        self.assertIs(busy.outcome, Outcome.BUSY)
        self.assertTrue(busy.snapshot.busy)
        self.assertEqual(backend.calls, [])
        self.assertFalse(dispatcher.close(0.01))
        self.assertFalse(completion.done.is_set())
        admit.set()
        self.assertIs(completion.result().outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(dispatcher.close(2))
        self.idle(dispatcher)
        self.assertEqual(dispatcher.query().generation, 2)

    def test_stalled_io_never_blocks_queries_or_reopens_after_client_timeout(self):
        dispatcher, backend, _ = self.make()
        backend.release.clear()
        completion = Completion()
        dispatcher.submit(True, dispatcher.instance, 0, completion)
        self.assertTrue(backend.entered.wait(1))
        self.assertFalse(completion.done.wait(0.01))  # Client stops waiting, not cancellation.
        for _ in range(100):
            current = dispatcher.query()
            self.assertEqual(current, Snapshot(State.DISABLED, True, 1, None))
            busy = self.submit(dispatcher, False)
            self.assertIs(busy.outcome, Outcome.BUSY)
        self.assertEqual(backend.calls, [])
        backend.release.set()
        self.assertIs(completion.result().outcome, Outcome.APPLIED_UNVERIFIED)
        self.idle(dispatcher)
        self.assertEqual(backend.calls, [True])
        self.assertEqual(len(completion.results), 1)

    def test_replacement_rejects_old_instance_even_at_generation_zero(self):
        old, _, _ = self.make()
        self.assertTrue(old.close(1))
        new, backend, _ = self.make()
        self.assertNotEqual(old.instance, new.instance)
        result = self.submit(new, True, instance=old.instance, generation=0)
        self.assertIs(result.outcome, Outcome.CONFLICT)
        self.assertEqual(new.query().generation, 0)
        self.assertEqual(backend.calls, [])
        with self.assertRaises(AttributeError):
            setattr(new, "instance", old.instance)  # noqa: B010 - intentional read-only property probe

    def test_stale_wrong_instance_and_invalid_arguments_do_no_io(self):
        dispatcher, backend, _ = self.make()
        malformed_submit = cast(Any, dispatcher.submit)
        for instance, generation, outcome in (
            (dispatcher.instance, 1, Outcome.CONFLICT),
            ("wrong", 0, Outcome.CONFLICT),
            (dispatcher.instance, -1, Outcome.REFUSED),
            (dispatcher.instance, runtime.MAX_GENERATION + 1, Outcome.REFUSED),
            (dispatcher.instance, True, Outcome.REFUSED),
            (dispatcher.instance, 0.0, Outcome.REFUSED),
            (dispatcher.instance, "0", Outcome.REFUSED),
            (None, 0, Outcome.REFUSED),
        ):
            completion = Completion()
            result = malformed_submit(True, instance, generation, completion)
            self.assertIs(completion.result(), result)
            self.assertIs(result.outcome, outcome)
        for enabled in (0, 1, None, "true"):
            result = self.submit(dispatcher, enabled)
            self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertEqual(backend.calls, [])
        self.assertEqual(dispatcher.query().generation, 0)
        with self.assertRaises(TypeError):
            malformed_submit(True, dispatcher.instance, 0, None)
        self.assertEqual(backend.calls, [])

    def test_unknown_refused_without_admission(self):
        dispatcher, backend, _ = self.make(state=State.UNKNOWN)
        for enabled in (True, False):
            result = self.submit(dispatcher, enabled)
            self.assertIs(result.outcome, Outcome.REFUSED)
            self.assertEqual(result.snapshot, dispatcher.query())
        self.assertEqual(backend.calls, [])
        self.assertEqual(dispatcher.query().generation, 0)

    def test_all_controller_outcomes_are_delivered(self):
        backend = FakeBackend()
        controller = Controller(backend, State.DISABLED)
        dispatcher = runtime.Dispatcher(controller)
        self.addCleanup(lambda: self.assertTrue(dispatcher.close(2)))
        with mock.patch.object(backend, "before_write", lambda *_: setattr(backend, "tapping", True)):
            refused = self.submit(dispatcher, True)
        self.assertIs(refused.outcome, Outcome.REFUSED)
        self.idle(dispatcher)
        self.assertEqual(dispatcher.query().generation, 2)
        self.assertEqual(backend.calls, [("capture",), ("write", False)])

    def test_failure_after_mutation_is_uncertain_and_never_retried(self):
        dispatcher, backend, _ = self.make()
        backend.failure = OSError("fake device may have applied")
        result = self.submit(dispatcher, True)
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertIs(result.snapshot.state, State.UNKNOWN)
        self.assertIn("OSError", result.snapshot.error)
        self.idle(dispatcher)
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.REFUSED)
        self.assertEqual(backend.calls, [True])

    def test_backend_interrupts_complete_once_and_do_not_kill_worker(self):
        class BrokenMessage(KeyboardInterrupt):
            def __str__(self):
                raise SystemExit("unprintable interrupt")

        for error in (KeyboardInterrupt(), SystemExit(), BrokenMessage()):
            with self.subTest(error=type(error).__name__):
                dispatcher, backend, _ = self.make()
                backend.failure = error
                result = self.submit(dispatcher, True)
                self.assertIs(result.outcome, Outcome.UNCERTAIN)
                self.assertIs(result.snapshot.state, State.UNKNOWN)
                self.assertIsNotNone(result.snapshot.error)
                self.idle(dispatcher)
                self.assertEqual(result.snapshot.generation, 2)
                backend.failure = None
                reconciled = dispatcher.reconcile_from_trusted_driver(State.DISABLED, 2)
                self.assertIs(reconciled.outcome, Outcome.APPLIED_UNVERIFIED)
                self.assertIs(self.submit(dispatcher, True).outcome, Outcome.APPLIED_UNVERIFIED)
                self.assertEqual(backend.calls, [True, True])

    def test_callback_failures_are_contained_for_inline_and_worker_results(self):
        dispatcher, backend, _ = self.make()
        calls = []

        def broken(result):
            calls.append(result)
            errors = (ConnectionError, RuntimeError, KeyboardInterrupt, SystemExit)
            raise errors[len(calls) % len(errors)]("disconnected recipient")

        for index in range(30):
            dispatcher.submit(bool(index % 2), dispatcher.instance,
                              dispatcher.query().generation, broken)
            self.idle(dispatcher)
        self.assertEqual(len(calls), 30)
        self.assertEqual(dispatcher.callback_failures, 30)
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(backend.calls)

    def test_callback_delivery_keeps_one_slot_without_holding_query_lock(self):
        dispatcher, backend, _ = self.make()
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        results = []

        def held_callback(result):
            results.append(result)
            entered.set()
            if not release.wait(3):
                raise AssertionError("test did not release callback")

        dispatcher.submit(True, dispatcher.instance, 0, held_callback)
        self.assertTrue(entered.wait(1))
        self.assertTrue(dispatcher.query().busy)
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.BUSY)
        self.assertFalse(dispatcher.close(0.01))
        release.set()
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(len(results), 1)
        self.assertFalse(dispatcher.query().busy)
        self.assertEqual(backend.calls, [True])

    def test_close_times_out_without_cancelling_accepted_request(self):
        dispatcher, backend, _ = self.make()
        backend.release.clear()
        completion = Completion()
        dispatcher.submit(True, dispatcher.instance, 0, completion)
        self.assertTrue(backend.entered.wait(1))
        started = time.monotonic()
        self.assertFalse(dispatcher.close(0.01))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(dispatcher.query().busy)
        self.assertFalse(completion.done.is_set())
        rejected = self.submit(dispatcher, False)
        self.assertIs(rejected.outcome, Outcome.REFUSED)
        self.assertIn("clos", rejected.reason.lower())
        backend.release.set()
        self.assertIs(completion.result().outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(backend.calls, [True])
        self.assertEqual(len(completion.results), 1)
        self.assertEqual(dispatcher.query(), Snapshot(State.ENABLED, False, 2, None))
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.REFUSED)

    def test_interrupted_close_wait_leaves_admission_closed_and_io_running(self):
        dispatcher, backend, _ = self.make()
        backend.release.clear()
        completion = Completion()
        dispatcher.submit(True, dispatcher.instance, 0, completion)
        self.assertTrue(backend.entered.wait(1))
        with (
            mock.patch.object(dispatcher._condition, "wait_for", side_effect=KeyboardInterrupt()),
            self.assertRaises(KeyboardInterrupt),
        ):
            dispatcher.close(0.01)
        self.assertTrue(dispatcher.query().busy)
        self.assertFalse(completion.done.is_set())
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.REFUSED)
        # Never join a worker that is still in device I/O: an interrupted join
        # can mark an executing thread stopped on affected Python versions.
        with mock.patch.object(dispatcher._worker, "join") as join:
            self.assertFalse(dispatcher.close(0.01))
            join.assert_not_called()
        backend.release.set()
        self.assertIs(completion.result().outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(backend.calls, [True])

    def test_close_from_callback_does_not_join_itself(self):
        dispatcher, _, _ = self.make()
        done = Event()
        closed = []

        def callback(result):
            closed.append(dispatcher.close(1))
            done.set()

        dispatcher.submit(True, dispatcher.instance, 0, callback)
        self.assertTrue(done.wait(1))
        self.assertEqual(closed, [False])
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(dispatcher.callback_failures, 0)

    def test_close_timeout_validation_is_bounded_and_does_not_close_admission(self):
        dispatcher, _, _ = self.make()
        malformed_close = cast(Any, dispatcher.close)
        for timeout in (None, -1, float("inf"), float("nan"), True, "1", 10 ** 100):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                malformed_close(timeout)
        self.assertIs(self.submit(dispatcher, True).outcome, Outcome.APPLIED_UNVERIFIED)

    def test_one_lifetime_worker_and_no_backlog_under_repeated_submits(self):
        with mock.patch.object(runtime, "Thread", wraps=Thread) as threads:
            dispatcher, backend, _ = self.make()
            backend.release.clear()
            first = Completion()
            dispatcher.submit(True, dispatcher.instance, 0, first)
            self.assertTrue(backend.entered.wait(1))
            for _ in range(500):
                self.assertIs(self.submit(dispatcher, True).outcome, Outcome.BUSY)
            self.assertEqual(threads.call_count, 1)
            backend.release.set()
            first.result()
            self.idle(dispatcher)
            self.assertEqual(backend.calls, [True])
            for index in range(50):
                self.submit(dispatcher, bool(index % 2))
                self.idle(dispatcher)
            self.assertEqual(threads.call_count, 1)
            self.assertTrue(dispatcher.close(2))

    def test_two_generations_reserved_fail_closed_at_uint64_boundary(self):
        maximum = runtime.MAX_GENERATION
        dispatcher, backend, _ = self.make(generation=maximum - 2)
        result = self.submit(dispatcher, True)
        self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertEqual(result.snapshot.generation, maximum)
        self.idle(dispatcher)
        self.assertIs(self.submit(dispatcher, True).outcome, Outcome.UNCHANGED)
        self.assertIs(self.submit(dispatcher, False).outcome, Outcome.REFUSED)
        self.assertEqual(dispatcher.query().generation, maximum)
        self.assertEqual(backend.calls, [True])
        for generation in (maximum - 1, maximum):
            dispatcher, backend, _ = self.make(generation=generation)
            result = self.submit(dispatcher, True)
            self.assertIs(result.outcome, Outcome.REFUSED)
            self.assertEqual(result.snapshot.generation, generation)
            self.assertFalse(result.snapshot.busy)
            self.assertEqual(backend.calls, [])

    def test_invalid_initial_generation_and_busy_controller_rejected_before_worker(self):
        with mock.patch.object(runtime, "Thread", wraps=Thread) as threads:
            for generation, busy in ((-1, False), (runtime.MAX_GENERATION + 1, False),
                                     (True, False), (0, True)):
                controller = Controller(DeviceOnlyBackend(), State.DISABLED,
                                        tapping_policy=TappingPolicy.PRESERVE)
                controller._snapshot = Snapshot(State.DISABLED, busy, generation, None)
                with self.assertRaises(ValueError):
                    runtime.Dispatcher(controller)
            threads.assert_not_called()

    def test_trusted_reconcile_is_guarded_and_checks_single_generation_capacity(self):
        dispatcher, backend, _ = self.make(state=State.UNKNOWN,
                                           generation=runtime.MAX_GENERATION - 1)
        result = dispatcher.reconcile_from_trusted_driver(State.DISABLED, runtime.MAX_GENERATION - 1)
        self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertEqual(result.snapshot.generation, runtime.MAX_GENERATION)
        result = dispatcher.reconcile_from_trusted_driver(State.ENABLED, runtime.MAX_GENERATION)
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertEqual(backend.calls, [])
        self.assertFalse(hasattr(dispatcher, "tapping_policy"))

    def test_trusted_reconcile_refuses_busy_stale_unknown_invalid_and_closing(self):
        dispatcher, backend, _ = self.make()
        malformed_reconcile = cast(Any, dispatcher.reconcile_from_trusted_driver)
        for state, generation, outcome in (
            (State.ENABLED, 1, Outcome.CONFLICT),
            (State.UNKNOWN, 0, Outcome.REFUSED),
            ("Enabled", 0, Outcome.REFUSED),
            (State.DISABLED, -1, Outcome.REFUSED),
            (State.DISABLED, runtime.MAX_GENERATION + 1, Outcome.REFUSED),
        ):
            self.assertIs(malformed_reconcile(state, generation).outcome, outcome)
        backend.release.clear()
        completion = Completion()
        dispatcher.submit(True, dispatcher.instance, 0, completion)
        self.assertTrue(backend.entered.wait(1))
        busy = dispatcher.reconcile_from_trusted_driver(State.DISABLED, 1)
        self.assertIs(busy.outcome, Outcome.BUSY)
        self.assertFalse(dispatcher.close(0))
        closed = dispatcher.reconcile_from_trusted_driver(State.DISABLED, 1)
        self.assertIs(closed.outcome, Outcome.REFUSED)
        backend.release.set()
        completion.result()
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(backend.calls, [True])

    def test_simultaneous_submits_admit_only_one_and_do_not_queue_losers(self):
        dispatcher, backend, _ = self.make()
        backend.release.clear()
        barrier = Barrier(17)
        completions = [Completion() for _ in range(16)]
        returns: list[Result | None] = [None] * 16

        def compete(index):
            barrier.wait(2)
            returns[index] = dispatcher.submit(True, dispatcher.instance, 0, completions[index])

        clients = [Thread(target=compete, args=(index,), daemon=True) for index in range(16)]
        for client in clients:
            client.start()
        barrier.wait(2)
        for client in clients:
            client.join(2)
            self.assertFalse(client.is_alive(), "submission waited for device I/O")
        self.assertTrue(backend.entered.wait(1))
        self.assertEqual(sum(value is None for value in returns), 1)
        self.assertEqual(sum(item.done.is_set() for item in completions), 15)
        self.assertTrue(all(value.outcome is Outcome.BUSY for value in returns if value is not None))
        backend.release.set()
        outcomes = [completion.result().outcome for completion in completions]
        self.assertEqual(outcomes.count(Outcome.APPLIED_UNVERIFIED), 1)
        self.assertEqual(outcomes.count(Outcome.BUSY), 15)
        self.idle(dispatcher)
        self.assertEqual(backend.calls, [True])
        self.assertTrue(all(len(item.results) == 1 for item in completions))

    def test_callback_can_reenter_query_submit_reconcile_and_close(self):
        dispatcher, _, _ = self.make()
        observations = []
        done = Event()

        def callback(result):
            observations.append(dispatcher.query().busy)
            observations.append(self.submit(dispatcher, False).outcome)
            observations.append(dispatcher.reconcile_from_trusted_driver(
                State.DISABLED, result.snapshot.generation).outcome)
            observations.append(dispatcher.close(0))
            done.set()

        dispatcher.submit(True, dispatcher.instance, 0, callback)
        self.assertTrue(done.wait(1), "callback deadlocked while reentering runtime")
        self.assertEqual(observations, [True, Outcome.BUSY, Outcome.BUSY, False])
        self.assertTrue(dispatcher.close(2))
        self.assertEqual(dispatcher.callback_failures, 0)

    def test_failed_callbacks_are_released_and_error_count_saturates(self):
        dispatcher, _, _ = self.make()
        dispatcher._callback_failures = runtime.MAX_GENERATION - 1

        class Disconnected:
            def __call__(self, result):
                raise ConnectionError("fake client disappeared")

        for _ in range(100):
            recipient = Disconnected()
            reference = weakref.ref(recipient)
            result = dispatcher.submit(False, dispatcher.instance, 0, recipient)
            assert result is not None
            self.assertIs(result.outcome, Outcome.UNCHANGED)
            del recipient
            self.assertIsNone(reference())
        self.assertEqual(dispatcher.callback_failures, runtime.MAX_GENERATION)
        recipient = Disconnected()
        reference = weakref.ref(recipient)
        dispatcher.submit(True, dispatcher.instance, 0, recipient)
        del recipient
        self.idle(dispatcher)
        # The worker can still be returning from its final bookkeeping when idle
        # is first observed, but it must not retain the last callback while idle.
        deadline = time.monotonic() + 1
        while reference() is not None and time.monotonic() < deadline:
            gc.collect()
            time.sleep(0.001)
        self.assertIsNone(reference())
        self.assertEqual(dispatcher.callback_failures, runtime.MAX_GENERATION)

    def test_managed_preflight_interrupt_is_refused_and_worker_survives(self):
        backend = FakeBackend()
        backend.before_failures[("capture", 1)] = KeyboardInterrupt()
        dispatcher = runtime.Dispatcher(Controller(backend, State.DISABLED))
        self.addCleanup(lambda: self.assertTrue(dispatcher.close(2)))
        result = self.submit(dispatcher, True)
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertIs(result.snapshot.state, State.DISABLED)
        self.assertIn("KeyboardInterrupt", result.snapshot.error)
        self.assertEqual(result.snapshot.generation, 2)
        self.idle(dispatcher)
        self.assertIs(self.submit(dispatcher, True).outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertEqual(backend.counts["device"], 1)


if __name__ == "__main__":
    unittest.main()
