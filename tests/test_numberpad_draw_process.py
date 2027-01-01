"""Linux-only synthetic Draw failure tests. All sockets are private socketpairs."""
from dataclasses import replace
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import time
import unittest

from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import Guardian, SimulatedPad, State


DOWN = [(3, 57, 8), (3, 53, 12), (3, 54, 35), (0, 0, 0)]
LIFT = (3, 57, -1)
REPORT = (0, 0, 0)


def send(sock, message):
    data = json.dumps(message).encode()
    if sock.send(data) != len(data):
        raise IOError('short fixture packet')


def receive(sock):
    data = sock.recv(4096)
    if not data:
        raise EOFError
    return json.loads(data)


def driver():
    from test_numberpad_draw_owner import DrawingTests, SliceRefused

    peer = socket.socket(fileno=0)
    peer.settimeout(1)
    case = DrawingTests()
    try:
        case.setUp()
        case.owner._clock = time.monotonic
        active = None
        send(peer, ['ready', None, None])
        while True:
            delay = 1 if active is None else max(0, heartbeat - time.monotonic())
            readable = select.select([peer], [], [], delay)[0]
            if active is not None and time.monotonic() >= heartbeat:
                case.draw.renew(token)
                send(peer, ['renew', active, None])
                heartbeat = time.monotonic() + Guardian.LEASE_SECONDS / 5
            if not readable:
                continue
            op, generation, events = receive(peer)
            case.now = time.monotonic()
            if op == 'start':
                snapshot = replace(case.snapshot(), current_slot=events)
                token = case.draw.start_draw(snapshot, suppressed=True)
                active = generation
                heartbeat = time.monotonic() + Guardian.LEASE_SECONDS / 5
                send(peer, ['activate', active, None])
            elif op == 'feed' and generation == active:
                case.feed(*events)
                frames = case.draw.take_frames(token)
                case.assertFalse(case.commands or case.bus.events)
                send(peer, ['frames', active, frames])
            elif op == 'cancel' and generation == active:
                case.draw.suppression_lost()
                with case.assertRaises(SliceRefused):
                    case.draw.take_frames(token)
                active = None
            elif op == 'restore':
                snapshot = replace(case.snapshot(), current_slot=events)
                case.draw.restore_pointer(token, snapshot, drained=True, restored=True)
                send(peer, ['restored', generation, case.ns['abs_mt_slot_value']])
            else:
                raise ValueError(op)
    except EOFError:
        return
    finally:
        case.doCleanups()


ESCAPE = b'\x1b'


class CustodianTests(unittest.TestCase):
    def test_policy_death_during_stroke_retains_grab_until_lift(self):
        pad = SimulatedPad()
        with subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(10)']) as policy:
            try:
                fd = os.pidfd_open(policy.pid)
                self.addCleanup(os.close, fd)
                owner = Guardian(pad, policy_pidfd=fd, clock=lambda: 10.0)
                generation = owner.acquire()
                self.assertTrue(owner.ack(generation))
                for event in DOWN:
                    self.assertEqual(owner.route(event), generation)
            finally:
                policy.kill()
                policy.wait(timeout=2)
        self.assertIsNone(owner.route((3, 53, 420)))
        self.assertFalse(owner.ack(generation))
        for event in (REPORT, LIFT):
            owner.route(event)
            owner.tick()
            self.assertEqual(owner.state, State.QUARANTINE)
            self.assertTrue(pad.grabbed)
        owner.route(REPORT)
        owner.tick()
        self.assertEqual(owner.state, State.POINTER)
        self.assertEqual((pad.leaks, pad.releases), (0, 1))
        with self.assertRaises(SliceRefused):
            owner.acquire()
        owner.route(REPORT)
        self.assertTrue(all(pad.outputs.values()))


