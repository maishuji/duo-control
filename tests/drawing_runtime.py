"""One-shot Linux trials: simulated guardian -> selected driver -> Rust session."""
from contextlib import contextmanager, ExitStack
from dataclasses import replace
import os
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from draw_rescue import rescue_console
from drawing_ipc import client
from drawing_paths import PATHS
from drawing_replay import events
from fixtures.touch_owner_lab import enable_subreaper
from integrations.numberpad.draw_channel import DrawChannel
from integrations.numberpad.draw_guardian import Guardian
from test_numberpad_draw_keeper import Device, MOVE, arm_keeper, ask, spawn_keeper, wait_until
from test_numberpad_draw_owner import DrawingTests as _Case, SliceRefused
from test_numberpad_draw_process import spawn_guardian, receive, send, DOWN, ESCAPE, LIFT, REPORT


class ObservedChannel(DrawChannel):
    """Test barriers for fault injection; never forward or log stroke data."""
    release_sent = sending_release = False
    acknowledged = 0

    def _acknowledge(self):
        if self.sending_release:
            self.release_sent = True
        super()._acknowledge()

    def _exchange(self, kind, fields=()):
        self.sending_release = kind == 1 and LIFT[1:] in fields
        super()._exchange(kind, fields)
        if kind == 1:
            self.acknowledged += 1


def pump(peer, control, case, generation, link, child):
    heartbeat = time.monotonic() + 0.1
    renewals = 0
    while not link.expired.is_set():
        ready = select.select([peer, control], [], [], 0.01)[0]
        if time.monotonic() >= heartbeat:
            case.draw.deadline_ns(link.token)  # Check both leases before requesting renewal.
            send(peer, ['renew', generation, None])
            renewals += 1
            heartbeat = time.monotonic() + 0.1
        if peer in ready:
            op, session, value = receive(peer)
            if session != generation or op == 'cancel':
                return
            if op == 'grant':
                case.draw.extend_grant(link.token, session, value)
            elif op == 'feed':
                case.feed(*value)
                case.assertFalse(case.commands or case.bus.events)
                send(peer, ['frames', generation, True])
            else:
                raise AssertionError('unexpected guardian message')
        if control in ready:
            op = receive(control)
            if op == 'finish':
                link.finish()
                return
            if op == 'kill':
                child.kill()
            elif op == 'suspend':
                suspend(child)
            elif op != 'progress':
                raise AssertionError('unexpected trial command')
            send(control, [link.release_sent, link.acknowledged, renewals])


def driver(binary, sample, rescue_fd=None):
    case = _Case()
    try:
        case.setUp()
        case.owner._clock = time.monotonic
        with ExitStack() as stack, socket.socket(fileno=0) as peer, socket.socket(fileno=1) as control:
            workspace = rescue_fd is not None
            if workspace:
                from fixtures.touch_owner_lab import authenticated_peer
                authenticated_peer(int(os.environ['DUO_XVFB_PID']))
                running = stack.enter_context(client(binary, sample, rescue_fd=int(rescue_fd)))
            peer.settimeout(7 if workspace else 2)
            control.settimeout(2)
            send(peer, ['ready', None, None])
            op, generation, slot = receive(peer)
            case.assertEqual(op, 'start')
            send(peer, ['activate', generation, None])
            op, session, deadline = receive(peer)
            case.assertEqual((op, session), ('grant', generation))
            case.now = time.monotonic()
            token = case.draw.start_draw(replace(case.snapshot(), current_slot=slot),
                                          suppressed=True, grant=(generation, deadline))
            if not workspace:
                running = stack.enter_context(client(binary, sample))
            endpoint, child = running
            with ObservedChannel(case.draw, token, endpoint, child.pid) as link:
                send(control, child.pid)
                try:
                    pump(peer, control, case, generation, link, child)
                except (EOFError, BrokenPipeError, ConnectionResetError, SliceRefused):
                    pass
            # This trial never reconnects. EOF revokes the guardian generation
            # before waiting for a stalled client or checking its exit status.
            peer.close()
            if child.poll() is None:
                child.send_signal(signal.SIGCONT)
            send(control, child.wait(timeout=6))
    finally:
        case.doCleanups()


def spawn(role, stdin, stdout, *args, **options):
    return subprocess.Popen([sys.executable, '-B', __file__, role, *args],
                            stdin=stdin, stdout=stdout, close_fds=True, **options)


