"""Pure owned-input lifecycle tests: fake sinks, no driver or device I/O."""

import unittest
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from threading import Event, Lock, RLock, Thread
from typing import Any, cast

from integrations.numberpad import owned_keys as owned_keys_core
from integrations.numberpad.controller import State
from integrations.numberpad.driver_adapter import (
    DriverObservation,
    Mode3DriverAdapter,
    Mode3DriverHooks,
)
from integrations.numberpad.owned_keys import (
    KeyChange,
    KeySink,
    OwnedKeyLedger,
    OwnedKeysError,
)

A, B, CTRL, FOREIGN = 30, 48, 29, 46


class FakeSink:
    """Apply a prefix before failure, or fail before/after acknowledging a flush."""

    def __init__(self, lock):
        self.lock = lock
        self.events = []
        self.down = {FOREIGN}
        self.fail_after: int | None = None
        self.send_error: BaseException = OSError("send failed")
        self.flush_error: BaseException | None = None
        self.send_result: Any = None
        self.flush_result: Any = None
        self.on_send: Callable[[tuple[KeyChange, ...]], None] | None = None
        self.on_flush: Callable[[], None] | None = None

    def assert_shared_lock(self):
        # A separate thread cannot acquire the actual injected lock in a callback.
        acquired = []
        def probe():
            held = self.lock.acquire(blocking=False)
            acquired.append(held)
            if held:
                self.lock.release()
        thread = Thread(target=probe)
        thread.start()
        thread.join(2)
        if thread.is_alive() or acquired != [False]:
            raise AssertionError("sink not running under the injected driver lock")
        with self.lock:
            pass  # Hooks may reacquire that same RLock.

    def send(self, changes):
        self.assert_shared_lock()
        self.events.append(("send", changes))
        if self.on_send is not None:
            self.on_send(changes)
        for index, change in enumerate(changes):
            if self.fail_after == index:
                raise self.send_error
            if change.value == 1:
                self.down.add(change.code)
            elif change.value == 0:
                self.down.discard(change.code)
        if self.fail_after == len(changes):
            raise self.send_error
        return self.send_result

    def flush(self):
        self.assert_shared_lock()
        self.events.append(("flush",))
        if self.on_flush is not None:
            self.on_flush()
        if self.flush_error is not None:
            raise self.flush_error
        return self.flush_result