class RescuePipe:
    """Drain the trusted single-writer fixture pipe before either data socket."""

    TIMEOUT_NS = 200_000_000

    def __init__(self, fd, canvas):
        os.set_blocking(fd, False)
        self.fd = fd
        self.canvas = canvas
        self.deadline = None

    def check(self):
        for _ in range(16):
            if self.deadline is not None and time.monotonic_ns() >= self.deadline:
                return 'stalled'
            try:
                token = os.read(self.fd, 1)
            except BlockingIOError:
                return None
            except OSError:
                return 'failure'
            if token == ESCAPE:
                return 'escape'
            if not self.canvas:
                return 'failure'
            if token != b'H':
                return {b'F': 'focus', b'B': 'button'}.get(token, 'failure')
            try:
                data = os.read(self.fd, 8)
            except OSError:
                return 'failure'
            sent = int.from_bytes(data, 'big')
            now = time.monotonic_ns()
            if len(data) != 8 or not sent <= now < sent + self.TIMEOUT_NS:
                return 'stalled'
            if self.deadline is not None and sent + self.TIMEOUT_NS <= self.deadline:
                return 'failure'
            self.deadline = sent + self.TIMEOUT_NS
        return 'failure'  # Never admit socket work behind an unbounded backlog.


def spawn_guardian(endpoint, link, *, runtime=False, canvas=False, policy_pidfd=None, shared=()):
    keyboard, writer = os.pipe()
    with os.fdopen(keyboard, 'rb', buffering=0) as reader:
        abort = os.fdopen(writer, 'wb', buffering=0)
        try:
            script = Path(__file__).resolve()
            # A runtime guardian inherits the pad; the process fixture watches a policy.
            extra = shared if runtime else () if policy_pidfd is None else (policy_pidfd,)
            child = subprocess.Popen([
                sys.executable, '-B', '-c',
                'import sys; sys.path.insert(0, "tests"); '
                'from test_numberpad_draw_process import guardian; '
                'guardian(int(sys.argv[1]), runtime=sys.argv[2] != "process", canvas=sys.argv[2] == "canvas", '
                'extra=tuple(map(int, sys.argv[3:])))',
                str(reader.fileno()), 'canvas' if canvas else 'runtime' if runtime else 'process',
                *map(str, extra)],
                cwd=script.parents[1], stdin=endpoint, stdout=link, pass_fds=(keyboard, *extra))
        except BaseException:
            abort.close()
            raise
    return child, abort


