"""Exercise the rewritten listener with synthetic devices and a manual owner clock."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import test_numberpad_controlled_driver as fixture
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.draw_owner import DrawOwner
from integrations.numberpad.dispatcher import MAX_GENERATION
from integrations.numberpad.controller import Outcome
from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings


class DrawingTests(unittest.TestCase):
    runtime = fixture.ControlledDriverTests.runtime
    acceptance_artifact = acceptance_transport = None

    def setUp(self):
        fixture.ControlledDriverTests.setUp(self)
        self.owner, self.ns, self.ui, self.bus, self.commands = self.runtime(enabled=False)
        self.draw = DrawOwner(self.owner)
        self.now = 10.0
        self.owner._clock = lambda: self.now
        self.ns['abs_mt_slot_numpad_key'] = fixture.SlotArray([None, None])

    def snapshot(self):
        b = self.owner
        return TypeBContactSnapshot(b.dispatcher.instance, b.selection.lifetime,
            b.selection.touchpad_device, (-1, -1), 1, None, self.now)

    def start(self):
        return self.draw.start_draw(self.snapshot(), suppressed=True)

    def feed(self, *events):
        for fields in events:
            with self.owner.event(fixture.event(*fields)) as legacy:
                self.assertFalse(legacy)

    def test_listener_bypasses_legacy_and_delivers_only_complete_frames(self):
        b = self.owner
        token = self.start()
        def events():
            for fields in [(3, 57, 8), (3, 53, 12), (3, 54, 35)]:
                yield fixture.event(*fields)
            self.assertEqual(self.draw.take_frames(token), ())
            yield fixture.event(0, 0, 0)
            yield fixture.event(3, 57, -1)
            yield fixture.event(0, 0, 0)
            self.assertEqual(self.draw.take_frames(token), (
                ((47, 1), (57, 8), (53, 12), (54, 35)), ((57, -1),)))
        fixture.ControlledDriverTests.run_stream(self, b, self.ns, events())
        self.assertTrue(self.draw.recovering)
        self.assertEqual(self.ns['last_event_time'], 0)
        self.assertFalse(self.commands or self.bus.events)

    def test_entry_checks_owner_and_snapshot(self):
        b = self.owner
        for snapshot in (replace(self.snapshot(), lifetime='other'),
                         replace(self.snapshot(), tracking_ids=(1, -1)),
                         replace(self.snapshot(), captured_at=0)):
            with self.assertRaises(SliceRefused):
                self.draw.start_draw(snapshot, suppressed=True)
        with self.assertRaises(SliceRefused):
            self.draw.start_draw(self.snapshot(), suppressed=False)
        with b.event(fixture.event(3, 47, 0)):
            pass
        with self.assertRaises(SliceRefused):
            self.start()

    def test_loss_quarantines_until_fresh_drained_restoration(self):
        b = self.owner
        token = self.start()
        self.feed((3, 57, 2), (0, 3, 0), (0, 0, 0))
        self.assertTrue(self.draw.recovering)
        stale = self.snapshot()
        self.now += 1
        self.feed((3, 57, -1), (0, 0, 0))
        self.now += 0.1
        for snap, drained, restored in [(stale, True, True), (self.snapshot(), False, True),
                (self.snapshot(), True, False),
                (replace(self.snapshot(), tracking_ids=(-1, 7)), True, True)]:
            with self.assertRaises(SliceRefused):
                self.draw.restore_pointer(token, snap, drained=drained, restored=restored)
        self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
        self.assertEqual(self.ns['abs_mt_slot_value'], 1)
        with b.event(fixture.event(0, 0, 0)) as legacy:
            self.assertTrue(legacy)
        self.now += 0.1
        new = self.start()
        self.assertIsNot(new, token)
        with self.assertRaises(SliceRefused):
            self.draw.stop_draw(token)
        self.assertFalse(self.draw.recovering)

    def test_numeric_requests_cannot_cross_draw_or_recovery(self):
        owner = self.owner
        instance = owner.dispatcher.instance
        before = owner.dispatcher.query().generation
        token = self.start()
        during = owner.dispatcher.query().generation
        for recovering in (False, True):
            if recovering:
                self.draw.stop_draw(token)
            result = owner.submit(True, instance, during, lambda _: None)
            self.assertIs(result.outcome, Outcome.BUSY)
        self.now += 0.1
        self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
        after = owner.dispatcher.query().generation
        self.assertEqual(owner.dispatcher.instance, instance)
        self.assertLess(before, during)
        self.assertLess(during, after)
        for stale in (before, during):
            result = owner.submit(True, instance, stale, lambda _: None)
            self.assertIs(result.outcome, Outcome.CONFLICT)
        self.assertFalse(self.commands or self.bus.events)

    def test_draw_reserves_revision_capacity_and_failed_return_stays_blocked(self):
        owner = self.owner
        before = owner.dispatcher.query()
        for field in ('_configuration_revision', '_runtime_revision'):
            with patch.object(owner, field, MAX_GENERATION - 1):
                with self.assertRaises(SliceRefused):
                    self.start()
                self.assertEqual(owner.dispatcher.query(), before)
        owner._runtime_revision = MAX_GENERATION - 2
        token = self.start()
        self.assertEqual(owner._runtime_revision, MAX_GENERATION - 1)
        self.draw.stop_draw(token)
        self.now += 0.1
        with patch.object(owner.dispatcher, 'reconcile_from_trusted_driver') as reconcile:
            reconcile.return_value.outcome = Outcome.REFUSED
            with self.assertRaises(SliceRefused):
                self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
        self.assertTrue(self.draw.recovering)
        self.assertFalse(self.commands or self.bus.events)

    def test_preference_read_cannot_cross_same_owner_draw_cycle(self):
        owner = self.owner
        original = DriverConfiguration()
        owner.apply_configuration(original, expected_revision=0)
        owner.resynchronize((-1, -1), current_slot=1)
        before = owner.configuration_revision
        token = self.start()
        during = owner.configuration_revision
        self.draw.stop_draw(token)
        self.now += 0.1
        self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
        for revision in (before, during):
            with self.assertRaises(SliceRefused):
                owner.apply_configuration(replace(original, idle_enabled=True),
                                          expected_revision=revision)
        self.assertEqual(owner.configuration, original)
        self.assertFalse(self.commands or self.bus.events)

    def test_numlock_observation_cannot_cross_same_owner_draw_cycle(self):
        owner = self.owner
        owner.apply_configuration(DriverConfiguration(sys_numlock_enables_numpad=True),
                                  expected_revision=0)
        owner.resynchronize((-1, -1), current_slot=1)
        reads = []

        def read(epoch, *, timeout):
            captured = self.now
            token = self.start()
            self.draw.stop_draw(token)
            self.now += 0.1
            self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
            reads.append(epoch)
            return SourceReadings(Reading.ON, Reading.ON, captured, conflicting_keys_down=0)

        producer = owner.bind_observations(read, interval=60, read_timeout=1)
        self.addCleanup(producer.stop, 2)
        producer.run_once()
        self.assertEqual(len(reads), 1)
        self.assertIsNone(owner.observe().system_numlock)
        self.assertFalse(owner.dispatcher.query().busy or self.commands or self.bus.events)

    def test_silent_client_and_competing_producers(self):
        b = self.owner
        token = self.start()
        with self.assertRaises(SliceRefused):
            b.resynchronize((-1, -1), current_slot=0)
        with self.assertRaises(SliceRefused):
            b.increase_brightness()
        self.now += 10
        self.draw.watchdog()
        self.assertTrue(self.draw.recovering)
        with self.assertRaises(SliceRefused):
            self.draw.renew(token)
        self.feed((3, 57, 2))
        self.assertFalse(self.commands or self.bus.events)

    def test_suppression_loss_revokes_queued_frames(self):
        token = self.start()
        self.feed((3, 57, 8), (3, 53, 12), (3, 54, 35), (0, 0, 0))
        self.draw.suppression_lost()
        self.assertTrue(self.draw.recovering)
        with self.assertRaises(SliceRefused):
            self.draw.take_frames(token)
        with self.assertRaises(SliceRefused):
            self.draw.renew(token)

    def test_equal_timestamp_before_partial_stop_cannot_restore(self):
        token = self.start()
        old = self.snapshot()
        self.feed((3, 57, 6), (3, 53, 10))
        self.draw.stop_draw(token)
        with self.assertRaises(SliceRefused):
            self.draw.restore_pointer(token, old, drained=True, restored=True)
        self.assertTrue(self.draw.recovering)

    def test_retired_monitor_revokes_renewal_without_events(self):
        b = self.owner
        token = self.start()
        with patch.object(b, '_lifetime_monitor', fixture.SimpleNamespace(retired=True)):
            with self.assertRaises(SliceRefused):
                self.draw.renew(token)
            with self.assertRaises(SliceRefused):
                self.draw.take_frames(token)
        self.assertTrue(self.draw.recovering)

    def test_incomplete_or_replaced_contact_never_reaches_client(self):
        for fields in [((3, 53, 7),), ((3, 57, 5), (3, 53, 2)),
                       ((3, 57, 1), (3, 57, 2), (3, 53, 2), (3, 54, 3)),
                       ((3, 57, 1), (3, 47, 0), (3, 57, 2)),
                       ((3, 57, 1), (3, 47, 0), (3, 53, 2), (3, 54, 3))]:
            with self.subTest(fields=fields):
                token = self.start()
                self.feed(*fields, (0, 0, 0))
                self.assertTrue(self.draw.recovering)
                with self.assertRaises(SliceRefused):
                    self.draw.take_frames(token)
                self.now += 0.1
                self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)

    def test_slow_consumer_and_unterminated_frame_are_bounded(self):
        for fields, bound in [((0, 0, 0), self.draw.MAX_FRAMES), ((3, 47, 1), self.draw.MAX_FIELDS)]:
            token = self.start()
            self.feed(*([fields] * (bound + 1)))
            self.assertTrue(self.draw.recovering)
            with self.assertRaises(SliceRefused):
                self.draw.take_frames(token)
            self.now += 0.1
            self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)

    def test_malformed_envelope_interrupts_capture(self):
        self.start()
        with self.assertRaises(SliceRefused):
            self.feed((3, 53, True))
        self.assertTrue(self.draw.recovering)

    def test_client_disappears_mid_stroke_owner_recovers_without_client(self):
        b = self.owner
        token = self.start()
        self.feed((3, 57, 14), (3, 53, 400), (3, 54, 300), (0, 0, 0))
        self.assertTrue(self.draw.take_frames(token))
        self.feed((3, 53, 500), (0, 0, 0))
        # No client stop, heartbeat, or further input is needed for expiry.
        self.now += self.draw.LEASE_SECONDS
        self.draw.watchdog()
        self.assertTrue(self.draw.recovering)
        self.now += 0.1
        held = replace(self.snapshot(), tracking_ids=(-1, 14))
        with self.assertRaises(SliceRefused):
            self.draw.restore_pointer(token, held, drained=True, restored=True)
        self.feed((3, 54, 410), (0, 0, 0), (3, 57, -1), (0, 0, 0))
        self.assertTrue(self.draw.recovering)
        self.now += 0.1
        self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
        self.assertFalse(self.draw.recovering)
        self.assertEqual(b.contacts.active_contacts, 0)
        with b.event(fixture.event(0, 0, 0)) as legacy:
            self.assertTrue(legacy)
        self.now += 0.1
        new = self.start()
        with self.assertRaises(SliceRefused):
            self.draw.take_frames(token)
        self.assertEqual(self.draw.take_frames(new), ())
        self.assertFalse(self.commands or self.bus.events)

    def test_client_heartbeat_cannot_extend_guardian_authority(self):
        token = self.draw.start_draw(self.snapshot(), suppressed=True,
                                      grant=(7, 10_500_000_000))
        self.now += 0.1
        self.draw.renew(token)
        self.assertEqual(self.draw.deadline_ns(token), 10_500_000_000)
        self.draw.extend_grant(token, 7, 10_600_000_000)
        self.assertEqual(self.draw.deadline_ns(token), 10_600_000_000)
        self.now = 10.6
        with self.assertRaises(SliceRefused):
            self.draw.extend_grant(token, 7, 11_100_000_000)
        self.assertTrue(self.draw.recovering)
        with self.assertRaises(SliceRefused):
            self.draw.take_frames(token)

    def test_wrong_generation_or_nonadvancing_grant_revokes(self):
        for initial, generation, offset in ((7, 9, 500_000_000), (8, 8, 400_000_000),
                                            (9, 9, 999_000_000)):
            with self.subTest(generation=generation, offset=offset):
                now = int(self.now * 1_000_000_000)
                token = self.draw.start_draw(self.snapshot(), suppressed=True,
                                              grant=(initial, now + 400_000_000))
                with self.assertRaises(SliceRefused):
                    self.draw.extend_grant(token, generation, now + offset)
                self.assertTrue(self.draw.recovering)
                self.now += 1
                self.draw.restore_pointer(token, self.snapshot(), drained=True, restored=True)
