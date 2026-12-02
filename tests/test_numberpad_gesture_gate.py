"""Fake selected-stream events only: no evdev, devices, desktop or driver reads."""

import unittest
from dataclasses import FrozenInstanceError, replace
from threading import Event, Lock, RLock, Thread
from typing import Any, cast
from unittest import mock

from test_numberpad_driver_adapter import Mode3MemoryDriver

from integrations.numberpad.controller import Controller, Outcome, State, TappingPolicy
from integrations.numberpad.dispatcher import Dispatcher
from integrations.numberpad.driver_adapter import AdapterRefused, Mode3DriverAdapter
from integrations.numberpad.gesture_gate import ContactGestureGate, GestureIntent
from integrations.numberpad.owned_keys import KeyChange, OwnedKeyLedger

# Literal Linux ABI values: tests must not simply repeat an implementation typo.
SYN, KEY, ABS = 0, 1, 3
REPORT, DROPPED, SLOT, TRACKING, TOUCH = 0, 3, 47, 57, 330


class Stream:
    """Owner-side normalized stream and independently supplied key knowledge."""

    def __init__(self, *, touch=False, slots=2, lock=None, current_slot=0):
        self.lock = RLock() if lock is None else lock
        self.gate = ContactGestureGate(mutation_lock=self.lock, slot_count=slots, reports_touch=touch)
        self.touch = touch
        self.slots = slots
        self.current_slot = current_slot  # Known synthetic kernel selection, not a gate default.
        self.instance = "dispatcher-lifetime-a"
        self.owned = 0
        self.conflicts = 0

    def idle(self):
        self.gate.resynchronize((-1,) * self.slots, current_slot=self.current_slot,
                                touch=0 if self.touch else None)

    def event(self, kind, code, value):
        if kind == ABS and code == SLOT and type(value) is int and 0 <= value < self.slots:
            self.current_slot = value
        return self.gate.feed(kind, code, value, instance=self.instance,
                              owned_keys_down=self.owned, conflicting_keys_down=self.conflicts)

    def contact(self, slot, tracking_id):
        assert self.event(ABS, SLOT, slot) is None
        assert self.event(ABS, TRACKING, tracking_id) is None

    def report(self):
        return self.event(SYN, REPORT, 0)

    def active(self, tracking_id=0):
        self.idle()
        self.contact(0, tracking_id)
        if self.touch:
            self.event(KEY, TOUCH, 1)
        assert self.report() is None

    def arm(self, enabled=True, generation=7):
        return self.gate.arm(enabled, self.instance, generation)

    def release(self):
        self.contact(0, -1)
        if self.touch:
            self.event(KEY, TOUCH, 0)
        return self.report()