def guardian(keyboard, *, runtime=False, canvas=False, extra=()):
    rescue = RescuePipe(keyboard, canvas)
    control = socket.socket(fileno=0)
    peer = socket.socket(fileno=1)
    control.settimeout(1)
    peer.setblocking(False)
    if runtime:
        from test_numberpad_draw_keeper import Device, SharedLab
        from test_numberpad_draw_trial import DEVICE, EvdevCandidate
        node, queue, rival, writer, armed, keeper_pidfd = extra
        os.set_blocking(armed, False)
        pad = SharedLab(node, socket.socket(fileno=queue), Device(rival, socket.socket(fileno=writer)))
        pad.exited = False
        trial = pad.handoff(EvdevCandidate(pad, DEVICE, 'lifetime', 2, True), keeper_pidfd=keeper_pidfd)
        g = None
    else:
        pad = SimulatedPad()
        g = Guardian(pad, clock=time.monotonic, policy_pidfd=extra[0] if extra else None)

    def route(events):
        if not runtime:
            return [g.route(tuple(event)) for event in events]
        pad.inject(events)
        routed = [trial.poll() for _ in events]
        return [item[0] if item and item[1] == tuple(event) else None
                for item, event in zip(routed, events)]

    def revoke():
        if runtime:
            trial.abort()
        else:
            g.revoke()
            g.tick()
    readers = [control, peer, keyboard]
    aborted = revoked_by_rescue = None
    generation = started = cancelled = restored = None
    dropped = 0
    last_grant = 0

    def disconnect():
        if peer in readers:
            readers.remove(peer)
            peer.close()
        revoke()

    def forward(message):
        if peer not in readers:
            disconnect()
            return False
        try:
            send(peer, message)
            return True
        except (OSError, TimeoutError):
            disconnect()
            return False

    def acknowledge(session):
        nonlocal last_grant
        if not g.ack(session):
            return False
        if not runtime:
            return True
        try:
            deadline = g.grant_deadline_ns(session)
        except SliceRefused:
            # The absolute trial deadline can pass between ack and export.
            revoke()
            return False
        if deadline == last_grant:
            return True  # Never replay the capped final grant.
        last_grant = deadline
        return forward(['grant', session, deadline])

    def recover():
        nonlocal started, cancelled
        if g is None:
            return
        if runtime:
            trial.poll()
        else:
            g.tick()
        if peer not in readers:
            return
        if started is not None and g.state not in (State.ACQUIRING, State.DRAW):
            cancelled, started = started, None
            forward(['cancel', cancelled, None])
        if not runtime and cancelled is not None and g.state == State.POINTER:
            forward(['restore', cancelled, g.boundary_slot])
            cancelled = None
    next_tick = time.monotonic()
    while True:
        ready, _, _ = select.select(readers, [], [], max(0, next_tick - time.monotonic()))
        # Fence queued activations and renewals before handling either socket.
        if keyboard in readers:
            aborted = rescue.check()
        if aborted and keyboard in readers:
            readers.remove(keyboard)
            os.close(keyboard)
            # A late abort after disconnect or lease expiry is not evidence
            # that the rescue channel initiated quarantine.
            was_drawing = canvas and g is not None and g.state == State.DRAW
            revoke()
            # Without a contact, revocation releases to Pointer at once.
            if was_drawing and g.state in (State.QUARANTINE, State.POINTER):
                revoked_by_rescue = aborted
            recover()
        if time.monotonic() >= next_tick:
            recover()
            next_tick = time.monotonic() + 0.01
        if peer in ready and peer in readers:
            try:
                kind, session, payload = receive(peer)
            except (EOFError, OSError):
                disconnect()
            else:
                recover()
                if kind == 'ready':
                    send(control, 'ready')
                elif kind == 'restored':
                    if (session == generation and g.state == State.POINTER
                            and payload == g.boundary_slot):
                        restored = [session, payload]
                elif session != started:
                    dropped += int(kind == 'frames' and bool(payload))
                elif kind == 'activate' and g.state == State.ACQUIRING:
                    send(control, [session, acknowledge(session)])
                elif kind == 'renew' and g.state == State.DRAW:
                    acknowledge(session)
                elif kind == 'frames' and g.state == State.DRAW:
                    send(control, payload)
        if control not in ready:
            continue
        try:
            op, arg = receive(control)
        except EOFError:
            return
        if op == 'status':
            result = [g.state.name, pad.held if runtime else pad.grabbed, pad.leaks]
        elif runtime and op == 'output':
            if arg is not None:
                pad.outputs.emit(arg)
                recover()
            result = trial.suppression_failed
        elif runtime and op in ('handoff', 'quiescent'):
            if op == 'quiescent' and peer not in readers and g.state == State.POINTER:
                pad.fault = arg
                pad.exited = True
                trial.poll()
            result = [trial.restored, trial.unknown, pad.service, pad.actions]
        elif op == 'restored':
            result = restored if peer in readers else None
        elif canvas and op == 'revoked_by_rescue':
            result = revoked_by_rescue
        elif canvas and op == 'rescue_ready':
            result = rescue.deadline is not None and not aborted
        elif runtime and op == 'deadline':
            result = g.grant_deadline_ns(generation)
        elif op == 'aborted':
            result = aborted
        elif (aborted or (canvas and rescue.deadline is None)) and op in ('acquire', 'start'):
            result = None
        elif op == 'acquire':
            restored = None
            if runtime:
                if os.read(armed, 1) != b'A':
                    raise SliceRefused('keeper is not armed')
                generation = result = trial.start()
                g = trial.guardian
            else:
                generation = result = g.acquire()
        elif op == 'dropped':
            result = dropped
        elif op == 'start':
            started = generation
            if forward([op, generation, g.boundary_slot]):
                continue
            result = None
        elif op == 'feed':
            # Even after loss, consume the rest of the batch into the fake
            # kernel. No part of a revoked batch reaches the drawing driver.
            destinations = route(arg)
            if destinations and all(dest == generation for dest in destinations):
                if forward([op, generation, arg]):
                    continue
            recover()
            result = None
        elif op == 'route':
            result = route([arg])[0]
        elif op == 'emergency':
            revoke()
            recover()
            result = g.state.name
        else:
            raise ValueError(op)
        send(control, result)


