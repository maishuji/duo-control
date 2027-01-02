"""Synthetic device state and ownership failures; no Linux device descriptors."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import Guardian, SimulatedPad, State

REPORT = (0, 0, 0)
DOWN = (3, 57, 8)
UP = (3, 57, -1)


class GuardianTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.pad = SimulatedPad()
        self.g = Guardian(self.pad, clock=lambda: self.now)

    def start(self):
        generation = self.g.acquire()
        self.assertTrue(self.g.ack(generation))
        return generation

    def test_competing_grab_is_never_stolen_or_released(self):
        first = self.start()
        other = Guardian(self.pad, clock=lambda: self.now)
        with self.assertRaises(SliceRefused):
            other.acquire()
        other.revoke()
        other.tick()
        self.assertTrue(self.pad.grabbed)
        self.assertEqual(self.pad.releases, 0)
        self.assertTrue(self.g.ack(first))

    def test_dirty_frame_held_contact_and_key_refuse_entry(self):
        for fields in ([(3, 47, 0)], [DOWN, REPORT], [(1, 272, 1), REPORT]):
            with self.subTest(fields=fields):
                pad = SimulatedPad()
                g = Guardian(pad)
                for event in fields:
                    g.route(event)
                with self.assertRaises(SliceRefused):
                    g.acquire()
                self.assertFalse(pad.grabbed)

    def test_no_competing_output_during_draw_and_quarantine(self):
        self.g.route(REPORT)
        initial = self.pad.outputs.copy()
        self.assertTrue(all(initial.values()))
        generation = self.start()
        for event in (DOWN, (3, 53, 400), (3, 54, 350), REPORT, (1, 272, 1), REPORT):
            self.assertEqual(self.g.route(event), generation)
        self.g.revoke()
        for event in (UP, REPORT):
            self.assertIsNone(self.g.route(event))
        self.g.tick()
        self.assertEqual(self.g.state, State.QUARANTINE)
        self.assertTrue(self.pad.grabbed)
        self.g.route((1, 272, 0))
        self.g.tick()
        self.assertTrue(self.pad.grabbed)
        self.g.route(REPORT)
        self.g.tick()
        self.assertEqual(self.g.state, State.POINTER)
        self.assertEqual(self.pad.outputs, initial)
        self.assertEqual(self.pad.leaks, 0)
        self.assertEqual(self.pad.releases, 1)
        self.g.route(REPORT)
        self.assertNotEqual(self.pad.outputs, initial)

    def test_drop_requires_drain_and_new_authoritative_state(self):
        self.start()
        self.g.route(DOWN)
        self.g.route(REPORT)
        old = self.pad.snapshot()
        self.assertIsNone(self.g.route((0, 3, 0)))
        self.g.route(UP)
        self.g.tick()
        self.assertTrue(self.pad.grabbed)
        self.g.route(REPORT)
        self.pad.readback = False
        self.g.tick()
        self.assertEqual(self.g.state, State.QUARANTINE)
        self.pad.readback = True
        self.pad.contacts[1] = 77  # A missed event, not known from the discarded stream.
        self.g.tick()
        self.assertTrue(self.pad.grabbed)
        self.g.route(UP)
        self.g.route(REPORT)
        fresh = self.pad.snapshot
        self.pad.snapshot = lambda: replace(old, contacts=(-1, -1))
        self.g.tick()
        self.assertTrue(self.pad.grabbed)
        self.pad.snapshot = fresh
        self.g.tick()
        self.assertEqual(self.g.state, State.POINTER)

    def test_readback_ahead_of_the_lift_report_does_not_release(self):
        # Linux updates slot and key state before clients receive the report.
        for field, held, up in (('contacts', DOWN, UP), ('keys', (1, 272, 1), (1, 272, 0))):
            with self.subTest(field=field):
                self.setUp()
                self.start()
                for event in (held, REPORT):
                    self.g.route(event)
                self.g.revoke()
                setattr(self.pad, field, [-1, -1] if field == 'contacts' else set())
                self.g.tick()
                self.assertEqual(self.g.state, State.QUARANTINE)
                self.assertTrue(self.pad.grabbed)
                for event in (up, REPORT):
                    self.g.route(event)
                self.g.tick()
                self.assertEqual(self.g.state, State.POINTER)
                self.assertEqual(self.pad.leaks, 0)

    def test_expiry_at_boundary_and_stale_generation(self):
        first = self.start()
        self.now += self.g.LEASE_SECONDS
        self.assertFalse(self.g.ack(first))
        self.g.tick()
        second = self.g.acquire()
        self.assertNotEqual(first, second)
        self.assertFalse(self.g.ack(first))
        self.assertFalse(self.g.ack(True))
        self.assertTrue(self.g.ack(second))
        self.now -= 1
        self.g.tick()
        self.assertNotEqual(self.g.state, State.DRAW)

    def test_leaked_reference_and_device_replacement_are_unknown(self):
        for fault in ('duplicate', 'remove', 'replace_device'):
            with self.subTest(fault=fault):
                pad = SimulatedPad()
                g = Guardian(pad)
                self.assertTrue(g.ack(g.acquire()))
                getattr(pad, fault)()
                g.tick()
                self.assertEqual(g.state, State.UNKNOWN)
                self.assertEqual(pad.releases, 0)
                with self.assertRaises(SliceRefused):
                    g.acquire()

    def test_failed_or_unverified_release_is_not_retried(self):
        for failure in ('fail_release', 'fail_verification'):
            pad = SimulatedPad()
            g = Guardian(pad)
            self.assertTrue(g.ack(g.acquire()))
            setattr(pad, failure, True)
            g.revoke()
            g.tick()
            g.tick()
            self.assertEqual(g.state, State.UNKNOWN)
            self.assertEqual(pad.releases, 1)

    def test_only_an_attempted_release_is_reported_as_unverified(self):
        for method, unverified in (('snapshot', False), ('release', True)):
            with self.subTest(method):
                pad = SimulatedPad()
                g = Guardian(pad)
                self.assertTrue(g.ack(g.acquire()))
                g.revoke()
                with patch.object(pad, method, side_effect=OSError):
                    g.tick()
                g.tick()
                self.assertEqual((g.state, g.release_unverified, pad.releases),
                                 (State.UNKNOWN, unverified, 0))

    def test_guardian_loss_mid_contact_exposes_uncontained_input(self):
        generation = self.start()
        for event in (DOWN, REPORT):
            self.assertEqual(self.g.route(event), generation)
        self.assertFalse(self.pad.snapshot().idle)
        self.assertEqual(self.pad.leaks, 0)
        self.pad.close_reference()
        for event in ((3, 53, 420), UP, REPORT):
            self.pad.input(event, protected=True)
        self.assertTrue(self.pad.snapshot().idle)
        self.assertEqual(self.pad.leaks, 3)
        self.assertTrue(all(count == 3 for count in self.pad.outputs.values()))
        self.assertFalse(self.g.ack(generation))
        self.g.tick()
        self.assertEqual(self.g.state, State.UNKNOWN)
        self.assertEqual(self.pad.releases, 0)

    def test_last_reference_closure_is_not_verified_restoration(self):
        self.start()
        self.pad.duplicate()
        self.pad.close_reference()
        self.assertTrue(self.pad.grabbed)
        self.pad.close_reference()
        self.assertFalse(self.pad.grabbed)
        self.g.tick()
        self.assertEqual(self.g.state, State.UNKNOWN)
