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

from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import Guardian, PadSnapshot, SimulatedPad, State
from integrations.numberpad.draw_keeper import Keeper, KeeperState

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
    """The fake kernel: device state, one client queue and one rival consumer."""

    def __init__(self, path):
        self.node = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        self.rival = os.open(path, os.O_RDWR)  # A separate description, like another client.
        self.writer, self.queue = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.state = dict(revision=0, slot=1, contacts=[-1, -1])
        self.leaked = []
        self.publish()

    def publish(self):
        os.pwrite(self.rival, json.dumps(self.state).ljust(256).encode(), 0)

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
            self.state['revision'] += 1
            if (kind, code) == (3, 47):
                self.state['slot'] = value
            elif (kind, code) == (3, 57):
                self.state['contacts'][self.state['slot']] = value
            self.publish()
            if not self.grabbed:
                self.leaked.append(event)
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
        state = json.loads(os.pread(self.node, 256, 0))
        empty = not select.select([self.queue], [], [], 0)[0]
        return PadSnapshot(self.lifetime, state['revision'], state['slot'],
                           tuple(state['contacts']), frozenset(), self.drained and empty)

    def current(self, evidence):
        return self.snapshot() == evidence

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


def guardian_role(node, queue, armed, keeper_pidfd):
    control = socket.socket(fileno=0)
    pad = SharedPad(node, socket.socket(fileno=queue))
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
    pad = SharedPad(node, socket.socket(fileno=queue))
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
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pad = Device(Path(scratch.name) / 'pad')
        self.addCleanup(self.pad.close)
        self.armed, self.arm = os.pipe()
        self.addCleanup(os.close, self.armed)
        node, queue = self.pad.node, self.pad.queue.fileno()
        self.keeper, self.keeper_control = self.spawn('keeper_role', node, queue, self.arm)
        os.close(self.arm)
        watch_keeper = os.pidfd_open(self.keeper.pid)
        self.guardian, self.guardian_control = self.spawn(
            'guardian_role', node, queue, self.armed, watch_keeper)
        os.close(watch_keeper)
        self.pad.hand_over()

    def spawn(self, role, *fds):
        control, endpoint = socket.socketpair(type=socket.SOCK_SEQPACKET)
        control.settimeout(3)
        self.addCleanup(control.close)
        with endpoint:
            child = subprocess.Popen(
                [sys.executable, '-B', '-c',
                 'import sys; sys.path.insert(0, "tests"); import test_numberpad_draw_keeper as t; '
                 'getattr(t, sys.argv[1])(*map(int, sys.argv[2:]))', role, *map(str, fds)],
                cwd=Path(__file__).resolve().parents[1], stdin=endpoint, pass_fds=fds,
                stderr=subprocess.DEVNULL)
        self.addCleanup(self.kill, child)
        return child, control

    @staticmethod
    def kill(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=2)

    def ask(self, control, op='status'):
        send(control, op)
        return receive(control)

    def guard(self, op='status'):
        return self.ask(self.guardian_control, op)[0]

    def keep(self):
        return self.ask(self.keeper_control)[0]

    def arm_keeper(self):
        pidfd = os.pidfd_open(self.guardian.pid)
        try:
            socket.send_fds(self.keeper_control, [b'G'], [pidfd])
        finally:
            os.close(pidfd)
        self.assertEqual(self.keep(), 'STANDBY')

    def hold(self):
        self.arm_keeper()
        self.assertEqual(self.guard('draw'), 'DRAW')
        self.pad.emit(*DOWN)
        self.assertEqual(wait_until(lambda: self.ask(self.guardian_control), ['DRAW', 4]), ['DRAW', 4])

    def stop_guardian(self):
        self.guardian.send_signal(signal.SIGSTOP)
        os.waitid(os.P_PID, self.guardian.pid, os.WSTOPPED)

    def assert_contained(self, state='DRAINING'):
        self.assertEqual(wait_until(self.keep, state), state)
        time.sleep(0.05)  # Several keeper turns, none of which may release.
        self.assertEqual(self.keep(), state)
        self.assertTrue(self.pad.grabbed)
        self.assertEqual(self.pad.leaked, [])

    def assert_returned(self):
        self.assertEqual(wait_until(self.keep, 'RELEASED'), 'RELEASED')
        self.assertFalse(self.pad.grabbed)
        self.assertEqual(self.pad.leaked, [])
        self.pad.emit(REPORT)
        self.assertEqual(self.pad.leaked, [REPORT])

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
        self.assertEqual(self.ask(self.keeper_control), ['STANDBY', 0])
        self.kill(self.guardian)
        # The queue belongs to the shared client, so nothing pending is lost.
        self.assertEqual(wait_until(lambda: self.ask(self.keeper_control), ['DRAINING', 3]),
                         ['DRAINING', 3])
        self.assert_contained()
        self.pad.emit(REPORT)
        self.assert_returned()

    def test_loss_after_lift_waits_for_the_next_complete_touch(self):
        self.hold()
        self.pad.emit(LIFT, REPORT)
        self.assertEqual(wait_until(lambda: self.ask(self.guardian_control), ['DRAW', 6]), ['DRAW', 6])
        self.kill(self.guardian)
        self.assert_contained()
        self.pad.emit(*DOWN)
        self.assert_contained()
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_dropped_reports_and_a_second_finger_keep_the_grab(self):
        self.hold()
        self.kill(self.guardian)
        self.pad.state['contacts'][0] = 9  # Known only from readback.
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
        self.assertEqual(self.pad.leaked, [])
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
        self.assertEqual(self.pad.leaked, [MOVE, REPORT])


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

    def test_uncertain_release_is_not_retried(self):
        self.pad.fail_release = True
        keeper = self.keeper()
        keeper.discard(REPORT)
        keeper.tick()
        keeper.tick()
        self.assertEqual((keeper.state, self.pad.releases), (KeeperState.UNKNOWN, 1))

    def test_a_replaced_device_is_never_released(self):
        keeper = self.keeper()
        self.assertTrue(keeper.may_read())
        self.pad.replace_device()
        keeper.tick()
        self.assertEqual((keeper.state, self.pad.releases), (KeeperState.UNKNOWN, 0))
