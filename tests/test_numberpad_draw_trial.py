"""One opaque device, fake evdev calls and an in-memory service owner only."""
import errno
import struct
import time
import unittest
from dataclasses import replace

from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import State
from integrations.numberpad.draw_trial import (Baseline, EvdevCandidate, TrialHandoff, EVIOCGRAB,
                                                OPERATIONS, OUTPUTS, TrialScope, OwnerRevision, PointerReply)
from integrations.numberpad.linux_contacts import (EVIOCGABS_SLOT_REQUEST, EVIOCGKEY_REQUEST,
                                                  eviocgmtslots_request)
from integrations.numberpad.source_identity import DeviceIdentity

DEVICE = DeviceIdentity('/dev/input/event3', '/sys/devices/platform/touchpad',
                        'ASUE140F:00 04F3:31F7 Touchpad', 24, 0x04f3, 0x31f7, 102, 13, 3)


class OutputLab:
    """Separate in-memory output sinks, not inferred from acquisition state."""
    def __init__(self):
        self.counts = dict.fromkeys(OUTPUTS, 0)
        self.fault = None

    def emit(self, channel):
        if self.fault != channel:
            self.counts[channel] += 1

    def sample(self, challenge, *, probe):
        if self.fault == 'offline' or (not probe and self.fault == 'blind'):
            raise OSError('observer lost')
        if probe:
            for channel in OUTPUTS:
                self.emit(channel)
        return (object() if self.fault == 'stale' else challenge,
                'other' if self.fault == 'replaced' else 'lifetime', tuple(self.counts.values()))