def reap(child):
    if child.poll() is None:
        child.kill()
    child.wait(timeout=2)


def reap_adopted(keep=None):
    # The disposable subreaper has waited for the driver. Keep the guardian
    # alive to witness handback; only reap our own remaining direct children.
    end = time.monotonic() + 3
    while time.monotonic() < end:
        with open('/proc/thread-self/children', encoding='ascii') as children:
            remaining = set(map(int, children.read().split())) - {keep}
        if not remaining:
            return
        for pid in remaining:
            if os.waitpid(pid, os.WNOHANG)[0] == 0:
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.01)
    raise TimeoutError('adopted fixture descendants remain')


def suspend(child):
    child.send_signal(signal.SIGSTOP)
    end = time.monotonic() + 1
    while os.waitid(os.P_PID, child.pid, os.WSTOPPED | os.WNOHANG) is None:
        if time.monotonic() >= end:
            raise TimeoutError('fixture process did not stop')
        time.sleep(0.002)


class RuntimeTrials(unittest.TestCase):
    @contextmanager
    def trial(self, sample='expired', *, fault=None, x11=False, leak=False):
        with ExitStack() as stack:
            stack.callback(reap_adopted)
            def pair():
                a, b = socket.socketpair(type=socket.SOCK_SEQPACKET)
                stack.enter_context(a)
                stack.enter_context(b)
                a.settimeout(8)
                return a, b

            self.control, endpoint = pair()
            self.observer, monitor = pair()
            link, source = pair()
            scratch = stack.enter_context(tempfile.TemporaryDirectory())
            self.pad = Device.create(os.path.join(scratch, 'pad'))
            stack.callback(self.pad.close)
            self.keeper, self.standby, armed = spawn_keeper(self.pad)
            stack.enter_context(self.standby)
            stack.callback(reap, self.keeper)
            watch = os.pidfd_open(self.keeper.pid)
            self.guard, self.keyboard = spawn_guardian(endpoint, link, runtime=True, canvas=x11, shared=(
                self.pad.node, self.pad.queue.fileno(), self.pad.rival, self.pad.writer.fileno(), armed, watch))
            os.close(watch)
            os.close(armed)
            self.pad.hand_over()
            stack.callback(self.keyboard.close)
            stack.callback(reap, self.guard)
            endpoint.close()
            link.close()
            rescue = stack.enter_context(ExitStack())
            workspace = x11 == 'workspace'
            if workspace:
                from draw_x11_rescue import owned_display
                env, server, self.xdo, _ = rescue.enter_context(owned_display())
                fd = self.keyboard.fileno()
                env.update(PYTHONPATH=os.getcwd(), DUO_XVFB_PID=str(server.pid))
                self.driver = spawn('driver', source, monitor, BINARY, sample, str(fd),
                                    env=env, pass_fds=(fd,))
                self.keyboard.close()
            else:
                self.driver = spawn('driver', source, monitor, BINARY, sample)
            stack.callback(reap, self.driver)
            source.close()
            monitor.close()
            self.assertEqual(receive(self.control), 'ready')
            self.assertEqual(arm_keeper(self.standby, self.guard), ['STANDBY', 0])
            if workspace:
                self.target = self.find_window('DuoDrawing')
                self.xdo('windowfocus', self.target)
                self.find_window('DuoReady')
                self.assertEqual(self.xdo('getwindowfocus', '-f').decode(), self.target)
            elif x11:
                from draw_x11_rescue import rescue_window
                self.window = rescue.enter_context(rescue_window(self.keyboard))
            if x11:
                self.assertTrue(self.request('rescue_ready'), self.request('aborted'))
            generation = self.request('acquire')
            self.assertEqual(self.request('start'), [generation, True])
            self.rust_pid = receive(self.observer)
            self.assertIs(type(self.rust_pid), int)
            yield
            if self.guard.returncode is not None:
                return  # Guardian loss: no release or restoration evidence.
            self.wait_state('POINTER')
            released = ['stop', 'open', ['grab', 1], ['grab', 0], 'close']
            self.assertEqual(self.request('handoff'), [False, False, False, released])
            rescue.close()
            # The keeper's reference must close before the original owner returns.
            if self.keeper.poll() is None:
                self.assertEqual(ask(self.standby), ['STANDBY', 0])
            self.assertFalse(self.pad.grabbed)
            reap(self.keeper)
            reap(self.driver)
            reap_adopted(self.guard.pid)
            expected = [fault is None, fault is not None, fault != 'rollback', released + ['restart']]
            self.assertEqual(self.request('quiescent', fault), expected)
            self.assertEqual(self.request('handoff'), expected)
            self.assertIs(self.request('output'), leak)

    def request(self, op, arg=None):
        send(self.control, [op, arg])
        return receive(self.control)

    def observe(self, op='progress'):
        send(self.observer, op)
        return receive(self.observer)

    def wait_state(self, name):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            state, grabbed, leaks = self.request('status')
            self.assertEqual(leaks, 0)
            if state == name:
                self.assertEqual(grabbed, name != 'POINTER')
                return
            time.sleep(0.01)
        self.fail('missing guardian state: ' + name)

    def hold(self):
        self.assertIs(self.request('feed', DOWN), True)
        end = time.monotonic() + 1
        while self.observe()[1] != 1:
            self.assertLess(time.monotonic(), end)
        self.wait_state('DRAW')

    def lift(self):
        self.wait_state('QUARANTINE')
        for event in (LIFT, REPORT):
            self.assertIsNone(self.request('route', event))
        self.wait_state('POINTER')

    def draw(self, strokes):
        batch = []
        for item in events(strokes):
            batch.append((item.type.value, item.code.value, item.value))
            if batch[-1] == REPORT:
                self.assertIs(self.request('feed', batch), True)
                batch.clear()
                time.sleep(0.002)

    def completed(self, expected=0):
        self.assertEqual(receive(self.observer), expected)
        self.assertEqual(self.driver.wait(timeout=3), 0)

    def test_all_paths_and_idle(self):
        for name, strokes in PATHS.items():
            with self.subTest(sample=name), self.trial(name):
                if name == '十':
                    time.sleep(2.5 * Guardian.LEASE_SECONDS)
                    self.wait_state('DRAW')
                self.draw(strokes)
                send(self.observer, 'finish')
                self.completed()
                self.wait_state('POINTER')

    def check_adopted_client(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            pid, status = os.waitpid(self.rust_pid, os.WNOHANG)
            if pid:
                self.assertEqual(os.waitstatus_to_exitcode(status), 0)
                return
            time.sleep(0.01)
        self.fail('orphaned Rust client did not exit')

    def test_leak_during_draw_or_quarantine_survives_handback(self):
        for phase in ('DRAW', 'QUARANTINE'):
            with self.subTest(phase=phase), self.trial(leak=True):
                self.hold()
                if phase == 'QUARANTINE':
                    self.assertEqual(self.request('emergency'), phase)
                self.wait_state(phase)
                self.assertFalse(self.request('output'))
                self.assertTrue(self.request('output', 'numeric'))
                self.wait_state('QUARANTINE')
                self.completed()
                self.lift()

    def test_failed_or_stale_return(self):
        for fault in ('rollback', 'stale', 'same-instance', 'late-replacement'):
            with self.subTest(fault=fault), self.trial(fault=fault):
                self.hold()
                self.assertEqual(self.request('emergency'), 'QUARANTINE')
                self.completed()
                self.lift()

    def test_driver_death_mid_contact(self):
        with self.trial():
            self.hold()
            self.driver.kill()
            self.assertEqual(self.driver.wait(timeout=2), -signal.SIGKILL)
            self.lift()
            self.check_adopted_client()

    def test_driver_death_with_renewal_queued(self):
        with self.trial():
            self.hold()
            suspend(self.guard)
            previous = self.observe()[2]
            end = time.monotonic() + 0.35
            while self.observe()[2] == previous:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.002)
            self.driver.kill()
            self.assertEqual(self.driver.wait(timeout=2), -signal.SIGKILL)
            self.guard.send_signal(signal.SIGCONT)
            self.lift()
            self.check_adopted_client()

    def test_cleanup_of_stopped_adopted_client(self):
        with self.assertRaisesRegex(RuntimeError, 'simulated harness failure'):
            with self.trial():
                self.hold()
                self.observe('suspend')
                raise RuntimeError('simulated harness failure')
        with self.assertRaises(ChildProcessError):
            os.waitpid(-1, os.WNOHANG)

    def test_lost_or_stalled_guardian(self):
        for sig in (signal.SIGKILL, signal.SIGSTOP):
            with self.subTest(signal=sig), self.trial():
                self.hold()
                self.guard.send_signal(sig)
                self.completed()
                if sig == signal.SIGSTOP:
                    self.pad.emit(MOVE, REPORT)
                    self.assertEqual(ask(self.standby), ['STANDBY', 0])
                    self.assertEqual((self.pad.grabbed, self.pad.leaks), (True, 0))
                    self.guard.send_signal(signal.SIGCONT)
                    self.lift()
                else:
                    self.assertEqual(self.guard.wait(timeout=2), -signal.SIGKILL)
                    with self.assertRaises((EOFError, ConnectionResetError, BrokenPipeError)):
                        self.request('status')  # No restoration evidence.
                    self.contained(0)
                    for read, event in enumerate((MOVE, REPORT, LIFT), 1):
                        self.pad.emit(event)
                        self.contained(read)
                    self.pad.emit(REPORT)
                    self.assertEqual(wait_until(lambda: ask(self.standby), ['RELEASED', 4]), ['RELEASED', 4])
                    self.assertEqual((self.pad.grabbed, self.pad.leaks), (False, 0))

    def contained(self, reads):
        expected = ['DRAINING', reads]
        self.assertEqual(wait_until(lambda: ask(self.standby), expected), expected)
        self.assertEqual((self.pad.grabbed, self.pad.leaks), (True, 0))

    def test_keeper_death_stops_drawing(self):
        with self.trial():
            self.hold()
            reap(self.keeper)
            self.wait_state('QUARANTINE')
            self.completed()
            self.lift()

    def test_lost_or_stalled_rust_client(self):
        for op in ('kill', 'suspend'):
            with self.subTest(fault=op), self.trial():
                self.hold()
                self.observe(op)
                self.completed(-signal.SIGKILL if op == 'kill' else 0)
                self.lift()

    def queue_lift(self):
        self.hold()
        self.assertFalse(self.observe('suspend')[0])
        self.assertTrue(self.request('feed', [LIFT, REPORT]))
        end = time.monotonic() + 0.5
        while not self.observe()[0]:
            self.assertLess(time.monotonic(), end)

    def test_escape_with_rust_and_driver_frozen(self):
        with self.trial():
            self.hold()
            self.observe('suspend')
            suspend(self.driver)
            self.wait_state('DRAW')
            sent = time.monotonic()
            with rescue_console(self.keyboard) as (keys, _, _):
                keys.write(ESCAPE)
                self.wait_state('QUARANTINE')
            self.wait_state('QUARANTINE')
            self.assertLess(time.monotonic() - sent, Guardian.LEASE_SECONDS / 2)
            self.assertEqual(self.request('aborted'), 'escape')
            self.assertIsNone(self.request('route', LIFT))
            self.wait_state('QUARANTINE')
            self.assertIsNone(self.request('route', REPORT))
            self.wait_state('POINTER')
            self.assertIsNone(self.request('acquire'))
            self.assertIsNone(self.driver.poll())
        with self.assertRaises(ChildProcessError):
            os.waitpid(-1, os.WNOHANG)

    @unittest.skipUnless(os.environ.get('DUO_DRAW_X11_LAB') == '1', 'opt-in owned Xvfb')
    def test_owned_x11_rescue(self):
        for fault in ('escape', 'focus', 'helper', 'server', 'intercept', 'frozen'):
            with self.subTest(fault=fault), self.trial(x11=True):
                self.hold()
                if fault == 'frozen':
                    time.sleep(Guardian.LEASE_SECONDS * 1.5)
                else:
                    self.observe('suspend')
                    suspend(self.driver)
                self.wait_state('DRAW')
                deadline = self.request('deadline')
                if fault == 'intercept':
                    self.window('consume')
                    self.wait_state('DRAW')
                    self.assertIsNone(self.request('aborted'))
                self.assertIsNone(self.driver.poll())
                self.window(fault)
                self.wait_state('QUARANTINE')
                expected = {'escape': 'escape', 'focus': 'focus', 'intercept': 'button',
                            'frozen': 'stalled'}.get(fault, 'failure')
                self.assertEqual(self.request('aborted'), expected)
                self.assertEqual(self.request('revoked_by_rescue'), expected)
                self.assertLess(time.monotonic_ns(), deadline)
                if fault != 'frozen':
                    self.assertIsNone(self.driver.poll())
                self.lift()
                self.assertIsNone(self.request('acquire'))

    def find_window(self, title):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            try:
                return str(int(self.xdo('search', '--onlyvisible', '--name', '^' + title + '$')))
            except subprocess.CalledProcessError:
                if self.driver.poll() is not None:
                    break
                time.sleep(0.02)
        self.fail('missing Rust workspace state: ' + title)

    @unittest.skipUnless(os.environ.get('DUO_DRAW_X11_LAB') == '1', 'opt-in owned Xvfb')
    def test_rust_workspace_rescue(self):
        for fault in ('escape', 'button', 'focus', 'stalled'):
            with self.subTest(fault=fault), self.trial(fault, x11='workspace'):
                self.hold()
                self.assertTrue(self.request('feed', [LIFT, REPORT]))
                self.assertTrue(self.request('feed', [(3, 57, 9), (3, 53, 400), (3, 54, 300), REPORT]))
                self.assertEqual(self.find_window('DuoInk'), self.target)
                if fault == 'button':
                    self.xdo('key', 'Tab', 'Tab')  # Past Next character.
                    self.find_window('DuoGuide')
                    self.xdo('key', 'shift+Tab', 'shift+Tab')
                    self.find_window('DuoCancel')
                deadline = self.request('deadline')
                if fault == 'stalled':
                    self.observe('suspend')
                elif fault == 'focus':
                    self.xdo('windowfocus', self.find_window('DuoOther'))
                else:
                    self.xdo('key', 'Escape' if fault == 'escape' else 'space')
                self.wait_state('QUARANTINE')
                self.assertEqual(self.request('aborted'), fault)
                self.assertEqual(self.request('revoked_by_rescue'), fault)
                self.assertLess(time.monotonic_ns(), deadline)
                self.completed()
                self.lift()
                self.assertIsNone(self.request('acquire'))

    @unittest.skipUnless(os.environ.get('DUO_DRAW_X11_LAB') == '1', 'opt-in owned Xvfb')
    def test_two_characters_in_one_window(self):
        with self.trial('sequence', x11='workspace'):
            client = self.rust_pid
            self.draw(PATHS['十'])
            self.assertEqual(self.find_window('DuoFirst'), self.target)
            self.xdo('key', 'ctrl+Return')
            self.assertEqual(self.find_window('DuoNext'), self.target)
            self.wait_state('DRAW')
            self.draw(PATHS['口'])
            self.assertEqual(self.find_window('DuoSecond'), self.target)
            # Same client, still running: only the ink was put aside.
            os.kill(client, 0)
            self.wait_state('DRAW')
            self.xdo('key', 'Escape')
            self.completed()
            self.assertEqual(self.request('revoked_by_rescue'), 'escape')
            self.wait_state('POINTER')

    def test_emergency_with_queued_lift(self):
        with self.trial():
            self.queue_lift()
            self.assertEqual(self.request('emergency'), 'POINTER')
            self.completed()
            self.wait_state('POINTER')

    def test_expired_lift_with_driver_frozen(self):
        with self.trial():
            self.queue_lift()
            suspend(self.driver)
            self.wait_state('POINTER')
            # Driver remains stopped with its endpoint open. Only the guardian
            # deadline can reject the lift when the Rust client resumes.
            with os.fdopen(os.pidfd_open(self.rust_pid), 'rb', buffering=0) as rust:
                signal.pidfd_send_signal(rust.fileno(), signal.SIGCONT)
                self.assertTrue(select.select([rust], [], [], 2)[0])
            self.driver.send_signal(signal.SIGCONT)
            self.completed()

    def test_drop_cancels_incomplete_ink(self):
        with self.trial():
            self.hold()
            self.assertIsNone(self.request('feed', [(3, 53, 200), (0, 3, 0)]))
            self.completed()
            self.lift()


if __name__ == '__main__':
    if sys.argv[1] == 'driver':
        driver(*sys.argv[2:])
    else:
        enable_subreaper()
        BINARY = sys.argv.pop()
        unittest.main(defaultTest='RuntimeTrials')