class OwnedKeyLedgerTests(unittest.TestCase):
    def make_ledger(self):
        lock = RLock()
        sink = FakeSink(lock)
        ledger = OwnedKeyLedger(sink, mutation_lock=lock)
        return ledger, sink, lock

    def assert_owned(self, ledger, *keys):
        self.assertEqual(ledger.owned_keys, frozenset(keys))

    def test_constructor_is_inert_and_requires_shared_rlock_and_sink(self):
        ledger, sink, _ = self.make_ledger()
        self.assertEqual(sink.events, [])
        self.assertFalse(ledger.closing)
        self.assertFalse(ledger.faulted)
        self.assert_owned(ledger)
        self.assertIsInstance(sink, KeySink)
        for lock in (None, Lock(), object()):
            with self.subTest(lock=lock), self.assertRaises(TypeError):
                OwnedKeyLedger(sink, mutation_lock=cast(Any, lock))
        for bad_sink in (None, object(), type("BadSink", (), {"send": None, "flush": None})()):
            with self.subTest(sink=bad_sink), self.assertRaises(TypeError):
                OwnedKeyLedger(cast(Any, bad_sink), mutation_lock=RLock())

    def test_changes_are_immutable_normalized_linux_key_codes_and_values(self):
        change = KeyChange(A, 1)
        with self.assertRaises(FrozenInstanceError):
            cast(Any, change).value = 0
        for code in (None, "KEY_A", True, -1, 0x300, 1.0):
            with self.subTest(code=code), self.assertRaises((TypeError, ValueError)):
                KeyChange(cast(Any, code), 1)
        for value in (None, "1", True, -1, 3, 1.0):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                KeyChange(A, cast(Any, value))
        self.assertEqual(KeyChange(0x2FF, 2).code, 0x2FF)

    def test_changes_have_no_instance_dictionary_or_shadow_validator_slot(self):
        change = KeyChange(A, 1)
        self.assertFalse(hasattr(change, "__dict__"))
        with self.assertRaises(AttributeError):
            object.__setattr__(change, "__post_init__", lambda: None)

    def test_tampered_scalars_refuse_whole_batch_without_io_or_state_change(self):
        for field, value in (("code", 0x300), ("code", -1), ("code", True),
                             ("code", "KEY_A"), ("value", 3), ("value", True)):
            with self.subTest(field=field, value=value):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1),))
                sink.events.clear()
                change = KeyChange(CTRL, 1)
                object.__setattr__(change, field, value)
                with self.assertRaises((TypeError, ValueError)):
                    ledger.emit((KeyChange(B, 1), change))
                self.assert_owned(ledger, A)
                self.assertEqual(sink.events, [])
                self.assertEqual(sink.down, {FOREIGN, A})
                self.assertFalse(ledger.faulted)
                self.assertFalse(ledger.closing)

    def test_shadow_validator_cannot_bypass_tampered_code(self):
        ledger, sink, _ = self.make_ledger()
        change = KeyChange(A, 1)
        called = []
        dictionary = getattr(change, "__dict__", None)
        if dictionary is not None:
            dictionary["__post_init__"] = lambda: called.append(True)
        object.__setattr__(change, "code", 0x300)
        with self.assertRaises(ValueError):
            ledger.emit((change,))
        self.assertEqual(called, [])
        self.assert_owned(ledger)
        self.assertEqual(sink.events, [])
        self.assertFalse(ledger.faulted)

    def test_shadow_validator_never_executes_reentrant_prevalidation_callback(self):
        ledger, sink, _ = self.make_ledger()
        change = KeyChange(A, 1)
        called = []
        def callback():
            called.append(True)
            ledger.close_admission()
        dictionary = getattr(change, "__dict__", None)
        if dictionary is not None:
            dictionary["__post_init__"] = callback
        else:
            with self.assertRaises(AttributeError):
                object.__setattr__(change, "__post_init__", callback)
        ledger.emit((change,))
        self.assertEqual(called, [])
        self.assert_owned(ledger, A)
        self.assertFalse(ledger.faulted)
        self.assertFalse(ledger.closing)
        self.assertEqual(sink.down, {FOREIGN, A})

    def test_delivery_uses_detached_normalized_changes_not_caller_instances(self):
        ledger, sink, _ = self.make_ledger()
        change = KeyChange(A, 1)
        def mutate_source(changes):
            object.__setattr__(change, "code", FOREIGN)
            object.__setattr__(change, "value", 0)
        sink.on_send = mutate_source
        ledger.emit((change,))
        sent = sink.events[0][1]
        self.assertIsNot(sent[0], change)
        self.assertEqual(sent, (KeyChange(A, 1),))
        self.assert_owned(ledger, A)
        self.assertEqual(sink.down, {FOREIGN, A})
        sink.on_send = None
        ledger.release_owned_keys()
        self.assert_owned(ledger)
        self.assertEqual(sink.down, {FOREIGN})

    def test_exact_1024_change_boundary_is_one_acknowledged_batch(self):
        self.assertEqual(getattr(owned_keys_core, "MAX_BATCH_CHANGES", None), 1024)
        ledger, sink, _ = self.make_ledger()
        batch = (KeyChange(A, 1),) + (KeyChange(A, 2),) * 1023
        ledger.emit(batch)
        self.assertEqual(sink.events, [("send", batch), ("flush",)])
        self.assert_owned(ledger, A)
        self.assertFalse(ledger.faulted)
        ledger.release_owned_keys()
        self.assert_owned(ledger)

    def test_overlimit_refuses_before_scan_without_io_fault_or_bookkeeping_change(self):
        for batch in ((KeyChange(B, 1),) * 1025, (object(),) * 1025):
            with self.subTest(malformed=type(batch[0]) is not KeyChange):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1),))
                sink.events.clear()
                with self.assertRaisesRegex(OwnedKeysError, "1024"):
                    ledger.emit(cast(Any, batch))
                self.assertEqual(sink.events, [])
                self.assert_owned(ledger, A)
                self.assertEqual(sink.down, {FOREIGN, A})
                self.assertFalse(ledger.faulted)
                self.assertFalse(ledger.closing)
                ledger.emit((KeyChange(A, 0),))
                self.assert_owned(ledger)

    def test_batch_limit_allows_full_768_key_recovery_without_splitting(self):
        ledger, sink, _ = self.make_ledger()
        sink.down.clear()  # This fixture has no foreign physical keys.
        ledger.emit(tuple(KeyChange(code, 1) for code in range(768)))
        self.assertEqual(ledger.owned_keys, frozenset(range(768)))
        sink.events.clear()
        ledger.close_admission()
        ledger.release_owned_keys()
        expected = tuple(KeyChange(code, 0) for code in range(768))
        self.assertEqual(sink.events, [("send", expected), ("flush",)])
        self.assert_owned(ledger)
        self.assertEqual(sink.down, set())
        ledger.check_retirement()

    def test_normal_press_repeat_release_and_immutable_snapshot(self):
        ledger, sink, _ = self.make_ledger()
        ledger.emit((KeyChange(A, 1),))
        snapshot = ledger.owned_keys
        self.assert_owned(ledger, A)
        ledger.emit((KeyChange(A, 2), KeyChange(A, 2)))
        self.assert_owned(ledger, A)
        ledger.emit((KeyChange(A, 0),))
        self.assert_owned(ledger)
        self.assertEqual(snapshot, frozenset({A}))
        self.assertEqual(sink.down, {FOREIGN})
        self.assertEqual([event[0] for event in sink.events], ["send", "flush"] * 3)

    def test_chord_and_press_release_in_one_batch_track_before_io(self):
        ledger, sink, _ = self.make_ledger()
        chord = (KeyChange(CTRL, 1), KeyChange(A, 1), KeyChange(A, 2),
                 KeyChange(A, 0), KeyChange(CTRL, 0))
        sink.on_send = lambda changes: self.assert_owned(ledger, CTRL, A)
        sink.on_flush = lambda: self.assert_owned(ledger, CTRL, A)
        ledger.emit(chord)
        self.assert_owned(ledger)
        self.assertEqual(sink.events, [("send", chord), ("flush",)])
        self.assertEqual(sink.down, {FOREIGN})

    def test_unknown_repeat_or_release_refuses_entire_batch_before_io(self):
        for bad in ((KeyChange(A, 2),), (KeyChange(A, 0),),
                    (KeyChange(B, 1), KeyChange(A, 2)),
                    (KeyChange(B, 1), KeyChange(FOREIGN, 0)),
                    (KeyChange(B, 1), KeyChange(B, 0), KeyChange(B, 2)),
                    (KeyChange(B, 1), KeyChange(B, 0), KeyChange(B, 0))):
            with self.subTest(batch=bad):
                ledger, sink, _ = self.make_ledger()
                with self.assertRaises(OwnedKeysError):
                    ledger.emit(bad)
                self.assert_owned(ledger)
                self.assertEqual(sink.events, [])
                self.assertFalse(ledger.faulted)

    def test_malformed_batch_never_invokes_an_iterator_or_sink(self):
        class UnsafeIterable:
            def __iter__(self):
                raise AssertionError("must not execute arbitrary iterable code")
        for bad in (None, [], [KeyChange(A, 1)], UnsafeIterable(),
                    ((A, 1),), (KeyChange(A, 1), None)):
            with self.subTest(batch=type(bad).__name__):
                ledger, sink, _ = self.make_ledger()
                with self.assertRaises(TypeError):
                    ledger.emit(cast(Any, bad))
                self.assert_owned(ledger)
                self.assertEqual(sink.events, [])

    def test_failed_mixed_batch_retains_union_before_during_and_after_send(self):
        batch = (KeyChange(A, 0), KeyChange(CTRL, 1), KeyChange(B, 1),
                 KeyChange(B, 0), KeyChange(CTRL, 0))
        for prefix in range(len(batch) + 1):
            with self.subTest(prefix=prefix):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1),))
                sink.events.clear()
                sink.fail_after = prefix
                sink.on_send = lambda changes, ledger=ledger: self.assert_owned(ledger, A, B, CTRL)
                with self.assertRaises(OSError) as raised:
                    ledger.emit(batch)
                self.assertIs(raised.exception, sink.send_error)
                self.assert_owned(ledger, A, B, CTRL)
                self.assertTrue(ledger.faulted)
                self.assertEqual(sink.events, [("send", batch)])
                for later in ((), (KeyChange(A, 2),), (KeyChange(B, 1),)):
                    with self.assertRaises(OwnedKeysError):
                        ledger.emit(later)
                self.assertEqual(sink.events, [("send", batch)])

    def test_flush_failure_keeps_old_and_new_keys_even_after_keyups_applied(self):
        for error in (OSError("flush before ack"), KeyboardInterrupt(), SystemExit()):
            with self.subTest(error=type(error).__name__):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1),))
                sink.flush_error = error
                with self.assertRaises(type(error)) as raised:
                    ledger.emit((KeyChange(A, 0), KeyChange(B, 1), KeyChange(B, 0)))
                self.assertIs(raised.exception, error)
                self.assert_owned(ledger, A, B)
                self.assertEqual(sink.down, {FOREIGN})
                self.assertTrue(ledger.faulted)

    def test_interrupt_during_send_is_terminal_and_keeps_potential_presses(self):
        ledger, sink, _ = self.make_ledger()
        sink.fail_after = 1
        sink.send_error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            ledger.emit((KeyChange(A, 1), KeyChange(B, 1)))
        self.assert_owned(ledger, A, B)
        self.assertTrue(ledger.faulted)
        self.assertEqual(sink.down, {FOREIGN, A})

    def test_non_none_ack_is_not_success_for_send_or_flush(self):
        for stage in ("send", "flush"):
            for result in (False, True, 0, 1, (), object()):
                with self.subTest(stage=stage, result=result):
                    ledger, sink, _ = self.make_ledger()
                    setattr(sink, stage + "_result", result)
                    with self.assertRaises(OwnedKeysError):
                        ledger.emit((KeyChange(A, 1), KeyChange(A, 0)))
                    self.assertTrue(ledger.faulted)
                    self.assert_owned(ledger, A)
                    self.assertEqual(len(sink.events), 1 if stage == "send" else 2)

    def test_release_only_sends_owned_keyups_and_flushes_even_when_empty(self):
        ledger, sink, _ = self.make_ledger()
        ledger.release_owned_keys()
        self.assertEqual(sink.events, [("send", ()), ("flush",)])
        ledger.emit((KeyChange(B, 1), KeyChange(A, 1)))
        sink.events.clear()
        sink.on_flush = lambda: self.assert_owned(ledger, A, B)
        self.assertIsNone(ledger.release_owned_keys())
        self.assertEqual(sink.events, [("send", (KeyChange(A, 0), KeyChange(B, 0))),
                                       ("flush",)])
        self.assert_owned(ledger)
        self.assertEqual(sink.down, {FOREIGN})

    def test_subset_release_preserves_unrelated_owned_key_and_sorts_only_selected_keyups(self):
        ledger, sink, lock = self.make_ledger()
        ledger.emit((KeyChange(B, 1), KeyChange(A, 1), KeyChange(CTRL, 1)))
        sink.events.clear()
        sink.on_flush = lambda: self.assert_owned(ledger, A, B, CTRL)
        with lock:
            self.assertIsNone(ledger.release_keys(frozenset({B, CTRL})))
        self.assertEqual(sink.events, [
            ("send", (KeyChange(CTRL, 0), KeyChange(B, 0))), ("flush",),
        ])
        self.assert_owned(ledger, A)
        self.assertEqual(sink.down, {FOREIGN, A})
        self.assertFalse(ledger.faulted)
        sink.on_flush = None
        ledger.emit((KeyChange(A, 2),))
        before = list(sink.events)
        with self.assertRaises(OwnedKeysError):
            ledger.release_keys(frozenset({B}))
        self.assertEqual(sink.events, before)
        self.assert_owned(ledger, A)
        ledger.release_owned_keys()
        self.assertEqual(sink.events[-2:], [("send", (KeyChange(A, 0),)), ("flush",)])
        self.assert_owned(ledger)
        self.assertEqual(sink.down, {FOREIGN})

    def test_subset_release_failures_retain_selected_and_unrelated_keys_until_explicit_recovery(self):
        for stage in ("before", "partial", "after", "flush", "send_ack", "flush_ack",
                      "send_interrupt", "flush_interrupt"):
            with self.subTest(stage=stage):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1), KeyChange(B, 1), KeyChange(CTRL, 1)))
                ledger.close_admission()
                selected = frozenset({B, CTRL})
                sink.fail_after = {"before": 0, "partial": 1, "after": 2,
                                   "send_interrupt": 1}.get(stage)
                if stage == "send_interrupt":
                    sink.send_error = KeyboardInterrupt()
                sink.flush_error = (OSError("flush") if stage == "flush" else
                                    KeyboardInterrupt() if stage == "flush_interrupt" else None)
                sink.send_result = False if stage == "send_ack" else None
                sink.flush_result = False if stage == "flush_ack" else None
                sink.events.clear()
                with self.assertRaises((OSError, OwnedKeysError, KeyboardInterrupt)):
                    ledger.release_keys(selected)
                self.assert_owned(ledger, A, B, CTRL)
                self.assertTrue(ledger.faulted)
                self.assertEqual(sink.events[0], (
                    "send", (KeyChange(CTRL, 0), KeyChange(B, 0)),
                ))
                self.assertEqual(len(sink.events), 2 if stage in (
                    "flush", "flush_ack", "flush_interrupt",
                ) else 1)
                sink.fail_after = sink.flush_error = sink.send_result = sink.flush_result = None
                sink.events.clear()
                ledger.release_keys(selected)
                self.assertEqual(sink.events, [
                    ("send", (KeyChange(CTRL, 0), KeyChange(B, 0))), ("flush",),
                ])
                self.assert_owned(ledger, A)
                self.assertEqual(sink.down, {FOREIGN, A})
                self.assertTrue(ledger.faulted)
                with self.assertRaises(OwnedKeysError):
                    ledger.check_retirement()
                with self.assertRaises(OwnedKeysError):
                    ledger.emit((KeyChange(A, 2),))
                ledger.release_owned_keys()
                ledger.check_retirement()
                self.assertTrue(ledger.faulted)
                self.assertEqual(sink.down, {FOREIGN})

    def test_subset_release_recovers_faulted_keys_without_requiring_close(self):
        ledger, sink, _ = self.make_ledger()
        ledger.emit((KeyChange(A, 1),))
        sink.fail_after = 0
        with self.assertRaises(OSError):
            ledger.emit((KeyChange(B, 1),))
        sink.fail_after = None
        sink.events.clear()
        ledger.release_keys(frozenset({B}))
        self.assertEqual(sink.events, [("send", (KeyChange(B, 0),)), ("flush",)])
        self.assert_owned(ledger, A)
        self.assertTrue(ledger.faulted)
        self.assertFalse(ledger.closing)
        with self.assertRaises(OwnedKeysError):
            ledger.emit((KeyChange(A, 2),))

    def test_invalid_release_subsets_refuse_before_io_without_fault_or_ownership_change(self):
        class KeyCode(int):
            pass
        class UnsafeFrozenSet(frozenset):
            def __iter__(self):
                raise AssertionError("must reject frozenset subclasses without iteration")
        class UnsafeIterable:
            def __iter__(self):
                raise AssertionError("must not convert arbitrary iterables")
        class UnsafeCode:
            def __hash__(self):
                return A
            def __eq__(self, other):
                raise AssertionError("must validate codes before comparing ownership")
        cases = (
            (None, TypeError), ({A}, TypeError), ([A], TypeError), ((A,), TypeError),
            (UnsafeFrozenSet({A}), TypeError), (UnsafeIterable(), TypeError),
            (frozenset({True}), TypeError), (frozenset({float(A)}), TypeError),
            (frozenset({KeyCode(A)}), TypeError), (frozenset({UnsafeCode()}), TypeError),
            (frozenset({None}), TypeError), (frozenset({"KEY_A"}), TypeError),
            (frozenset({-1}), ValueError), (frozenset({0x300}), ValueError),
            (frozenset({FOREIGN}), OwnedKeysError), (frozenset({A, FOREIGN}), OwnedKeysError),
        )
        for codes, error in cases:
            with self.subTest(codes_type=type(codes).__name__, error=error.__name__):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1), KeyChange(1, 1)))
                sink.events.clear()
                with self.assertRaises(error):
                    ledger.release_keys(cast(Any, codes))
                self.assert_owned(ledger, A, 1)
                self.assertEqual(sink.events, [])
                self.assertEqual(sink.down, {FOREIGN, A, 1})
                self.assertFalse(ledger.faulted)
                self.assertFalse(ledger.closing)

    def test_overlarge_release_subset_refuses_before_code_validation_or_io(self):
        ledger, sink, _ = self.make_ledger()
        ledger.emit((KeyChange(A, 1),))
        sink.events.clear()
        with self.assertRaisesRegex(OwnedKeysError, "768"):
            ledger.release_keys(frozenset(range(769)))
        self.assert_owned(ledger, A)
        self.assertEqual(sink.events, [])
        self.assertFalse(ledger.faulted)

    def test_subset_release_supports_all_768_keys_in_one_batch(self):
        ledger, sink, _ = self.make_ledger()
        sink.down.clear()
        ledger.emit(tuple(KeyChange(code, 1) for code in range(768)))
        sink.events.clear()
        ledger.release_keys(frozenset(range(768)))
        self.assertEqual(sink.events, [
            ("send", tuple(KeyChange(code, 0) for code in range(768))), ("flush",),
        ])
        self.assert_owned(ledger)
        self.assertEqual(sink.down, set())
        self.assertFalse(ledger.faulted)

    def test_empty_release_subset_flushes_without_touching_unselected_keys(self):
        for held in (False, True):
            with self.subTest(held=held):
                ledger, sink, _ = self.make_ledger()
                if held:
                    ledger.emit((KeyChange(A, 1),))
                sink.events.clear()
                ledger.release_keys(frozenset())
                self.assertEqual(sink.events, [("send", ()), ("flush",)])
                self.assertEqual(ledger.owned_keys, frozenset({A}) if held else frozenset())
                self.assertEqual(sink.down, {FOREIGN, A} if held else {FOREIGN})
                self.assertFalse(ledger.faulted)

    def test_empty_subset_flush_failure_latches_fault_and_preserves_unrelated_keys(self):
        ledger, sink, _ = self.make_ledger()
        ledger.emit((KeyChange(A, 1),))
        sink.events.clear()
        sink.flush_error = OSError("empty subset flush")
        with self.assertRaises(OSError):
            ledger.release_keys(frozenset())
        self.assertEqual(sink.events, [("send", ()), ("flush",)])
        self.assert_owned(ledger, A)
        self.assertTrue(ledger.faulted)
        ledger.close_admission()
        sink.flush_error = None
        sink.events.clear()
        ledger.release_keys(frozenset())
        self.assertEqual(sink.events, [("send", ()), ("flush",)])
        self.assert_owned(ledger, A)
        self.assertTrue(ledger.faulted)
        ledger.release_owned_keys()
        ledger.check_retirement()
        self.assertTrue(ledger.faulted)

    def test_failed_release_retains_all_entries_and_owner_recovery_is_explicit(self):
        for stage in ("before", "partial", "after", "flush", "send_ack", "flush_ack"):
            with self.subTest(stage=stage):
                ledger, sink, _ = self.make_ledger()
                ledger.emit((KeyChange(A, 1), KeyChange(B, 1)))
                ledger.close_admission()
                sink.fail_after = {"before": 0, "partial": 1, "after": 2}.get(stage)
                sink.flush_error = OSError("flush") if stage == "flush" else None
                sink.send_result = False if stage == "send_ack" else None
                sink.flush_result = False if stage == "flush_ack" else None
                sink.events.clear()
                with self.assertRaises((OSError, OwnedKeysError)):
                    ledger.release_owned_keys()
                self.assert_owned(ledger, A, B)
                self.assertTrue(ledger.faulted)
                with self.assertRaises(OwnedKeysError):
                    ledger.check_retirement()
                self.assertEqual(len(sink.events), 2 if stage in ("flush", "flush_ack") else 1)
                sink.fail_after = sink.flush_error = sink.send_result = sink.flush_result = None
                ledger.release_owned_keys()
                self.assert_owned(ledger)
                self.assertTrue(ledger.faulted)
                ledger.check_retirement()
                self.assertEqual(sink.down, {FOREIGN})
                with self.assertRaises(OwnedKeysError):
                    ledger.emit((KeyChange(A, 1),))

    def test_empty_flush_failure_still_faults_and_can_be_recovered_while_closing(self):
        ledger, sink, _ = self.make_ledger()
        ledger.close_admission()
        sink.flush_error = OSError("empty flush")
        with self.assertRaises(OSError):
            ledger.release_owned_keys()
        self.assert_owned(ledger)
        self.assertTrue(ledger.faulted)
        sink.flush_error = None
        ledger.release_owned_keys()
        ledger.check_retirement()
        self.assertTrue(ledger.faulted)

    def test_close_is_permanent_and_retirement_requires_closed_and_empty(self):
        ledger, sink, lock = self.make_ledger()
        with self.assertRaises(OwnedKeysError):
            ledger.check_retirement()
        ledger.emit((KeyChange(A, 1),))
        with lock:
            ledger.close_admission()
            ledger.close_admission()
        self.assertTrue(ledger.closing)
        with self.assertRaises(OwnedKeysError):
            ledger.check_retirement()
        before = list(sink.events)
        with self.assertRaises(OwnedKeysError):
            ledger.emit((KeyChange(A, 0),))
        self.assertEqual(sink.events, before)
        self.assert_owned(ledger, A)
        ledger.release_owned_keys()
        self.assertIsNone(ledger.check_retirement())
        self.assertFalse(ledger.faulted)
        self.assertEqual(sink.down, {FOREIGN})

    def test_fault_recovery_does_not_reopen_normal_admission_even_without_close(self):
        ledger, sink, _ = self.make_ledger()
        sink.fail_after = 0
        with self.assertRaises(OSError):
            ledger.emit((KeyChange(A, 1),))
        sink.fail_after = None
        ledger.release_owned_keys()
        self.assert_owned(ledger)
        self.assertFalse(ledger.closing)
        self.assertTrue(ledger.faulted)
        with self.assertRaises(OwnedKeysError):
            ledger.emit((KeyChange(B, 1),))
        with self.assertRaises(OwnedKeysError):
            ledger.check_retirement()

    def test_reentrant_mutating_callbacks_are_rejected_even_if_sink_swallows_error(self):
        for phase in ("send", "flush"):
            for operation in ("emit", "release", "release_subset", "close", "retire"):
                for swallow in (False, True):
                    with self.subTest(phase=phase, operation=operation, swallow=swallow):
                        ledger, sink, _ = self.make_ledger()
                        nested = {
                            "emit": lambda ledger=ledger: ledger.emit((KeyChange(B, 1),)),
                            "release": ledger.release_owned_keys,
                            "release_subset": lambda ledger=ledger: ledger.release_keys(frozenset({A})),
                            "close": ledger.close_admission,
                            "retire": ledger.check_retirement,
                        }[operation]
                        def callback(*args, ledger=ledger, swallow=swallow, nested=nested):
                            self.assert_owned(ledger, A)
                            if swallow:
                                with self.assertRaises(OwnedKeysError):
                                    nested()
                            else:
                                nested()
                        setattr(sink, "on_" + phase, callback)
                        with self.assertRaises(OwnedKeysError):
                            ledger.emit((KeyChange(A, 1), KeyChange(A, 0)))
                        self.assert_owned(ledger, A)
                        self.assertFalse(ledger.closing)
                        self.assertTrue(ledger.faulted)
                        self.assertEqual(len(sink.events), 1 if phase == "send" else 2)

    def test_shared_lock_serializes_producers_without_interleaved_batches(self):
        ledger, sink, lock = self.make_ledger()
        started, finished = Event(), Event()
        errors = []
        def producer():
            started.set()
            try:
                ledger.emit((KeyChange(B, 1),))
            except (AssertionError, OSError, OwnedKeysError) as error:
                errors.append(error)
            finally:
                finished.set()
        with lock:
            thread = Thread(target=producer)
            thread.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(finished.wait(0.05))
            self.assertEqual(sink.events, [])
            ledger.emit((KeyChange(A, 1),))
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(finished.is_set())
        self.assert_owned(ledger, A, B)
        self.assertEqual(sink.events, [("send", (KeyChange(A, 1),)), ("flush",),
                                       ("send", (KeyChange(B, 1),)), ("flush",)])

    def test_close_waits_for_inflight_flush_and_gates_later_producers(self):
        ledger, sink, _ = self.make_ledger()
        in_flush, proceed, close_started, closed = Event(), Event(), Event(), Event()
        errors = []
        def flush():
            in_flush.set()
            if not proceed.wait(2):
                raise AssertionError("test failed to release flush")
        sink.on_flush = flush
        def producer():
            try:
                ledger.emit((KeyChange(A, 1),))
            except (AssertionError, OSError, OwnedKeysError) as error:
                errors.append(error)
        def close():
            close_started.set()
            ledger.close_admission()
            closed.set()
        producer_thread = Thread(target=producer)
        close_thread = Thread(target=close)
        producer_thread.start()
        try:
            self.assertTrue(in_flush.wait(2))
            close_thread.start()
            self.assertTrue(close_started.wait(2))
            self.assertFalse(closed.wait(0.05))
        finally:
            proceed.set()
            producer_thread.join(2)
            if close_thread.ident is not None:
                close_thread.join(2)
        self.assertFalse(producer_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())
        self.assert_owned(ledger, A)
        with self.assertRaises(OwnedKeysError):
            ledger.emit((KeyChange(B, 1),))