class Lab:
    def __init__(self):
        self.runtime = OwnerRevision('original', 7)
        self.outputs = OutputLab()
        self.drift = {}
        self.handle = object()
        self.device = DEVICE
        self.service = True
        self.exited = True
        self.actions = []
        self.held = False
        self.verified = True
        self.epoch = 0
        self.zero = self.contact = -1
        self.leaks = 0
        self.button = False
        self.slot = 1
        self.fault = None
        self.pending = []

    def inject(self, events):
        for event in events:
            kind, code, value = event
            self.epoch += 1
            self.leaks += int(not self.held)
            if (kind, code) == (3, 47):
                self.slot = value
            elif (kind, code) == (3, 57):
                if self.slot == 0:
                    self.zero = value
                else:
                    self.contact = value
            elif (kind, code) == (1, 272):
                self.button = bool(value)
            self.pending.append(tuple(event))

    def quiescent(self):
        return self.exited

    def baseline(self):
        baseline = Baseline(self.device, 'session', 'driver', self.service, True, True,
                            'operator', 'mock-unit', 'no', 'source-id', 'config-id', True,
                            int(self.service), 'lifetime')
        return replace(baseline, **self.drift)

    def handoff(self, pad, clock=time.monotonic, **options):
        scope = TrialScope(self.baseline(), self.runtime, 'fixture', OPERATIONS, clock() + 60)
        return TrialHandoff(self, pad, clock=clock, scope=scope, build='fixture',
                            outputs=self.outputs, **options)

    def owner(self):
        if self.fault == 'boolean-generation' and self.service:
            return OwnerRevision('new', False)
        if self.fault == 'late-replacement' and self.outputs.counts['motion'] == 2:
            return OwnerRevision('replacement', 0)
        return self.runtime

    def relinquish(self, baseline, original):
        if original != self.runtime or baseline != self.baseline():
            return False
        self.runtime = None
        self.actions.append('stop')
        self.service = False
        if self.fault == 'partial':
            raise OSError('lost handoff acknowledgement')
        return self.fault != 'unconfirmed'

    def restore(self, baseline, challenge=None):
        assert not self.held
        self.actions.append('restart')
        if self.fault != 'rollback':
            self.service = True
        if self.fault == 'missing':
            return None
        self.runtime = OwnerRevision('original' if self.fault == 'same-instance' else 'new', 0)
        return PointerReply(
            object() if self.fault == 'stale' else challenge,
            OwnerRevision('other' if self.fault == 'wrong-instance' else self.runtime.instance,
                          -1 if self.fault == 'invalid-generation' else 0),
            self.device, 'other' if self.fault == 'wrong-lifetime' else baseline.lifetime,
            'other' if self.fault == 'wrong-session' else baseline.session,
            'Pointer', self.fault == 'busy')

    def open(self, device):
        assert not self.service and device == self.device
        self.actions.append('open')
        return self.handle

    def close(self, handle):
        assert handle is self.handle and not self.held
        self.actions.append('close')

    def identity(self, handle):
        assert handle is self.handle
        return self.device, 'lifetime', 2, True

    def evidence(self, handle):
        assert handle is self.handle
        return self.epoch, not self.pending, self.verified, self.held

    def read(self, handle):
        assert handle is self.handle
        if self.fault == 'read':
            raise OSError('read failed')
        if not self.pending:
            raise BlockingIOError
        self.epoch += 1
        return self.pending.pop(0)

    def ioctl(self, handle, request, arg, mutate=False):
        assert handle is self.handle
        if request == EVIOCGRAB:
            self.actions.append(('grab', arg))
            if arg and self.fault == 'busy':
                raise OSError(errno.EBUSY, 'busy')
            if not arg and self.fault == 'release':
                raise OSError('uncertain release')
            self.held = bool(arg)
            if arg and self.fault == 'uncertain':
                raise OSError('uncertain grab')
            if arg and self.fault == 'transient':
                self.epoch += 2
            if arg and self.fault == 'race':
                self.pending.append((3, 57, 8))
                self.contact = 8
            if arg and self.fault == 'unverified':
                self.verified = False
        elif request == eviocgmtslots_request(2):
            struct.pack_into('@3i', arg, 0, 57, self.zero, self.contact)
        elif request == EVIOCGABS_SLOT_REQUEST:
            struct.pack_into('@6i', arg, 0, self.slot, 0, 1, 0, 0, 0)
        elif request == EVIOCGKEY_REQUEST:
            if max(self.zero, self.contact) >= 0:
                arg[330 // 8] |= 1 << (330 % 8)
            if self.button:
                arg[272 // 8] |= 1
        else:
            raise AssertionError('unexpected ioctl')
        return len(arg) if request == EVIOCGKEY_REQUEST else 0


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.lab = Lab()
        self.now = 1.0
        self.pad = EvdevCandidate(self.lab, DEVICE, 'lifetime', 2, True)
        self.trial = self.lab.handoff(self.pad, clock=lambda: self.now)

    def start(self):
        generation = self.trial.start()
        self.assertTrue(self.trial.guardian.ack(generation))
        return generation

    def test_abort_drain_then_restore_in_order_once(self):
        self.assertEqual(EVIOCGRAB, 0x40044590)
        generation = self.start()
        self.lab.contact = 8
        self.lab.pending.extend([(3, 57, 8), (0, 0, 0)])
        self.assertEqual(self.trial.poll(), (generation, (3, 57, 8)))
        self.trial.poll()
        self.trial.abort()
        self.assertEqual(self.trial.guardian.state, State.QUARANTINE)
        self.lab.contact = -1
        self.lab.button = True
        self.lab.pending.extend([(3, 57, -1), (0, 0, 0)])
        self.assertIsNone(self.trial.poll())
        self.assertIsNone(self.trial.poll())
        self.assertTrue(self.lab.held)
        self.lab.button = False
        self.trial.poll()
        self.trial.abort()
        self.assertTrue(self.trial.restored)
        self.assertEqual(self.lab.actions, ['stop', 'open', ('grab', 1), ('grab', 0), 'close', 'restart'])
        with self.assertRaises(SliceRefused):
            self.trial.start()

    def test_release_waits_for_supervisor(self):
        self.lab.exited = False
        self.start()
        self.trial.abort()
        self.trial.poll()
        self.assertFalse(self.lab.service)
        self.assertEqual(self.lab.actions.count('close'), 1)
        self.lab.exited = True
        self.trial.poll()
        self.assertTrue(self.trial.restored)

    def test_late_quiescence_cannot_authorize_restart(self):
        self.lab.exited = False
        self.start()
        self.trial.abort()
        self.now += 6
        self.lab.exited = True
        self.trial.poll()
        self.assertTrue(self.trial.unknown)
        self.assertNotIn('restart', self.lab.actions)

    def test_output_leak_cancels_before_forwarding_and_drains(self):
        for channel in ('motion', 'click', 'gesture', 'numeric', 'activation'):
            with self.subTest(channel=channel):
                self.setUp()
                self.start()
                self.lab.inject([(3, 57, 8), (0, 0, 0)])
                self.lab.outputs.emit(channel)
                self.assertIsNone(self.trial.poll())
                self.assertTrue(self.trial.suppression_failed)
                self.assertEqual(self.trial.guardian.state, State.QUARANTINE)
                self.assertTrue(self.lab.held)
                self.lab.inject([(3, 57, -1), (0, 0, 0)])
                for _ in range(len(self.lab.pending)):
                    self.assertIsNone(self.trial.poll())
                self.assertTrue(self.trial.restored)
                self.assertTrue(self.trial.suppression_failed)

    def test_scope_and_identity_required_before_first_action(self):
        scope = self.trial.scope
        for invalid in (None, replace(scope, expires=0), replace(scope, expires=3),
                        replace(scope, expires=float('nan')), replace(scope, build='other'),
                        replace(scope, operations=OPERATIONS | {'install'}),
                        replace(scope, operations=OPERATIONS - {'mock-return'})):
            with self.subTest(scope=invalid):
                self.setUp()
                self.trial.scope = invalid
                with self.assertRaises(SliceRefused):
                    self.trial.start()
                self.assertFalse(self.lab.actions)
        for field in ('principal', 'session', 'driver', 'unit', 'restart_policy', 'source',
                      'configuration', 'lifetime', 'owners', 'enabled'):
            with self.subTest(field=field):
                self.setUp()
                self.lab.drift[field] = 'different'
                with self.assertRaises(SliceRefused):
                    self.trial.start()
                self.assertFalse(self.lab.actions)

    def test_observer_controls_required_before_stop_and_after_return(self):
        for fault in (*OUTPUTS, 'stale', 'offline', 'replaced'):
            with self.subTest(fault=fault):
                self.setUp()
                self.lab.outputs.fault = fault
                with self.assertRaises(SliceRefused):
                    self.trial.start()
                self.assertFalse(self.lab.actions)
                self.setUp()
                self.start()
                self.lab.exited = False
                self.trial.abort()
                self.lab.outputs.fault = fault
                self.lab.exited = True
                self.trial.poll()
                self.assertTrue(self.trial.unknown)
                self.assertFalse(self.trial.restored)
                self.trial.poll()
                self.assertEqual(self.lab.actions.count('restart'), 1)

    def test_observer_loss_fences_generation_even_without_new_input(self):
        for fault in ('offline', 'stale', 'replaced'):
            with self.subTest(fault=fault):
                self.setUp()
                generation = self.start()
                self.lab.inject([(3, 57, 8), (0, 0, 0)])
                self.trial.poll()
                self.trial.poll()
                self.lab.outputs.fault = fault
                self.trial.poll()
                self.assertTrue(self.trial.suppression_failed)
                self.assertTrue(self.lab.held)
                self.assertFalse(self.trial.guardian.ack(generation))
                self.assertEqual(self.trial.guardian.state, State.QUARANTINE)

    def test_unconfirmed_stop_and_external_drift_forbid_restart(self):
        self.lab.fault = 'unconfirmed'
        with self.assertRaises(SliceRefused):
            self.trial.start()
        self.assertEqual(self.lab.actions, ['stop'])
        for field, value in (('configuration', 'changed'), ('owners', 1), ('enabled', False),
                             ('source', 'changed'), ('restart_policy', 'always')):
            with self.subTest(field=field):
                self.setUp()
                self.lab.exited = False
                self.start()
                self.trial.abort()
                self.lab.drift[field] = value
                self.lab.exited = True
                self.trial.poll()
                self.assertTrue(self.trial.unknown)
                self.assertNotIn('restart', self.lab.actions)

    def test_grant_cannot_outlive_trial_even_without_poll(self):
        generation = self.start()
        guardian = self.trial.guardian
        for step in range(1, 120):
            self.now = 1 + step / 4
            self.assertTrue(guardian.ack(generation))
        self.assertEqual(guardian.grant_deadline_ns(generation), 31_000_000_000)
        self.now = 31.0
        self.assertFalse(guardian.ack(generation))
        with self.assertRaises(SliceRefused):
            guardian.grant_deadline_ns(generation)
        self.assertEqual(guardian.state, State.QUARANTINE)

    def test_slow_final_baseline_cannot_confirm_return(self):
        self.start()
        baseline = self.lab.baseline

        def delayed():
            result = baseline()
            if self.lab.outputs.counts['motion'] == 2:
                self.now += 5
            return result

        self.lab.baseline = delayed
        self.trial.abort()
        self.assertTrue(self.trial.unknown)
        self.assertFalse(self.trial.restored)
        self.assertEqual(self.lab.actions.count('restart'), 1)

    def test_return_must_identify_a_new_idle_owner(self):
        for fault in ('same-instance', 'wrong-instance', 'wrong-session', 'wrong-lifetime',
                      'busy', 'invalid-generation', 'boolean-generation', 'late-replacement'):
            with self.subTest(fault=fault):
                self.setUp()
                self.start()
                self.lab.fault = fault
                self.trial.abort()
                self.trial.poll()
                self.assertTrue(self.trial.unknown)
                self.assertFalse(self.trial.restored)
                self.assertEqual(self.lab.actions.count('restart'), 1)

    def test_original_revision_and_stopped_owner_must_match(self):
        for owner in (None, OwnerRevision('replacement', 7), OwnerRevision('original', 8)):
            with self.subTest(owner=owner):
                self.setUp()
                self.lab.runtime = owner
                with self.assertRaises(SliceRefused):
                    self.trial.start()
                self.assertFalse(self.lab.actions)
        self.setUp()
        self.start()
        self.lab.runtime = OwnerRevision('competing', 0)
        self.trial.abort()
        self.assertTrue(self.trial.unknown)
        self.assertNotIn('restart', self.lab.actions)

    def test_boolean_generation_cannot_match_zero_before_handoff(self):
        self.trial.scope = replace(self.trial.scope, original=OwnerRevision('original', 0))
        self.lab.runtime = OwnerRevision('original', False)
        with self.assertRaises(SliceRefused):
            self.trial.start()
        self.assertFalse(self.lab.actions)

    def test_bad_preflight_never_relinquishes(self):
        self.lab.device = replace(DEVICE, name='sibling mouse')
        with self.assertRaises(SliceRefused):
            self.trial.start()
        self.assertFalse(self.lab.actions)

    def test_unknown_grab_or_handoff_never_restarts(self):
        for fault in ('partial', 'uncertain', 'unverified', 'busy'):
            with self.subTest(fault=fault):
                self.setUp()
                self.lab.fault = fault
                with self.assertRaises(SliceRefused):
                    self.trial.start()
                self.trial.abort()
                self.assertTrue(self.trial.unknown)
                self.assertNotIn('restart', self.lab.actions)

    def test_input_during_grab_is_quarantined(self):
        self.lab.fault = 'race'
        with self.assertRaises(SliceRefused):
            self.trial.start()
        self.assertTrue(self.lab.held)
        self.assertIsNone(self.trial.poll())
        self.lab.contact = -1
        self.lab.pending.extend([(3, 57, -1), (0, 0, 0)])
        self.trial.poll()
        self.trial.poll()
        self.assertTrue(self.trial.restored)

    def test_identity_change_or_failed_rollback_is_terminal(self):
        for fault in ('identity', 'release', 'rollback'):
            with self.subTest(fault=fault):
                self.setUp()
                self.start()
                self.lab.fault = fault
                if fault == 'identity':
                    self.lab.device = replace(DEVICE, sysfs_inode=103)
                self.trial.abort()
                before = self.lab.actions.copy()
                self.trial.abort()
                self.assertEqual(self.lab.actions, before)
                self.assertTrue(self.trial.unknown)
                self.assertFalse(self.trial.restored)
                self.assertEqual(before.count('restart'), int(fault == 'rollback'))

    def test_drop_waits_for_report_and_fresh_readback(self):
        self.start()
        self.lab.pending.extend([(0, 3, 0), (3, 47, 0)])
        self.trial.poll()
        self.trial.poll()
        self.assertTrue(self.lab.held)
        self.lab.slot = 0
        self.lab.pending.append((0, 0, 0))
        self.trial.poll()
        self.assertTrue(self.trial.restored)
        self.assertEqual(self.trial.guardian.boundary_slot, 0)

    def test_terminal_failure_immediately_fences_generation(self):
        for fault in ('read', 'restart'):
            with self.subTest(fault=fault):
                self.setUp()
                generation = self.start()
                self.lab.fault = fault
                self.lab.service = fault == 'restart'
                self.trial.poll()
                self.assertTrue(self.trial.unknown)
                self.assertFalse(self.trial.guardian.ack(generation))
                self.assertEqual(self.trial.guardian.state, State.UNKNOWN)
                self.assertNotIn('restart', self.lab.actions)

    def test_baseline_without_fresh_pointer_ack_is_not_restored(self):
        for fault in ('missing', 'stale'):
            with self.subTest(fault=fault):
                self.setUp()
                self.start()
                self.lab.fault = fault
                self.trial.abort()
                self.assertEqual(self.lab.baseline(), self.trial.before)
                self.assertTrue(self.trial.unknown)
                self.assertFalse(self.trial.restored)
                self.assertEqual(self.lab.actions.count('restart'), 1)

    def test_transient_contact_even_if_all_up_after_acquisition(self):
        self.lab.fault = 'transient'
        with self.assertRaises(SliceRefused):
            self.trial.start()
        self.assertEqual(self.trial.guardian.state, State.QUARANTINE)
        self.trial.poll()
        self.assertTrue(self.trial.restored)

    def test_input_between_acquisition_and_activation_fences_grant(self):
        generation = self.trial.start()
        self.lab.epoch += 2
        self.assertFalse(self.trial.guardian.ack(generation))
        self.assertEqual(self.trial.guardian.state, State.QUARANTINE)
        self.trial.poll()
        self.assertTrue(self.trial.restored)