@unittest.skipUnless(sys.platform == 'linux', 'requires Linux process signals and SOCK_SEQPACKET')
class DrawProcessTests(unittest.TestCase):
    def pair(self):
        pair = socket.socketpair(type=socket.SOCK_SEQPACKET)
        for sock in pair:
            self.addCleanup(sock.close)
        return pair

    def spawn(self, role, stdin, stdout=subprocess.DEVNULL):
        script = Path(__file__).resolve()
        child = subprocess.Popen([sys.executable, '-B', '-c',
            'import runpy, sys; sys.path.insert(0, "tests"); runpy.run_path(sys.argv[1])[sys.argv[2]]()',
            str(script), role], cwd=script.parents[1], stdin=stdin, stdout=stdout, close_fds=True)
        self.addCleanup(self.cleanup_child, child)
        return child

    @staticmethod
    def cleanup_child(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=2)

    def setUp(self):
        self.control, endpoint = self.pair()
        link, source = self.pair()
        self.control.settimeout(3)
        self.driver = self.spawn('driver', source)
        source.close()
        pidfd = os.pidfd_open(self.driver.pid)
        try:
            self.guard, self.keyboard = spawn_guardian(endpoint, link, policy_pidfd=pidfd)
        finally:
            os.close(pidfd)
        self.addCleanup(self.keyboard.close)
        self.addCleanup(self.cleanup_child, self.guard)
        endpoint.close()
        link.close()
        self.assertEqual(receive(self.control), 'ready')
        self.generation = self.request('acquire')
        self.assertIs(type(self.generation), int)
        self.assertGreater(self.generation, 0)
        self.check(State.ACQUIRING)

    def request(self, op, arg=None):
        send(self.control, [op, arg])
        return receive(self.control)

    def status(self):
        try:
            state, grabbed, leaks = self.request('status')
        except (EOFError, BrokenPipeError, ConnectionResetError):
            return State.UNKNOWN, None, None
        return State[state], grabbed, leaks

    def check(self, state, *, wait=False):
        deadline = time.monotonic() + 2
        actual = self.status()
        while wait and actual[0] != state and time.monotonic() < deadline:
            time.sleep(0.02)
            actual = self.status()
        self.assertEqual(actual, (state, state != State.POINTER, 0))
        self.assertIsNone(self.guard.poll())

    def start(self):
        self.assertEqual(self.request('start'), [self.generation, True])
        self.check(State.DRAW)

    def hold(self):
        self.start()
        self.assertEqual(self.request('feed', DOWN), [[[47, 1], [57, 8], [53, 12], [54, 35]]])

    def kill_driver(self):
        self.driver.kill()
        self.assertEqual(self.driver.wait(timeout=2), -signal.SIGKILL)

    def stop_driver(self):
        self.driver.send_signal(signal.SIGSTOP)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            status = os.waitid(os.P_PID, self.driver.pid, os.WSTOPPED | os.WNOHANG)
            if status is not None:
                self.assertEqual(status.si_status, signal.SIGSTOP)
                return
            time.sleep(0.005)
        self.fail('driver did not stop')

    def check_abort(self, reason):
        self.check(State.QUARANTINE, wait=True)
        self.assertEqual(self.request('aborted'), reason)
        self.assertIsNone(self.request('route', LIFT))
        self.check(State.QUARANTINE)
        self.assertIsNone(self.request('route', REPORT))
        self.check(State.POINTER, wait=True)
        self.assertIsNone(self.request('acquire'))
        self.assertIsNone(self.request('start'))
        self.check(State.POINTER)

    def test_escape_with_frozen_driver(self):
        before_activation = time.monotonic()
        self.hold()
        self.stop_driver()
        self.check(State.DRAW)
        self.keyboard.write(ESCAPE)
        self.check(State.QUARANTINE, wait=True)
        self.assertLess(time.monotonic() - before_activation, Guardian.LEASE_SECONDS)
        self.check_abort('escape')
        self.assertIsNone(self.driver.poll())

    def test_keyboard_eof(self):
        self.hold()
        self.keyboard.close()
        self.check_abort('failure')

    def test_invalid_abort_token(self):
        self.hold()
        self.keyboard.write(b'\xff')
        self.check_abort('failure')

    def test_kill_during_acquisition(self):
        self.kill_driver()
        self.check(State.POINTER, wait=True)

    def test_kill_while_held_requires_complete_lift(self):
        self.hold()
        self.kill_driver()
        self.check(State.QUARANTINE, wait=True)
        self.assertIsNone(self.request('route', LIFT))
        time.sleep(0.06)
        self.check(State.QUARANTINE)
        self.assertIsNone(self.request('route', REPORT))
        self.check(State.POINTER, wait=True)

    def test_kill_with_lift_queued_before_report(self):
        self.hold()
        self.assertEqual(self.request('feed', [LIFT]), [])
        self.kill_driver()
        self.check(State.QUARANTINE, wait=True)
        self.assertIsNone(self.request('route', REPORT))
        self.check(State.POINTER, wait=True)

    def test_heartbeat_keeps_idle_driver_active_until_stopped(self):
        self.hold()
        time.sleep(2.5 * Guardian.LEASE_SECONDS)
        self.check(State.DRAW)
        self.stop_driver()
        self.check(State.QUARANTINE, wait=True)
        self.assertIsNone(self.driver.poll())
        for event in (LIFT, REPORT):
            self.assertIsNone(self.request('route', event))
        self.check(State.POINTER, wait=True)

    def test_driver_loss_during_recovery_before_report(self):
        self.hold()
        self.assertEqual(self.request('emergency'), State.QUARANTINE.name)
        self.assertIsNone(self.request('route', LIFT))
        self.kill_driver()
        self.check(State.QUARANTINE)
        self.assertIsNone(self.request('route', REPORT))
        self.check(State.POINTER, wait=True)

    def test_late_activation_cannot_claim_next_lease(self):
        self.stop_driver()
        send(self.control, ['start', None])
        self.check(State.POINTER, wait=True)
        self.generation = self.request('acquire')
        self.driver.send_signal(signal.SIGCONT)
        self.start()

    def test_late_ink_and_restoration_cannot_cross_generations(self):
        self.start()
        self.stop_driver()
        send(self.control, ['feed', DOWN + [LIFT, REPORT]])
        self.assertEqual(self.request('emergency'), State.POINTER.name)
        old = self.generation
        self.generation = self.request('acquire')
        self.assertNotEqual(self.generation, old)
        self.driver.send_signal(signal.SIGCONT)
        # FIFO: old frames, cancellation and restoration precede the new activation.
        self.hold()
        self.assertEqual(self.request('dropped'), 1)
        self.assertIsNone(self.request('restored'))

    def test_drop_during_forwarding_discards_batch_and_preserves_grab(self):
        self.hold()
        self.assertIsNone(self.request('feed', [(3, 53, 500), (0, 3, 0), LIFT]))
        self.check(State.QUARANTINE)
        self.assertIsNone(self.request('route', REPORT))
        self.check(State.POINTER, wait=True)
        self.wait_restored(1)

    def wait_restored(self, slot):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if self.request('restored') == [self.generation, slot]:
                return
            time.sleep(0.01)
        self.fail('missing driver-side slot restoration')

    def test_selected_slot_survives_restore_and_next_activation(self):
        self.start()
        self.assertEqual(self.request('feed', [(3, 47, 0), REPORT]), [[[47, 1], [47, 0]]])
        self.assertEqual(self.request('emergency'), State.POINTER.name)
        self.wait_restored(0)
        self.generation = self.request('acquire')
        self.start()
        self.assertIsNone(self.request('restored'))
        self.assertEqual(self.request('feed', DOWN), [[[47, 0], [57, 8], [53, 12], [54, 35]]])

    def test_guardian_loss_is_not_proof_of_restoration(self):
        self.hold()
        self.guard.kill()
        self.assertEqual(self.guard.wait(timeout=2), -signal.SIGKILL)
        self.assertEqual(self.status(), (State.UNKNOWN, None, None))