class ContactGestureGateTests(unittest.TestCase):
    def test_startup_is_unknown_and_only_complete_resync_establishes_baseline(self):
        gate = ContactGestureGate(mutation_lock=RLock(), slot_count=2, reports_touch=True)
        self.assertIsNone(gate.active_contacts)
        gate.resynchronize((0, -1), current_slot=0, touch=1)
        self.assertIs(type(gate.active_contacts), int)
        self.assertEqual(gate.active_contacts, 1)
        gate.resynchronize((-1, -1), current_slot=1, touch=0)
        self.assertIs(type(gate.active_contacts), int)
        self.assertEqual(gate.active_contacts, 0)

    def test_requires_resynchronization_distinguishes_loss_from_known_dirty_frame(self):
        stream = Stream()
        self.assertIs(stream.gate.requires_resynchronization, True)
        self.assertIsNone(stream.gate.active_contacts)
        with self.assertRaises(AttributeError):
            cast(Any, stream.gate).requires_resynchronization = False
        stream.idle()
        self.assertIs(stream.gate.requires_resynchronization, False)
        for tracking_id in (10, -1):
            stream.event(ABS, TRACKING, tracking_id)
            self.assertIsNone(stream.gate.active_contacts)
            self.assertIs(stream.gate.requires_resynchronization, False)
            self.assertIsNone(stream.gate.active_contacts)  # Reading does not commit the frame.
            self.assertIsNone(stream.report())
            self.assertIs(stream.gate.requires_resynchronization, False)

        for loss in ("invalidate", (ABS, SLOT, -1), (ABS, SLOT, 2),
                     (ABS, TRACKING, -2), (SYN, DROPPED, 0)):
            with self.subTest(loss=loss):
                stream.active(10)
                self.assertIs(stream.gate.requires_resynchronization, False)
                if loss == "invalidate":
                    stream.gate.invalidate()
                else:
                    stream.event(*loss)
                # Non-SYN errors must expose loss immediately, before a report.
                self.assertIs(stream.gate.requires_resynchronization, True)
                self.assertIsNone(stream.gate.active_contacts)
                self.assertIsNone(stream.release())
                self.assertIs(stream.gate.requires_resynchronization, True)
                stream.gate.resynchronize((11, -1), current_slot=stream.current_slot)
                self.assertIs(stream.gate.requires_resynchronization, False)
                self.assertEqual(stream.gate.active_contacts, 1)

    def test_required_real_metadata_and_shared_reentrant_lock_are_bounded(self):
        for count in (None, True, 0, -1, 257, 1.0):
            with self.subTest(count=count), self.assertRaises(ValueError):
                ContactGestureGate(mutation_lock=RLock(), slot_count=cast(Any, count), reports_touch=False)
        for touch in (None, 0, 1, "yes"):
            with self.subTest(touch=touch), self.assertRaises(TypeError):
                ContactGestureGate(mutation_lock=RLock(), slot_count=1, reports_touch=cast(Any, touch))
        for lock in (None, Lock(), object()):
            with self.subTest(lock=lock), self.assertRaises(TypeError):
                ContactGestureGate(mutation_lock=cast(Any, lock), slot_count=1, reports_touch=False)
        for kwargs in ({}, {"slot_count": 2}, {"reports_touch": False}):
            with self.assertRaises(TypeError):
                cast(Any, ContactGestureGate)(mutation_lock=RLock(), **kwargs)
        for count in (1, 256):
            gate = ContactGestureGate(mutation_lock=RLock(), slot_count=count, reports_touch=False)
            gate.resynchronize((-1,) * count, current_slot=count - 1)
            self.assertEqual(gate.active_contacts, 0)

    def test_unknown_startup_events_and_reports_never_guess_idle(self):
        stream = Stream(touch=True)
        self.assertFalse(stream.arm())
        stream.contact(0, 0)
        stream.event(KEY, TOUCH, 1)
        stream.report()
        stream.contact(0, -1)
        stream.event(KEY, TOUCH, 0)
        for _ in range(3):
            self.assertIsNone(stream.report())
            self.assertIsNone(stream.gate.active_contacts)
        stream.idle()
        self.assertEqual(stream.gate.active_contacts, 0)
        self.assertFalse(stream.arm())

    def test_incomplete_incoherent_or_noninteger_resync_cancels_and_stays_lost(self):
        bad = [([], 0), ((-1,), 0), ((-1, -1, -1), 0), ((0, 0), 1),
               ((True, -1), 1), ((1.0, -1), 1), ((-2, -1), 0),
               (((1 << 31), -1), 1), ((0, -1), 0), ((-1, -1), 1),
               ((-1, -1), None), ((-1, -1), False), ((0, -1), 2)]
        for ids, touch in bad:
            with self.subTest(ids=ids, touch=touch):
                stream = Stream(touch=True)
                stream.active()
                self.assertTrue(stream.arm())
                with self.assertRaises(ValueError):
                    stream.gate.resynchronize(ids, current_slot=stream.current_slot, touch=touch)
                self.assertIsNone(stream.gate.active_contacts)
                stream.release()
                self.assertIsNone(stream.report())
                self.assertIsNone(stream.gate.active_contacts)
        stream = Stream()
        with self.assertRaises(ValueError):
            stream.gate.resynchronize((-1, -1), current_slot=stream.current_slot, touch=0)

    def test_resync_restores_current_slot_for_implicit_up_and_down(self):
        for touch in (False, True):
            for slot in (0, 1):
                with self.subTest(touch=touch, slot=slot):
                    stream = Stream(touch=touch, current_slot=slot)
                    ids = (10, -1) if slot == 0 else (-1, 10)
                    stream.gate.resynchronize(ids, current_slot=slot, touch=1 if touch else None)
                    self.assertEqual(stream.gate.active_contacts, 1)
                    self.assertTrue(stream.arm(False))
                    stream.event(ABS, TRACKING, -1)  # No repeated ABS_MT_SLOT.
                    if touch:
                        stream.event(KEY, TOUCH, 0)
                    self.assertIsNone(stream.gate.active_contacts)
                    self.assertEqual(stream.report(), GestureIntent(False, stream.instance, 7))
                    self.assertEqual(stream.gate.active_contacts, 0)
                    self.assertIsNone(stream.report())
                    # The restored selection persists across complete reports.
                    stream.event(ABS, TRACKING, 11)
                    if touch:
                        stream.event(KEY, TOUCH, 1)
                    self.assertFalse(stream.arm(True, 8))
                    self.assertIsNone(stream.report())
                    self.assertEqual(stream.gate.active_contacts, 1)
                    self.assertTrue(stream.arm(True, 8))
                    stream.event(ABS, TRACKING, -1)
                    if touch:
                        stream.event(KEY, TOUCH, 0)
                    self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 8))
                    self.assertIsNone(stream.report())

    def test_idle_resync_uses_nonzero_current_slot_without_guessing(self):
        stream = Stream(current_slot=1)
        stream.idle()
        stream.event(ABS, TRACKING, 10)
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 1)
        self.assertTrue(stream.arm())
        # Releasing the OTHER slot cannot release the implicitly selected contact.
        stream.contact(0, -1)
        self.assertIsNone(stream.report())
        self.assertEqual(stream.gate.active_contacts, 1)
        stream.contact(1, -1)
        self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 7))
        # Synthetic recovery supplies its actual latest selection, not always 0.
        stream.idle()
        stream.event(ABS, TRACKING, 11)
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 1)
        stream.contact(0, -1)
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 1)

    def test_malformed_current_slot_cancels_and_requires_complete_resync(self):
        for touch in (False, True):
            for slot in (None, False, True, -1, 2, 1 << 31, 0.0, "0"):
                with self.subTest(touch=touch, current_slot=slot):
                    stream = Stream(touch=touch)
                    stream.active()
                    self.assertTrue(stream.arm())
                    with self.assertRaises(ValueError):
                        stream.gate.resynchronize((-1, -1), current_slot=cast(Any, slot),
                                                  touch=0 if touch else None)
                    self.assertIsNone(stream.gate.active_contacts)
                    self.assertFalse(stream.arm())
                    self.assertIsNone(stream.release())
                    self.assertIsNone(stream.gate.active_contacts)
                    stream.idle()
                    self.assertEqual(stream.gate.active_contacts, 0)

    def test_lost_stream_restores_authoritative_slot_without_reviving_intent(self):
        for loss in ("drop", "truncation"):
            with self.subTest(loss=loss):
                stream = Stream(touch=True)
                stream.active(10)
                self.assertTrue(stream.arm())
                if loss == "drop":
                    stream.event(SYN, DROPPED, 0)
                else:
                    stream.gate.invalidate()
                stream.contact(1, 11)
                stream.event(KEY, TOUCH, 1)
                self.assertIsNone(stream.report())
                self.assertIsNone(stream.gate.active_contacts)
                stream.gate.resynchronize((-1, 11), current_slot=stream.current_slot, touch=1)
                self.assertEqual(stream.gate.active_contacts, 1)
                self.assertFalse(stream.arm())
                stream.event(ABS, TRACKING, -1)
                stream.event(KEY, TOUCH, 0)
                self.assertIsNone(stream.report())
                self.assertEqual(stream.gate.active_contacts, 0)
                stream.event(ABS, TRACKING, 11)
                stream.event(KEY, TOUCH, 1)
                stream.report()
                self.assertTrue(stream.arm(False, 8))
                stream.event(ABS, TRACKING, -1)
                stream.event(KEY, TOUCH, 0)
                self.assertEqual(stream.report(), GestureIntent(False, stream.instance, 8))
                self.assertIsNone(stream.report())

    def test_current_slot_is_required_and_keyword_only(self):
        stream = Stream()
        with self.assertRaises(TypeError):
            cast(Any, stream.gate.resynchronize)((-1, -1))
        with self.assertRaises(TypeError):
            cast(Any, stream.gate.resynchronize)((-1, -1), 0)
        self.assertIsNone(stream.gate.active_contacts)
        stream.event(ABS, TRACKING, -1)
        self.assertIsNone(stream.report())
        self.assertIsNone(stream.gate.active_contacts)

    def test_first_committed_active_required_then_dirty_active_can_arm(self):
        stream = Stream(touch=True)
        stream.idle()
        stream.contact(0, 0)
        stream.event(KEY, TOUCH, 1)
        self.assertIsNone(stream.gate.active_contacts)
        self.assertFalse(stream.arm())
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 1)
        stream.event(ABS, 53, 321)  # ABS_MT_POSITION_X: ignore coordinate, dirty frame.
        self.assertIsNone(stream.gate.active_contacts)
        self.assertTrue(stream.arm(False, 17))
        intent = stream.release()
        self.assertEqual(intent, GestureIntent(False, stream.instance, 17))
        self.assertEqual(stream.gate.active_contacts, 0)
        self.assertIsNone(stream.report())
        with self.assertRaises(FrozenInstanceError):
            cast(Any, intent).enabled = True

    def test_duplicate_hold_slide_cannot_overwrite_toggle_or_rearm(self):
        stream = Stream()
        stream.active()
        self.assertTrue(stream.arm(True, 7))
        for generation in range(8, 12):
            stream.event(ABS, 53, generation)
            self.assertFalse(stream.arm(False, generation))
            self.assertIsNone(stream.report())
        stream.contact(0, -1)
        self.assertFalse(stream.arm(False, 12))
        self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 7))
        self.assertFalse(stream.arm())
        self.assertIsNone(stream.report())
        # Even ID 0 may be reused after authoritative all-up for a NEW episode.
        stream.contact(0, 0)
        stream.report()
        self.assertTrue(stream.arm(False, 20))
        self.assertEqual(stream.release(), GestureIntent(False, stream.instance, 20))

    def test_multitouch_waits_for_last_finger_not_legacy_slot_reset(self):
        stream = Stream(touch=True)
        stream.active(0)
        stream.contact(1, 5)
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 2)
        self.assertTrue(stream.arm())
        # A legacy recognizer's slot reset cannot change this private tracker.
        legacy_slots = [0, 5]
        legacy_slots[:] = [-1, -1]
        stream.contact(0, -1)
        self.assertIsNone(stream.report())
        self.assertEqual(stream.gate.active_contacts, 1)
        self.assertFalse(stream.arm(False))
        stream.contact(1, -1)
        stream.event(KEY, TOUCH, 0)
        self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 7))
        self.assertEqual(stream.gate.active_contacts, 0)

    def test_transient_allup_newdown_same_frame_never_fires_old_intent(self):
        for new_id in (0, 1):
            with self.subTest(new_id=new_id):
                stream = Stream(touch=True)
                stream.active()
                stream.arm()
                stream.contact(0, -1)
                stream.event(KEY, TOUCH, 0)
                self.assertIsNone(stream.gate.active_contacts)
                stream.contact(0, new_id)
                stream.event(KEY, TOUCH, 1)
                self.assertIsNone(stream.report())
                self.assertEqual(stream.gate.active_contacts, 1)
                self.assertFalse(stream.arm(False))
                self.assertIsNone(stream.release())
                stream.contact(0, new_id)
                stream.event(KEY, TOUCH, 1)
                stream.report()
                self.assertTrue(stream.arm(False))

    def test_direct_replacement_consumes_episode_before_first_arm(self):
        for touch in (False, True):
            for commit_replacement in (False, True):
                with self.subTest(touch=touch, commit_replacement=commit_replacement):
                    stream = Stream(touch=touch)
                    stream.active(10)
                    stream.contact(0, 11)
                    self.assertIsNone(stream.gate.active_contacts)
                    self.assertFalse(stream.arm(False))
                    if commit_replacement:
                        self.assertIsNone(stream.report())
                        self.assertEqual(stream.gate.active_contacts, 1)
                        self.assertFalse(stream.arm(False))
                    self.assertIsNone(stream.release())
                    self.assertEqual(stream.gate.active_contacts, 0)
                    stream.contact(0, 11)
                    if touch:
                        stream.event(KEY, TOUCH, 1)
                    self.assertFalse(stream.arm(False))
                    stream.report()
                    self.assertTrue(stream.arm(False, 8))
                    self.assertEqual(stream.release(), GestureIntent(False, stream.instance, 8))
                    self.assertIsNone(stream.report())

    def test_transient_allup_consumes_episode_before_first_arm(self):
        for touch in (False, True):
            for new_id in (10, 11):
                for commit_replacement in (False, True):
                    with self.subTest(touch=touch, new_id=new_id,
                                      commit_replacement=commit_replacement):
                        stream = Stream(touch=touch)
                        stream.active(10)
                        stream.contact(0, -1)
                        if touch:
                            stream.event(KEY, TOUCH, 0)
                        self.assertFalse(stream.arm(False))
                        stream.contact(0, new_id)
                        if touch:
                            stream.event(KEY, TOUCH, 1)
                        self.assertIsNone(stream.gate.active_contacts)
                        self.assertFalse(stream.arm(False))
                        if commit_replacement:
                            self.assertIsNone(stream.report())
                            self.assertEqual(stream.gate.active_contacts, 1)
                            self.assertFalse(stream.arm(False))
                        self.assertIsNone(stream.release())
                        self.assertEqual(stream.gate.active_contacts, 0)
                        stream.contact(0, new_id)
                        if touch:
                            stream.event(KEY, TOUCH, 1)
                        self.assertFalse(stream.arm(False))
                        stream.report()
                        self.assertTrue(stream.arm(False, 8))
                        self.assertEqual(stream.release(), GestureIntent(False, stream.instance, 8))
                        self.assertIsNone(stream.report())

    def test_committed_idle_allows_first_contact_and_next_gesture(self):
        for touch in (False, True):
            with self.subTest(touch=touch):
                stream = Stream(touch=touch)
                stream.idle()
                for generation in (7, 8):
                    stream.contact(0, 10)
                    if touch:
                        stream.event(KEY, TOUCH, 1)
                    self.assertIsNone(stream.gate.active_contacts)
                    self.assertFalse(stream.arm(False, generation))
                    stream.report()
                    self.assertEqual(stream.gate.active_contacts, 1)
                    self.assertTrue(stream.arm(False, generation))
                    self.assertEqual(stream.release(), GestureIntent(False, stream.instance, generation))
                    self.assertIsNone(stream.report())

    def test_replaced_or_reused_contact_id_cancels_without_backlog(self):
        # New ID directly replaces an occupied slot; known frame, old intent gone.
        stream = Stream()
        stream.active(0)
        stream.arm()
        stream.contact(0, 1)
        self.assertIsNone(stream.report())
        self.assertEqual(stream.gate.active_contacts, 1)
        self.assertFalse(stream.arm())
        self.assertIsNone(stream.release())
        # Reuse a recognized ID while another finger keeps the episode active.
        stream.active(0)
        stream.contact(1, 1)
        stream.report()
        stream.arm()
        stream.contact(0, -1)
        stream.report()
        stream.contact(0, 0)
        self.assertIsNone(stream.report())
        stream.contact(0, -1)
        stream.contact(1, -1)
        self.assertIsNone(stream.report())

    def test_invalid_slots_ids_duplicates_and_touch_frames_require_resync(self):
        invalid_frames = [((ABS, SLOT, -1),), ((ABS, SLOT, 2),),
                          ((ABS, SLOT, 0), (ABS, TRACKING, -2)),
                          ((ABS, SLOT, 1), (ABS, TRACKING, 0)),
                          ((KEY, TOUCH, 0),), ((KEY, TOUCH, 2),)]
        for events in invalid_frames:
            with self.subTest(events=events):
                stream = Stream(touch=True)
                stream.active()
                stream.arm()
                for event in events:
                    self.assertIsNone(stream.event(*event))
                self.assertIsNone(stream.report())
                self.assertIsNone(stream.gate.active_contacts)
                stream.release()
                self.assertIsNone(stream.report())
                self.assertIsNone(stream.gate.active_contacts)
                stream.idle()
                self.assertEqual(stream.gate.active_contacts, 0)
        # BTN_TOUCH=0 alone must not invent slot releases.
        stream = Stream(touch=True)
        stream.active()
        stream.event(KEY, TOUCH, 0)
        stream.report()
        self.assertIsNone(stream.gate.active_contacts)
        stream = Stream()
        stream.idle()
        stream.event(KEY, TOUCH, 0)  # Contradicts declared capability.
        stream.report()
        self.assertIsNone(stream.gate.active_contacts)

    def test_frame_validation_uses_final_touch_and_unique_ids_not_event_order(self):
        stream = Stream(touch=True)
        stream.active()
        stream.arm()
        stream.event(KEY, TOUCH, 0)  # BTN_TOUCH commonly precedes slot updates.
        stream.contact(0, -1)
        self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 7))
        stream.active()
        stream.contact(1, 1)
        stream.report()
        # Intermediate duplicate is resolved by the same complete frame.
        stream.contact(0, 1)
        stream.contact(1, -1)
        stream.report()
        self.assertEqual(stream.gate.active_contacts, 1)

    def test_drop_truncation_and_resync_cancel_intent_not_recover_from_reports(self):
        for loss in ("drop", "truncation", "unknown_syn"):
            with self.subTest(loss=loss):
                stream = Stream(touch=True)
                stream.active()
                stream.arm()
                if loss == "truncation":
                    stream.gate.invalidate()
                else:
                    stream.event(SYN, DROPPED if loss == "drop" else 2, 0)
                self.assertIsNone(stream.gate.active_contacts)
                self.assertIsNone(stream.release())
                self.assertIsNone(stream.gate.active_contacts)
                # Owner recovery can establish active contacts, but no rearming
                # of the consumed/lost episode, even if ID 0 is reused.
                stream.gate.resynchronize((0, -1), current_slot=stream.current_slot, touch=1)
                self.assertEqual(stream.gate.active_contacts, 1)
                self.assertFalse(stream.arm())
                self.assertIsNone(stream.release())
                stream.contact(0, 0)
                stream.event(KEY, TOUCH, 1)
                stream.report()
                self.assertTrue(stream.arm())
        stream = Stream()
        stream.active()
        stream.arm()
        stream.gate.resynchronize((0, -1), current_slot=stream.current_slot)
        self.assertFalse(stream.arm())
        self.assertIsNone(stream.release())

    def test_bad_event_envelopes_invalidate_before_raising(self):
        for event in ((True, 0, 0), (ABS, False, 0), (ABS, SLOT, True),
                      (ABS, SLOT, 0.0), ("EV_ABS", SLOT, 0),
                      (-1, SLOT, 0), (32, SLOT, 0), (ABS, 65536, 0),
                      (ABS, SLOT, 1 << 31), (ABS, SLOT, -(1 << 31) - 1),
                      (ABS, SLOT, None)):
            with self.subTest(event=event):
                stream = Stream()
                stream.active()
                stream.arm()
                with self.assertRaises((TypeError, ValueError)):
                    stream.event(*event)
                self.assertIsNone(stream.gate.active_contacts)
                self.assertIsNone(stream.release())
        stream = Stream()
        stream.active()
        stream.arm()
        stream.event(SYN, REPORT, 1)
        self.assertIsNone(stream.gate.active_contacts)

    def test_noncontact_keys_are_not_used_as_held_key_accounting(self):
        stream = Stream()
        stream.active()
        stream.arm()
        stream.event(KEY, 30, 1)  # Ignored: not a physical/global keyboard ledger.
        self.assertIsNone(stream.gate.active_contacts)
        self.assertEqual(stream.release(), GestureIntent(True, stream.instance, 7))

    def test_bad_key_accounting_cancels_even_before_allup_no_retry(self):
        for field in ("owned", "conflicts"):
            for bad in (None, False, True, -1, 0.0, "0"):
                with self.subTest(field=field, bad=bad):
                    stream = Stream()
                    stream.active()
                    stream.arm()
                    setattr(stream, field, bad)
                    stream.event(ABS, 53, 42)
                    setattr(stream, field, 0)
                    self.assertFalse(stream.arm(False))
                    self.assertIsNone(stream.release())
                    self.assertEqual(stream.gate.active_contacts, 0)
                    self.assertIsNone(stream.report())

    def test_allup_blocked_drops_instead_of_waiting_for_key_release(self):
        for field in ("owned", "conflicts"):
            stream = Stream()
            stream.active()
            stream.arm()
            setattr(stream, field, 1)
            self.assertIsNone(stream.release())
            self.assertEqual(stream.gate.active_contacts, 0)
            setattr(stream, field, 0)
            self.assertIsNone(stream.report())
            self.assertFalse(stream.arm(False))

    def test_keys_can_be_released_before_authoritative_allup(self):
        stream = Stream()
        stream.active()
        stream.owned = 1
        stream.conflicts = 1
        self.assertTrue(stream.arm())
        self.assertIsNone(stream.report())
        stream.contact(0, -1)
        # Owner acknowledges keyups before processing final SYN_REPORT.
        stream.owned = stream.conflicts = 0
        self.assertEqual(stream.report(), GestureIntent(True, stream.instance, 7))

    def test_replaced_dispatcher_instance_cancels_not_rebinds_intent(self):
        for through_arm in (False, True):
            stream = Stream()
            stream.active()
            stream.arm()
            stream.instance = "dispatcher-lifetime-b"
            if through_arm:
                self.assertFalse(stream.arm(False, 0))
            else:
                stream.event(ABS, 53, 42)
            self.assertIsNone(stream.release())
            stream.active()
            self.assertTrue(stream.arm(False, 0))
            self.assertEqual(stream.release(), GestureIntent(False, stream.instance, 0))

    def test_malformed_intents_never_overwrite_first_intent(self):
        stream = Stream()
        stream.active()
        stream.arm()
        for args in ((1, stream.instance, 7), (True, None, 7), (True, "", 7),
                     (True, stream.instance, True), (True, stream.instance, -1),
                     (True, stream.instance, 1 << 64)):
            with self.subTest(args=args), self.assertRaises((TypeError, ValueError)):
                cast(Any, stream.gate).arm(*args)
        self.assertEqual(stream.release(), GestureIntent(True, stream.instance, 7))

    def test_closing_is_permanent_readonly_and_cancels_without_cleanup(self):
        stream = Stream()
        stream.active()
        stream.arm()
        with stream.lock:
            stream.gate.close_admission()
            stream.gate.close_admission()
            self.assertTrue(stream.gate.closing)
            self.assertIsNone(stream.gate.active_contacts)
            self.assertIs(stream.gate.requires_resynchronization, True)
            self.assertFalse(stream.arm())
            stream.idle()
            self.assertIs(stream.gate.requires_resynchronization, True)
            self.assertTrue(stream.gate.closing)
            self.assertIsNone(stream.gate.active_contacts)
            stream.gate.invalidate()
            self.assertIsNone(stream.release())
        with self.assertRaises(AttributeError):
            cast(Any, stream.gate).closing = False
        self.assertTrue(stream.gate.closing)

    def test_every_public_operation_participates_in_injected_lock(self):
        operations = [lambda s: s.gate.active_contacts, lambda s: s.gate.closing,
                      lambda s: s.gate.requires_resynchronization,
                      lambda s: s.gate.close_admission(), lambda s: s.gate.invalidate(),
                      lambda s: s.idle(), lambda s: s.arm(), lambda s: s.report()]
        for operation in operations:
            with self.subTest(operation=operation):
                stream = Stream()
                stream.active()
                started, done = Event(), Event()
                errors = []

                def run(started=started, done=done, operation=operation, stream=stream, errors=errors):
                    started.set()
                    try:
                        operation(stream)
                    except Exception as error:  # noqa: BLE001 - surface worker failures in the test thread.
                        errors.append(error)
                    finally:
                        done.set()

                with stream.lock:
                    thread = Thread(target=run)
                    thread.start()
                    self.assertTrue(started.wait(1))
                    blocked = not done.wait(0.02)
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertTrue(blocked, "operation bypassed injected owner RLock")
                self.assertEqual(errors, [])
                # Also usable while owner already holds that same reentrant lock.
                with stream.lock:
                    operation(stream)


