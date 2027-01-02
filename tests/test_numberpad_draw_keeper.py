"""Guardian-loss containment with real processes and a real kernel lock.

No input device is opened. flock() stands in for EVIOCGRAB because both belong
to the open file description and end when its last reference closes.
"""
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import Guardian, PadSnapshot, SimulatedPad, State
from integrations.numberpad.draw_keeper import Keeper, KeeperState
from integrations.numberpad.draw_trial import EVIOCGRAB
from test_numberpad_draw_trial import Lab

DOWN = [(3, 57, 8), (3, 53, 12), (3, 54, 35), (0, 0, 0)]
MOVE = (3, 53, 420)
LIFT = (3, 57, -1)
REPORT = (0, 0, 0)
DROPPED = (0, 3, 0)


def send(sock, message):
    sock.send(json.dumps(message).encode())


def receive(sock):
    data = sock.recv(4096)
    if not data:
        raise EOFError
    return json.loads(data)


def wait_until(probe, expected, timeout=2):
    deadline = time.monotonic() + timeout
    while (actual := probe()) != expected and time.monotonic() < deadline:
        time.sleep(0.01)
    return actual


class Device:
    """The fake kernel: device state, one client queue and one rival consumer.

    State lives in the node file, so the device outlives any process using it.
    """

    def __init__(self, rival, writer):
        self.rival = rival
        self.writer = writer

    @classmethod
    def create(cls, path):
        node = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        rival = os.open(path, os.O_RDWR)  # A separate description, like another client.
        writer, queue = socket.socketpair(type=socket.SOCK_SEQPACKET)
        device = cls(rival, writer)
        device.node, device.queue = node, queue
        device.publish(dict(revision=0, slot=1, contacts=[-1, -1], leaks=0))
        return device

    @staticmethod
    def load(fd):
        return json.loads(os.pread(fd, 256, 0))

    @property
    def state(self):
        return self.load(self.rival)

    @property
    def leaks(self):
        return self.state['leaks']

    def publish(self, state):
        os.pwrite(self.rival, json.dumps(state).ljust(256).encode(), 0)

    @property
    def grabbed(self):
        try:
            fcntl.flock(self.rival, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(self.rival, fcntl.LOCK_UN)
        return False

    def emit(self, *events):
        for event in events:
            kind, code, value = event
            state = self.state
            state['revision'] += 1
            if (kind, code) == (3, 47):
                state['slot'] = value
            elif (kind, code) == (3, 57):
                state['contacts'][state['slot']] = value
            state['leaks'] += not self.grabbed
            self.publish(state)
            try:
                send(self.writer, event)
            except (BrokenPipeError, ConnectionResetError):
                pass  # No client is left.

    def hand_over(self):
        """Drop the launcher's copies, or they would hide a lost grab."""
        os.close(self.node)
        self.queue.close()

    def close(self):
        os.close(self.rival)
        self.writer.close()


class SharedPad:
    """One process's view of the inherited client. It never reopens the node."""

    present = True
    lifetime = 1

    def __init__(self, node, queue):
        self.node = node
        self.queue = queue
        self.grabbed = False
        self.drained = True
        self.generation = self.reads = 0

    def read(self):
        self.reads += 1
        return tuple(receive(self.queue))

    @property
    def slot(self):
        return self.snapshot().slot

    def snapshot(self):
        state = Device.load(self.node)
        return PadSnapshot(self.lifetime, state['revision'], state['slot'],
                           tuple(state['contacts']), frozenset(), self.drained and self.empty())

    def current(self, evidence):
        return self.snapshot() == evidence

    def empty(self):
        return not select.select([self.queue], [], [], 0)[0]

    def owns(self, _client):
        return self.grabbed

    def grab(self, _client):
        try:
            fcntl.flock(self.node, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SliceRefused('exclusive acquisition unavailable') from None
        self.grabbed = True
        self.generation += 1
        return self.generation

    def input(self, event, *, protected):
        self.drained = event == REPORT

    def release(self, _client, evidence):
        if not evidence.idle or not self.current(evidence):
            return False
        fcntl.flock(self.node, fcntl.LOCK_UN)
        self.grabbed = False
        return True


class SharedLab(Lab):
    """Trial operations on the inherited client instead of in-memory state."""

    def __init__(self, node, queue, device):
        super().__init__()
        self.node, self.queue, self.kernel = node, queue, device

    def inject(self, events):
        self.kernel.emit(*events)
        self.leaks = self.kernel.leaks

    def evidence(self, handle):
        assert handle is self.handle
        empty = not select.select([self.queue], [], [], 0)[0]
        return Device.load(self.node)['revision'], empty, self.verified, self.held

    def read(self, handle):
        assert handle is self.handle
        if not select.select([self.queue], [], [], 0)[0]:
            raise BlockingIOError
        return tuple(receive(self.queue))

    def ioctl(self, handle, request, arg, mutate=False):
        if request == EVIOCGRAB:
            fcntl.flock(self.node, fcntl.LOCK_EX | fcntl.LOCK_NB if arg else fcntl.LOCK_UN)
        else:
            state = Device.load(self.node)
            self.slot, (self.zero, self.contact) = state['slot'], state['contacts']
        return super().ioctl(handle, request, arg, mutate)


ROLES = 'test_numberpad_draw_keeper'  # The evdev guest substitutes its own module.


def open_pad(node, queue):
    return SharedPad(node, socket.socket(fileno=queue))


def spawn_role(role, *fds):
    control, endpoint = socket.socketpair(type=socket.SOCK_SEQPACKET)
    control.settimeout(3)
    with endpoint:
        child = subprocess.Popen(
            [sys.executable, '-B', '-c',
             'import sys, importlib; sys.path.insert(0, "tests"); '
             'getattr(importlib.import_module(sys.argv[1]), sys.argv[2])(*map(int, sys.argv[3:]))',
             ROLES, role, *map(str, fds)],
            cwd=Path(__file__).resolve().parents[1], stdin=endpoint, pass_fds=fds,
            stderr=subprocess.DEVNULL)
    return child, control


def spawn_keeper(device):
    """Return the keeper, its control socket and the reader of its armed signal."""
    armed, arm = os.pipe()
    try:
        return *spawn_role('keeper_role', device.node, device.queue.fileno(), arm), armed
    finally:
        os.close(arm)


def arm_keeper(control, guardian):
    """The guardian must still be our unreaped child, so its PID is not reused."""
    pidfd = os.pidfd_open(guardian.pid)
    try:
        socket.send_fds(control, [b'G'], [pidfd])
    finally:
        os.close(pidfd)
    return ask(control)


def ask(control, op='status'):
    send(control, op)
    return receive(control)


def guardian_role(node, queue, armed, keeper_pidfd):
    control = socket.socket(fileno=0)
    pad = open_pad(node, queue)
    owner = Guardian(pad, keeper_pidfd=keeper_pidfd)
    os.set_blocking(armed, False)
    generation = None
    while True:
        ready = select.select([control, pad.queue], [], [], 0.01)[0]
        if pad.queue in ready:
            owner.route(pad.read())
        if owner.state == State.DRAW:
            owner.ack(generation)  # Stand in for a healthy policy process.
        owner.tick()
        if control in ready:
            if receive(control) == 'draw':
                try:
                    if generation is None and os.read(armed, 1) != b'A':
                        raise SliceRefused('keeper is gone')
                    generation = owner.acquire()
                    owner.ack(generation)
                except (BlockingIOError, SliceRefused):
                    pass
            send(control, [owner.state.name, pad.reads])


def keeper_role(node, queue, armed):
    control = socket.socket(fileno=0)
    _, fds, _, _ = socket.recv_fds(control, 1, 1)
    pad = open_pad(node, queue)
    keeper = Keeper(pad, None, fds[0])
    os.write(armed, b'A')
    while True:
        # The queue is not even watched while the guardian lives.
        sources = [control, pad.queue] if keeper.may_read() else [control]
        ready = select.select(sources, [], [], 0.01)[0]
        if pad.queue in ready:
            keeper.discard(pad.read())
        keeper.tick()
        if control in ready:
            receive(control)
            send(control, [keeper.state.name, pad.reads])


@unittest.skipUnless(sys.platform == 'linux', 'requires pidfd and open file description locks')
class GuardianLossTests(unittest.TestCase):
    DEVICE = Device
    QUEUED = 3  # Events readable from a full report plus an unreported lift.

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pad = self.DEVICE.create(Path(scratch.name) / 'pad')
        self.addCleanup(self.pad.close)
        self.keeper, self.keeper_control, armed = spawn_keeper(self.pad)
        self.addCleanup(self.keeper_control.close)
        self.addCleanup(self.kill, self.keeper)
        watch_keeper = os.pidfd_open(self.keeper.pid)
        self.guardian, self.guardian_control = spawn_role(
            'guardian_role', self.pad.node, self.pad.queue.fileno(), armed, watch_keeper)
        self.addCleanup(self.guardian_control.close)
        self.addCleanup(self.kill, self.guardian)
        os.close(watch_keeper)
        os.close(armed)
        self.pad.hand_over()

    @staticmethod
    def kill(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=2)

    def guard(self, op='status'):
        return ask(self.guardian_control, op)[0]

    def keep(self):
        return ask(self.keeper_control)[0]

    def arm_keeper(self):
        self.assertEqual(arm_keeper(self.keeper_control, self.guardian), ['STANDBY', 0])

    def hold(self):
        self.arm_keeper()
        self.assertEqual(self.guard('draw'), 'DRAW')
        self.pad.emit(*DOWN)
        self.assertEqual(wait_until(lambda: ask(self.guardian_control), ['DRAW', 4]), ['DRAW', 4])

    def stop_guardian(self):
        self.guardian.send_signal(signal.SIGSTOP)
        os.waitid(os.P_PID, self.guardian.pid, os.WSTOPPED)

    def assert_contained(self, state='DRAINING'):
        self.assertEqual(wait_until(self.keep, state), state)
        time.sleep(0.05)  # Several keeper turns, none of which may release.
        self.assertEqual(self.keep(), state)
        self.assertTrue(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)

    def assert_returned(self):
        self.assertEqual(wait_until(self.keep, 'RELEASED'), 'RELEASED')
        self.assertFalse(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)
        self.pad.emit((3, 57, 99), REPORT)
        self.assertEqual(self.pad.leaks, 2)

    def test_loss_mid_contact_is_contained_until_lift_and_report(self):
        self.hold()
        self.kill(self.guardian)
        for event in (MOVE, REPORT, LIFT):
            self.pad.emit(event)
            self.assert_contained()
        self.pad.emit(REPORT)
        self.assert_returned()

    def test_frozen_guardian_is_never_joined_by_a_second_reader(self):
        self.hold()
        self.stop_guardian()
        self.pad.emit(MOVE, REPORT, LIFT)
        self.assert_contained('STANDBY')
        self.assertEqual(ask(self.keeper_control), ['STANDBY', 0])
        self.kill(self.guardian)
        # The queue belongs to the shared client, so nothing pending is lost.
        self.assertEqual(wait_until(lambda: ask(self.keeper_control), ['DRAINING', self.QUEUED]),
                         ['DRAINING', self.QUEUED])
        self.assert_contained()
        self.pad.emit(REPORT)
        self.assert_returned()

    def test_loss_after_lift_waits_for_the_next_complete_touch(self):
        self.hold()
        self.pad.emit(LIFT, REPORT)
        self.assertEqual(wait_until(lambda: ask(self.guardian_control), ['DRAW', 6]), ['DRAW', 6])
        self.kill(self.guardian)
        self.assert_contained()
        self.pad.emit(*DOWN)
        self.assert_contained()
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_dropped_reports_and_a_second_finger_keep_the_grab(self):
        self.hold()
        self.kill(self.guardian)
        state = self.pad.state
        state['contacts'][0] = 9  # Known only from readback.
        self.pad.publish(state)
        self.pad.emit(DROPPED, LIFT)
        self.assert_contained()
        self.pad.emit(REPORT)
        self.assert_contained()
        self.pad.emit((3, 47, 0), LIFT, REPORT)
        self.assert_returned()

    def test_keeper_loss_stops_drawing_and_blocks_another_start(self):
        self.hold()
        self.kill(self.keeper)
        self.assertEqual(wait_until(self.guard, 'QUARANTINE'), 'QUARANTINE')
        self.pad.emit(LIFT)
        self.assertEqual(self.guard(), 'QUARANTINE')
        self.assertTrue(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)
        self.pad.emit(REPORT)
        self.assertEqual(wait_until(self.guard, 'POINTER'), 'POINTER')
        self.assertEqual(self.guard('draw'), 'POINTER')
        self.assertFalse(self.pad.grabbed)

    def test_drawing_needs_an_armed_keeper(self):
        self.assertEqual(self.guard('draw'), 'POINTER')
        self.assertFalse(self.pad.grabbed)
        self.arm_keeper()
        self.assertEqual(self.guard('draw'), 'DRAW')

    def test_losing_both_processes_is_not_contained(self):
        self.hold()
        self.stop_guardian()  # Neither process can react to the other's death.
        self.kill(self.keeper)
        self.assertTrue(self.pad.grabbed)
        self.kill(self.guardian)
        self.assertFalse(self.pad.grabbed)
        self.pad.emit(MOVE, REPORT)
        self.assertEqual(self.pad.leaks, 2)


@unittest.skipUnless(sys.platform == 'linux', 'requires pidfd')
class KeeperTests(unittest.TestCase):
    def setUp(self):
        self.pad = SimulatedPad()
        self.client = object()
        self.pad.grab(self.client)

    def keeper(self, *, alive=False):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])
        self.addCleanup(GuardianLossTests.kill, child)
        pidfd = os.pidfd_open(child.pid)
        self.addCleanup(os.close, pidfd)
        keeper = Keeper(self.pad, self.client, pidfd)
        if not alive:
            GuardianLossTests.kill(child)
        return keeper

    def test_reading_beside_a_live_guardian_is_refused(self):
        keeper = self.keeper(alive=True)
        with self.assertRaises(SliceRefused):
            keeper.discard(REPORT)
        self.assertEqual(keeper.state, KeeperState.STANDBY)

    def test_a_broken_watch_is_not_proof_of_guardian_exit(self):
        reader, writer = os.pipe()
        os.close(writer)
        os.close(reader)
        keeper = Keeper(self.pad, self.client, reader)
        self.assertFalse(keeper.may_read())
        self.assertEqual(keeper.state, KeeperState.UNKNOWN)
        self.assertTrue(self.pad.grabbed)

    def test_readback_ahead_of_the_lift_report_does_not_release(self):
        self.pad.contacts[1] = 8
        keeper = self.keeper()
        keeper.tick()
        keeper.discard(REPORT)
        self.pad.contacts[1] = -1  # Updated before the lift report is delivered.
        keeper.tick()
        self.assertEqual(keeper.state, KeeperState.DRAINING)
        for event in (LIFT, REPORT):
            keeper.discard(event)
        keeper.tick()
        self.assertEqual((keeper.state, self.pad.leaks), (KeeperState.RELEASED, 0))

    def test_reports_queued_before_takeover_do_not_prove_a_lift(self):
        keeper = self.keeper()
        self.pad.queued = 1
        keeper.discard(REPORT)
        keeper.tick()
        self.pad.queued = 0
        keeper.tick()
        self.assertEqual(keeper.state, KeeperState.DRAINING)
        keeper.discard(REPORT)
        keeper.tick()
        self.assertEqual(keeper.state, KeeperState.RELEASED)

    def test_uncertain_release_is_not_retried(self):
        self.pad.fail_release = True
        keeper = self.keeper()
        keeper.tick()
        keeper.discard(REPORT)
        keeper.tick()
        keeper.tick()
        self.assertEqual((keeper.state, self.pad.releases), (KeeperState.UNKNOWN, 1))

    def test_a_failing_release_call_is_not_retried(self):
        keeper = self.keeper()
        keeper.tick()
        keeper.discard(REPORT)
        with patch.object(self.pad, 'release', side_effect=OSError) as release:
            keeper.tick()
            keeper.tick()
        release.assert_called_once()
        self.assertEqual(keeper.state, KeeperState.UNKNOWN)

    def test_a_removed_device_ends_the_keeper(self):
        for alive in (True, False):
            with self.subTest(guardian_alive=alive):
                self.setUp()
                keeper = self.keeper(alive=alive)
                keeper.tick()
                self.pad.remove()
                keeper.tick()
                self.assertEqual((keeper.state, self.pad.releases), (KeeperState.REMOVED, 0))

    def test_removal_during_a_turn_is_not_an_unverified_release(self):
        keeper = self.keeper()

        def vanish():
            self.pad.remove()
            raise OSError
        with patch.object(self.pad, 'snapshot', side_effect=vanish):
            keeper.tick()
        self.assertEqual(keeper.state, KeeperState.REMOVED)

    def test_a_replaced_device_is_never_released(self):
        keeper = self.keeper()
        self.assertTrue(keeper.may_read())
        self.pad.replace_device()
        keeper.tick()
        self.assertEqual((keeper.state, self.pad.releases), (KeeperState.UNKNOWN, 0))