class Mode3LedgerIntegrationTests(unittest.TestCase):
    def make_driver(self):
        lock = RLock()
        sink = FakeSink(lock)
        ledger = OwnedKeyLedger(sink, mutation_lock=lock)
        memory = {"state": State.DISABLED, "tapping": True}
        events = sink.events
        def observe():
            return DriverObservation(
                state=memory["state"], ownership_ready=True,
                mode3_profile_ready=True, input_ready=True,
                system_numlock=True, active_contacts=0,
                owned_keys_down=len(ledger.owned_keys), conflicting_keys_down=0,
            )
        def commit(enabled):
            memory["state"] = State.ENABLED if enabled else State.DISABLED
        def tapping(enabled):
            events.append(("tapping", enabled))
            memory["tapping"] = enabled
        hooks = Mode3DriverHooks(
            observe=observe,
            enable_transport=lambda: events.append(("enable",)),
            disable_transport=lambda: events.append(("disable",)),
            release_owned_keys=ledger.release_owned_keys,
            commit_enabled=commit,
            set_tapping_enabled=tapping,
            read_tapping_enabled=lambda: memory["tapping"],
        )
        adapter = Mode3DriverAdapter(hooks, mutation_lock=lock)
        return ledger, sink, adapter, memory

    def test_real_mode3_adapter_flushes_owned_releases_before_disable_then_tapping_on(self):
        ledger, sink, adapter, memory = self.make_driver()
        adapter.set_device_enabled(True)
        self.assertEqual(sink.events, [("tapping", False), ("enable",)])
        ledger.emit((KeyChange(A, 1), KeyChange(B, 1)))
        sink.events.clear()
        adapter.set_device_enabled(False)
        self.assertEqual(sink.events, [
            ("send", (KeyChange(A, 0), KeyChange(B, 0))), ("flush",),
            ("disable",), ("tapping", True),
        ])
        self.assertEqual(memory, {"state": State.DISABLED, "tapping": True})
        self.assertEqual(sink.down, {FOREIGN})
        self.assertEqual(ledger.owned_keys, frozenset())
        self.assertFalse(adapter.uncertain)

    def test_partial_release_or_flush_failure_prevents_disable_and_tapping_on(self):
        for stage in ("partial", "flush", "bad_ack"):
            with self.subTest(stage=stage):
                ledger, sink, adapter, memory = self.make_driver()
                adapter.set_device_enabled(True)
                ledger.emit((KeyChange(A, 1), KeyChange(B, 1)))
                sink.events.clear()
                sink.fail_after = 1 if stage == "partial" else None
                sink.flush_error = OSError("flush failed") if stage == "flush" else None
                sink.flush_result = False if stage == "bad_ack" else None
                with self.assertRaises((OSError, OwnedKeysError)):
                    adapter.set_device_enabled(False)
                self.assertNotIn(("disable",), sink.events)
                self.assertNotIn(("tapping", True), sink.events)
                self.assertEqual(memory, {"state": State.ENABLED, "tapping": False})
                self.assertTrue(adapter.uncertain)
                self.assertTrue(ledger.faulted)
                self.assertEqual(ledger.owned_keys, frozenset({A, B}))
                adapter.close()
                ledger.close_admission()
                sink.fail_after = sink.flush_error = sink.flush_result = None
                ledger.release_owned_keys()
                ledger.check_retirement()
                self.assertTrue(adapter.uncertain)
                self.assertTrue(ledger.faulted)
                self.assertEqual(sink.down, {FOREIGN})


if __name__ == "__main__":
    unittest.main()