class GestureAdmissionTests(unittest.TestCase):
    """Real shared runtime/admission, synthetic driver and acknowledged key sink."""

    def make(self, state=State.DISABLED):
        driver = Mode3MemoryDriver(state, False)
        stream = Stream(lock=driver.lock)
        stream.idle()

        def observe():
            return replace(driver.observe(), active_contacts=stream.gate.active_contacts)

        driver.hooks = replace(driver.hooks, observe=observe)
        driver.adapter = Mode3DriverAdapter(driver.hooks, mutation_lock=driver.lock)
        controller = Controller(driver.adapter, state, tapping_policy=TappingPolicy.DRIVER_MODE3)
        runtime = Dispatcher(controller)
        stream.instance = runtime.instance
        self.addCleanup(lambda: self.assertTrue(runtime.close(2), "fake-backed worker leaked"))
        return stream, driver, runtime

    def submit_once(self, runtime, intent):
        self.assertIsInstance(intent, GestureIntent)
        done = Event()
        results = []

        def callback(result):
            results.append(result)
            done.set()

        runtime.submit(intent.enabled, intent.instance, intent.generation, callback)
        self.assertTrue(done.wait(2))
        # close waits through callback completion; no test-owned worker remains.
        self.assertTrue(runtime.close(2))
        self.assertEqual(len(results), 1)
        return results[0]

    def test_stale_intent_is_submitted_unchanged_once_never_recomputed(self):
        stream, driver, runtime = self.make()
        stream.active()
        self.assertTrue(stream.arm(True, runtime.query().generation))
        runtime.reconcile_from_trusted_driver(State.DISABLED, 0)
        intent = stream.release()
        assert intent is not None
        self.assertEqual(intent.generation, 0)
        result = self.submit_once(runtime, intent)
        self.assertIs(result.outcome, Outcome.CONFLICT)
        self.assertEqual(driver.events, [])
        self.assertIsNone(stream.report())
        self.assertFalse(stream.arm())

    def test_adapter_rechecks_new_pending_contact_at_actual_admission(self):
        stream, driver, runtime = self.make()
        stream.active()
        stream.arm(True, runtime.query().generation)
        intent = stream.release()
        self.assertEqual(stream.gate.active_contacts, 0)
        # Contact arrives between gate output and actual dispatcher admission.
        with driver.lock:
            stream.contact(0, 8)
            self.assertIsNone(stream.gate.active_contacts)
        result = self.submit_once(runtime, intent)
        # Existing adapter treats unknown observations conservatively, not as
        # a known-state harmless refusal. Either way, it performs no mutation.
        self.assertIs(result.outcome, Outcome.UNCERTAIN)
        self.assertEqual(driver.events, ["observe"])
        self.assertFalse(driver.tapping)
        self.assertIsNone(stream.report())
        self.assertIsNone(stream.release())

    def test_key_ledger_requires_acknowledged_keyup_before_gate_output(self):
        stream, driver, runtime = self.make()

        class Sink:
            def send(self, changes):
                self.changes = changes

            def flush(self):
                return None

        sink = Sink()
        ledger = OwnedKeyLedger(sink, mutation_lock=driver.lock)
        stream.active()
        stream.arm(True, runtime.query().generation)
        ledger.emit((KeyChange(30, 1),))
        stream.owned = len(ledger.owned_keys)
        stream.contact(0, -1)
        # No all-up REPORT until the owned key release/flush is acknowledged.
        ledger.release_owned_keys()
        self.assertEqual(sink.changes, (KeyChange(30, 0),))
        stream.owned = len(ledger.owned_keys)
        intent = stream.report()
        result = self.submit_once(runtime, intent)
        self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertFalse(driver.tapping)  # Explicit MODE3 OFF-on policy.
        self.assertIs(driver.transport_state, State.ENABLED)
        self.assertIsNone(stream.report())

    def test_explicit_disable_uses_mode3_on_off_not_initial_preference_restore(self):
        stream, driver, runtime = self.make(State.ENABLED)
        stream.active()
        self.assertTrue(stream.arm(False, 0))
        result = self.submit_once(runtime, stream.release())
        self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(driver.tapping)  # Initially False, explicitly ON-off.
        self.assertIs(driver.transport_state, State.DISABLED)
        self.assertIsNone(stream.report())

    def test_unacknowledged_keyup_keeps_ledger_nonzero_and_drops_intent(self):
        stream = Stream()

        class Sink:
            fail_flush = False

            def send(self, changes):
                return None

            def flush(self):
                if self.fail_flush:
                    raise OSError("keyup flush unacknowledged")

        sink = Sink()
        ledger = OwnedKeyLedger(sink, mutation_lock=stream.lock)
        ledger.emit((KeyChange(30, 1),))
        stream.active()
        stream.arm()
        sink.fail_flush = True
        with self.assertRaises(OSError):
            ledger.release_owned_keys()
        self.assertEqual(ledger.owned_keys, frozenset({30}))
        stream.owned = len(ledger.owned_keys)
        self.assertIsNone(stream.release())
        # Owner recovery later cannot resurrect the dropped gesture.
        sink.fail_flush = False
        ledger.release_owned_keys()
        stream.owned = len(ledger.owned_keys)
        self.assertIsNone(stream.report())
        self.assertFalse(stream.arm())

    def test_active_or_dirty_contacts_block_adapter_using_same_lock(self):
        stream, driver, _ = self.make()
        for dirty in (False, True):
            stream.active()
            if dirty:
                stream.event(ABS, 53, 1)
            with driver.lock, self.assertRaises(AdapterRefused):
                driver.adapter.preflight(True)
        self.assertEqual(driver.events, ["observe", "observe"])

    def test_refused_and_busy_outputs_are_consumed_without_backlog(self):
        # Refusal: false profile, despite a ready all-up contact boundary.
        stream, driver, runtime = self.make()
        stream.active()
        stream.arm(True, 0)
        driver.observation = replace(driver.observation, mode3_profile_ready=False)
        result = self.submit_once(runtime, stream.release())
        self.assertIs(result.outcome, Outcome.REFUSED)
        self.assertIsNone(stream.report())
        # Busy: reserve a real Dispatcher slot, holding a fake controller entry.
        stream, driver, runtime = self.make()
        stream.active()
        stream.arm(True, 0)
        intent = stream.release()
        assert intent is not None
        entered, release = Event(), Event()
        original = runtime._controller.set_enabled

        def delayed(enabled, generation):
            entered.set()
            if not release.wait(2):
                raise TimeoutError("test did not release controller")
            return original(enabled, generation)

        with mock.patch.object(runtime._controller, "set_enabled", side_effect=delayed):
            try:
                runtime.submit(True, runtime.instance, 0, lambda result: None)
                self.assertTrue(entered.wait(1))
                results = []
                runtime.submit(intent.enabled, intent.instance, intent.generation, results.append)
                self.assertEqual(len(results), 1)
                self.assertIs(results[0].outcome, Outcome.BUSY)
                self.assertIsNone(stream.report())
                self.assertFalse(stream.arm())
            finally:
                release.set()
                self.assertTrue(runtime.close(2))


if __name__ == "__main__":
    unittest.main()
