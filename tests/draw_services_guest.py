"""Guardian and keeper as separate systemd services. Runs only inside draw_evdev_vm.py.

The service manager stores a copy of the open pad for the keeper. PID 1 then
holds the grab while both processes are dead and hands it to the next keeper.
These units are a test fixture, not an installable launcher.
"""
from contextlib import contextmanager
import errno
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

from draw_evdev_guest import EvdevDevice, EvdevPad, require_guest
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import Guardian, State
from integrations.numberpad.draw_keeper import Keeper, KeeperState
from test_numberpad_draw_keeper import DOWN, LIFT, MOVE, REPORT, wait_until

RUN = Path('/run/duo')
KEEPER, GUARDIAN = 'duo-keeper.service', 'duo-guardian.service'


def notify(message, *fds):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.connect(os.environ['NOTIFY_SOCKET'])
        socket.send_fds(sock, [message.encode()], fds)


def barrier():
    """Return once the service manager has processed earlier messages."""
    reader, writer = os.pipe()
    try:
        notify('BARRIER=1', writer)
        os.close(writer)
        waiter = select.poll()
        waiter.register(reader, 0)
        if not waiter.poll(5000):
            raise TimeoutError('service manager did not confirm')
    finally:
        os.close(reader)


def require_stored(count):
    """A full or disabled store drops copies without telling the service."""
    barrier()
    if ('DUO_UNCHECKED_STORE' not in os.environ
            and systemctl('show', '-P', 'NFileDescriptorStore', KEEPER) != str(count)):
        raise SystemExit('unexpected stored copies; refusing to arm')


def publish(name, *values):
    temporary = RUN / (name + '.new')
    temporary.write_text(json.dumps([os.getpid(), *values]))
    temporary.rename(RUN / name)


def stop_flag():
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    return stopping


class ServicePad(EvdevPad):
    def release(self, client, evidence):
        if (RUN / 'fail-release').exists():
            raise OSError(errno.EIO, 'simulated release failure')
        return super().release(client, evidence)


def alive(last=[0.0]):
    """Tell the manager that the event loop still turns."""
    now = time.monotonic()
    if now - last[0] >= 0.5:
        last[0] = now
        notify('WATCHDOG=1')


def hold(node, pidfd, server, stopping, link, unverified):
    """Keep one shared pad until it is released or removed. Return False to stop instead."""
    pad = ServicePad(node)
    keeper = Keeper(pad, None, pidfd)
    if unverified:  # An earlier keeper already gave up on this pad.
        keeper.give_up()
    while keeper.state not in (KeeperState.RELEASED, KeeperState.REMOVED):
        alive()
        sources = [server] + ([pad.queue] if keeper.may_read() else []) + ([link] if link else [])
        ready = select.select(sources, [], [], 0.01)[0]
        if server in ready:  # One pad, one session.
            with server.accept()[0] as other:
                try:
                    other.send(b'B')
                except OSError:
                    pass
        if link in ready:  # Before any release, which the guardian may rule out.
            try:
                message = link.recv(1)
            except OSError:
                message = b''
            if message == b'R':
                break
            if message == b'U':
                keeper.give_up()
            link = None  # Only the pidfd proves guardian exit.
        elif pad.queue in ready:
            try:
                keeper.discard(pad.read())
            except (OSError, SliceRefused):
                keeper.give_up()
        keeper.tick()
        if keeper.state == KeeperState.UNKNOWN:
            if not unverified:  # A restarted keeper must not try again.
                unverified = True
                with open('/dev/null', 'rb') as mark:
                    notify('FDSTORE=1\nFDPOLL=0\nFDNAME=unverified', mark.fileno())
                    barrier()
            if stopping:  # Waiting longer cannot help. A full stop closes every copy.
                return False
        backlog = keeper.state == KeeperState.DRAINING and not keeper.ready
        publish('keeper', 'BACKLOG' if backlog else keeper.state.name, pad.reads)
    return True


def clear(stored):
    for name in ('pad', 'guardian', 'unverified'):
        notify('FDSTOREREMOVE=1\nFDNAME=' + name)
    for fd in stored.values():
        os.close(fd)
    stored.clear()
    barrier()


def arm(server, stored):
    """Store one guardian's pad, then allow it to grab. Return its link, or None."""
    link = server.accept()[0]
    try:
        link.settimeout(1)
        _, fds, _, _ = socket.recv_fds(link, 1, 2)
        if len(fds) != 2:
            raise ConnectionError('guardian left before sending its pad')
        # A leftover entry would take the pad's place and still pass the count.
        require_stored(0)
        stored.update(zip(('pad', 'guardian'), fds))
        # Store the watch first: a stored pad must always come with it. A dead
        # guardian must not make the manager drop its pidfd, a removed pad should.
        for name, option in (('guardian', 'FDPOLL=0\n'), ('pad', '')):
            notify('FDSTORE=1\n' + option + 'FDNAME=' + name, stored[name])
            if (RUN / 'crash').exists():  # Die between the two entries.
                (RUN / 'crash').unlink()
                barrier()
                os.kill(os.getpid(), signal.SIGKILL)
        require_stored(2)
        own = os.pidfd_open(os.getpid())
        try:
            socket.send_fds(link, [b'A'], [own])
        finally:
            os.close(own)
        return link
    except OSError:  # The guardian is gone. Without the answer it never grabbed.
        link.close()
        return None


def keeper_service():
    stopping = stop_flag()
    names = os.environ.get('LISTEN_FDNAMES', '').split(':')
    stored = {name: 3 + index for index, name in enumerate(names) if name}
    path = RUN / 'keeper.sock'
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(str(path))
        server.listen(1)
        notify('READY=1')
        link = None
        while True:
            if 'pad' in stored:
                if not hold(stored['pad'], stored['guardian'], server, stopping, link, 'unverified' in stored):
                    return
                if link:
                    link.close()
            clear(stored)
            publish('keeper', 'IDLE', 0)
            while not select.select([server], [], [], 0.01)[0]:
                alive()
                if stopping:
                    return
            link = arm(server, stored)
            if link is None:
                clear(stored)


def guardian_service():
    stopping = stop_flag()
    node = os.open((RUN / 'pad').read_text(), os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as link:
        link.settimeout(5)
        own = os.pidfd_open(os.getpid())
        try:
            link.connect(str(RUN / 'keeper.sock'))
            socket.send_fds(link, [b'G'], [node, own])
            answer, fds, _, _ = socket.recv_fds(link, 1, 1)
        except OSError:
            answer = b''  # A busy keeper may close the link before reading.
        os.close(own)
        if answer != b'A':
            raise SystemExit('keeper is busy or not armed')
        if (RUN / 'crash-guardian').exists():
            os.kill(os.getpid(), signal.SIGKILL)  # Armed, but nothing is grabbed yet.
        pad = ServicePad(node)
        owner = Guardian(pad, keeper_pidfd=fds[0])
        generation = owner.acquire()
        owner.ack(generation)
        publish('guardian', owner.state.name, 0)
        notify('READY=1')
        while owner.state not in (State.POINTER, State.UNKNOWN):
            alive()
            if select.select([pad.queue], [], [], 0.01)[0]:
                try:
                    owner.route(pad.read())
                except OSError:
                    owner.invalidate()
            if stopping:
                owner.revoke()
            elif owner.state == State.DRAW:
                owner.ack(generation)  # Stand in for a healthy policy process.
            owner.tick()
            publish('guardian', owner.state.name, pad.reads)
        # Otherwise the keeper drains after this process exits.
        message = b'R' if owner.state == State.POINTER else b'U' if owner.release_unverified else None
        if message:
            try:
                link.send(message)
            except OSError:
                pass  # The keeper was lost, and its replacement has no link.


def systemctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, timeout=40, capture_output=True, text=True).stdout.strip()


class ServiceTests(unittest.TestCase):
    def connect(self):
        self.pad = EvdevDevice.create(None)
        self.pad.hand_over()
        (RUN / 'pad').write_text(self.pad.path)
        self.addCleanup(self.clean)

    def setUp(self):
        self.connect()
        self.begin()

    def begin(self, events=4):
        systemctl('start', GUARDIAN)
        self.assertEqual(self.guard()[1], 'DRAW')
        self.assertEqual(wait_until(lambda: self.keep()[1:], ['STANDBY', 0]), ['STANDBY', 0])
        self.pad.emit(*DOWN)
        self.assertEqual(wait_until(lambda: self.guard()[1:], ['DRAW', events]), ['DRAW', events])

    def clean(self):
        systemctl('stop', '--no-block', KEEPER, GUARDIAN)
        systemctl('kill', '-s', 'KILL', KEEPER, GUARDIAN, check=False)
        systemctl('stop', KEEPER, GUARDIAN)
        systemctl('reset-failed', check=False)
        self.pad.close()
        for name in ('keeper', 'guardian', 'crash', 'crash-guardian', 'fail-release'):
            (RUN / name).unlink(missing_ok=True)

    @staticmethod
    def guard():
        return json.loads((RUN / 'guardian').read_text())

    @staticmethod
    def keep():
        return json.loads((RUN / 'keeper').read_text())

    def kill_both(self):
        pids = self.guard()[0], self.keep()[0]
        for sig in (signal.SIGSTOP, signal.SIGKILL):  # Neither can react to the other.
            for pid in pids:
                os.kill(pid, sig)
        return pids[1]

    def assert_blocked(self):
        self.assertTrue(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)

    def wait_state(self, state, timeout=5):
        self.assertEqual(wait_until(lambda: self.keep()[1], state, timeout), state)

    def wait_inactive(self, unit, timeout=5):
        active = lambda: systemctl('show', '-P', 'ActiveState', unit) in ('active', 'deactivating')
        self.assertFalse(wait_until(active, False, timeout))

    def refused(self):
        with self.assertRaises(subprocess.CalledProcessError):
            systemctl('start', GUARDIAN)

    def wait_keeper(self, old, state='DRAINING', timeout=5):
        self.assertEqual(wait_until(lambda: self.keep()[0] != old and self.keep()[1] == state, True, timeout), True)
        self.assert_blocked()

    def assert_returned(self):
        self.assertEqual(wait_until(lambda: self.keep()[1], 'IDLE'), 'IDLE')
        self.assertFalse(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)
        self.pad.emit((3, 57, 99), REPORT)
        self.assertEqual(self.pad.leaks, 2)

    def test_losing_both_services_keeps_input_blocked(self):
        old = self.kill_both()
        for x in range(200, 400):  # Cover the whole restart.
            self.pad.emit((3, 53, x), REPORT)
            self.assert_blocked()
            time.sleep(0.002)
        self.wait_keeper(old)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    @contextmanager
    def disabled_store(self, extra=''):
        self.doCleanups()
        drop_in = Path('/run/systemd/system', KEEPER + '.d')
        drop_in.mkdir(parents=True)
        (drop_in / 'store.conf').write_text('[Service]\nFileDescriptorStoreMax=0\n' + extra)
        systemctl('daemon-reload')
        try:
            yield
        finally:
            (drop_in / 'store.conf').unlink()
            drop_in.rmdir()
            systemctl('daemon-reload')

    def test_without_the_stored_copy_both_losses_leak(self):
        with self.disabled_store('Environment=DUO_UNCHECKED_STORE=1\n'):
            self.setUp()
            self.kill_both()
            self.assertFalse(wait_until(lambda: self.pad.grabbed, False))
            self.pad.emit(MOVE, REPORT)
            self.assertEqual(self.pad.leaks, 2)

    def test_drawing_is_refused_if_the_copy_was_not_stored(self):
        with self.disabled_store():
            self.connect()
            with self.assertRaises(subprocess.CalledProcessError):
                systemctl('start', GUARDIAN)
            self.assertFalse(self.pad.grabbed)
            self.assertFalse((RUN / 'guardian').exists())

    def test_lift_during_the_outage_needs_one_more_touch(self):
        old = self.kill_both()
        self.pad.emit(LIFT, REPORT)  # No process is there to see it.
        self.wait_keeper(old)
        time.sleep(0.1)
        self.assertEqual(self.keep()[1], 'DRAINING')
        self.assert_blocked()
        self.pad.emit((3, 57, 9), REPORT, LIFT, REPORT)
        self.assert_returned()

    def test_leftover_entry_cannot_replace_the_stored_pad(self):
        self.doCleanups()
        self.connect()
        (RUN / 'crash').touch()
        with self.assertRaises(subprocess.CalledProcessError):
            systemctl('start', GUARDIAN)
        self.assertFalse(self.pad.grabbed)
        self.begin()
        old = self.kill_both()
        self.wait_keeper(old)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_repeated_keeper_loss_never_releases(self):
        old = self.kill_both()
        for _ in range(12):  # More than the default start limit.
            self.wait_keeper(old)
            old = self.keep()[0]
            os.kill(old, signal.SIGKILL)
            self.pad.emit((3, 53, 100 + old % 500), REPORT)
            self.assert_blocked()
        self.wait_keeper(old)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_restarted_keeper_does_not_read_beside_a_frozen_guardian(self):
        guardian, old = self.guard()[0], self.keep()[0]
        os.kill(guardian, signal.SIGSTOP)
        os.kill(old, signal.SIGKILL)
        self.wait_keeper(old, 'STANDBY')
        self.pad.emit(MOVE, REPORT)
        time.sleep(0.1)
        self.assertEqual(self.keep()[1:], ['STANDBY', 0])
        os.kill(guardian, signal.SIGCONT)
        self.assertEqual(wait_until(lambda: self.guard()[1], 'QUARANTINE'), 'QUARANTINE')
        self.assert_blocked()
        self.pad.emit(LIFT, REPORT)
        self.assertEqual(wait_until(lambda: self.guard()[1], 'POINTER'), 'POINTER')
        self.assertFalse(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)

    def test_manager_reexecution_keeps_the_stored_copy(self):
        systemctl('daemon-reexec')
        self.assert_blocked()
        old = self.kill_both()
        self.wait_keeper(old)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_memory_kill_of_both_services(self):
        old = self.keep()[0]
        groups = [Path('/sys/fs/cgroup/system.slice', unit) for unit in (GUARDIAN, KEEPER)]
        for group in groups:
            (group / 'memory.max').write_text('1M')
        end = time.monotonic() + 5
        while time.monotonic() < end and not (self.keep()[0] != old and self.keep()[1] == 'DRAINING'):
            self.assert_blocked()
            # A new keeper may reuse the limited group until the limit is lifted.
            if systemctl('show', '-P', 'NRestarts', KEEPER) != '0':
                for group in groups:
                    if group.exists():
                        (group / 'memory.max').write_text('max')
        self.assertEqual(systemctl('show', '-P', 'Result', GUARDIAN), 'oom-kill')
        self.wait_keeper(old)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_stopping_both_services_waits_for_the_lift(self):
        systemctl('stop', '--no-block', KEEPER, GUARDIAN)
        self.assertEqual(wait_until(lambda: self.guard()[1], 'QUARANTINE'), 'QUARANTINE')
        self.pad.emit(MOVE, REPORT)
        time.sleep(0.2)
        self.assert_blocked()
        self.pad.emit(LIFT, REPORT)
        for unit in (GUARDIAN, KEEPER):
            state = lambda: systemctl('show', '-P', 'ActiveState', unit)
            self.assertEqual(wait_until(state, 'inactive', 5), 'inactive')
        self.assertFalse(self.pad.grabbed)
        self.assertEqual(self.pad.leaks, 0)

    def test_removed_pad_ends_the_session_once(self):
        self.pad.remove()
        self.wait_inactive(GUARDIAN)
        self.wait_state('IDLE')
        time.sleep(0.5)  # A crash loop would show here.
        self.assertEqual(systemctl('show', '-P', 'NRestarts', KEEPER), '0')
        self.assertEqual(systemctl('show', '-P', 'NFileDescriptorStore', KEEPER), '0')
        self.doCleanups()
        self.setUp()  # A new pad works.

    def test_pad_removed_during_the_outage(self):
        old = self.kill_both()
        self.pad.remove()
        self.assertTrue(wait_until(lambda: self.keep()[0] != old and self.keep()[1] == 'IDLE', True, 5))
        time.sleep(0.5)
        self.assertEqual(systemctl('show', '-P', 'NRestarts', KEEPER), '1')
        self.assertEqual(systemctl('show', '-P', 'NFileDescriptorStore', KEEPER), '0')

    def test_frozen_guardian_is_replaced_by_the_keeper(self):
        os.kill(self.guard()[0], signal.SIGSTOP)
        self.pad.emit(MOVE, REPORT)
        self.wait_state('DRAINING', 8)
        self.assertEqual(systemctl('show', '-P', 'Result', GUARDIAN), 'watchdog')
        self.assert_blocked()
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_frozen_keeper_is_restarted(self):
        os.kill(self.guard()[0], signal.SIGKILL)
        self.wait_state('DRAINING')
        old = self.keep()[0]
        os.kill(old, signal.SIGSTOP)
        self.wait_keeper(old, timeout=8)
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()

    def test_forced_stop_returns_the_pad_with_a_finger_down(self):
        started = time.monotonic()
        # The slow order, as in a shutdown: the keeper waits for the guardian.
        systemctl('stop', '--no-block', GUARDIAN, KEEPER)
        time.sleep(2)
        self.assert_blocked()
        self.assertFalse(wait_until(lambda: self.pad.grabbed, False, 12))
        elapsed = time.monotonic() - started
        for unit in (GUARDIAN, KEEPER):
            self.wait_inactive(unit)
        self.assertEqual(self.pad.leaks, 0)
        self.pad.emit(MOVE, REPORT)
        self.assertEqual(self.pad.leaks, 2)
        self.assertGreater(elapsed, 7)  # Both timeouts, one after the other.

    def test_unverified_release_survives_a_keeper_restart(self):
        (RUN / 'fail-release').touch()
        os.kill(self.guard()[0], signal.SIGKILL)
        self.wait_state('DRAINING')
        self.pad.emit(LIFT, REPORT)
        self.wait_state('UNKNOWN')
        self.assert_blocked()
        (RUN / 'fail-release').unlink()  # A retry would now succeed.
        old = self.keep()[0]
        os.kill(old, signal.SIGKILL)
        self.wait_keeper(old, 'UNKNOWN')
        self.pad.emit((3, 57, 9), REPORT, LIFT, REPORT)
        time.sleep(0.2)
        self.assertEqual(self.keep()[1:], ['UNKNOWN', 0])
        self.assert_blocked()
        self.refused()
        systemctl('stop', KEEPER, GUARDIAN)  # A full stop is the way out.
        self.assertFalse(self.pad.grabbed)
        self.begin(2)

    def test_unverified_guardian_release_is_not_retried(self):
        (RUN / 'fail-release').touch()
        self.pad.emit(LIFT, REPORT)
        systemctl('stop', '--no-block', GUARDIAN)
        self.wait_inactive(GUARDIAN)
        self.wait_state('UNKNOWN')
        (RUN / 'fail-release').unlink()
        self.pad.emit((3, 57, 9), REPORT, LIFT, REPORT)
        time.sleep(0.2)
        self.assertEqual(self.keep()[1], 'UNKNOWN')
        self.assert_blocked()

    def test_new_request_is_refused_while_the_keeper_drains(self):
        os.kill(self.guard()[0], signal.SIGKILL)
        self.wait_state('DRAINING')
        self.wait_inactive(GUARDIAN)
        keeper, started = self.keep()[0], time.monotonic()
        self.refused()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.keep()[:2], [keeper, 'DRAINING'])
        self.assert_blocked()
        self.pad.emit(LIFT, REPORT)
        self.assert_returned()
        self.pad.emit(LIFT, REPORT)
        self.pad.forget()
        self.begin(2)  # The kernel drops coordinates that did not change.

    def test_guardian_dies_before_it_grabs(self):
        self.doCleanups()
        self.connect()
        (RUN / 'crash-guardian').touch()
        self.refused()
        (RUN / 'crash-guardian').unlink()
        self.assertFalse(self.pad.grabbed)
        self.wait_state('DRAINING')
        self.pad.emit((3, 57, 9), REPORT, LIFT, REPORT)  # Nothing was held back.
        self.wait_state('IDLE')
        self.pad.forget()
        self.begin()

    def test_services_are_outside_the_requesting_session(self):
        groups = {Path('/proc', str(pid), 'cgroup').read_text().strip()
                  for pid in (self.guard()[0], self.keep()[0])}
        self.assertEqual(groups, {'0::/system.slice/' + GUARDIAN, '0::/system.slice/' + KEEPER})


UNITS = {
    KEEPER: '''[Unit]
DefaultDependencies=no
StartLimitIntervalSec=0
[Service]
Type=notify
ExecStart=/usr/bin/python3 -B tests/draw_services_guest.py keeper
Restart=always
RestartSec=100ms
FileDescriptorStoreMax=3
WatchdogSec=5
WatchdogSignal=SIGKILL
TimeoutStopSec=5
''',
    GUARDIAN: '''[Unit]
DefaultDependencies=no
Wants=duo-keeper.service
After=duo-keeper.service
[Service]
Type=notify
ExecStart=/usr/bin/python3 -B tests/draw_services_guest.py guardian
TimeoutStartSec=10
WatchdogSec=3
WatchdogSignal=SIGKILL
TimeoutStopSec=3
''',
    'duo-test.service': '''[Unit]
DefaultDependencies=no
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -B tests/draw_services_guest.py test
ExecStopPost=/usr/bin/systemctl poweroff -ff
''',
}
COMMON = '''WorkingDirectory=/repo
Environment=PYTHONPATH=tests:.
RuntimeDirectory=duo
RuntimeDirectoryPreserve=yes
StandardOutput=file:/dev/ttyS0
StandardError=inherit
'''


def install(root):
    """Write the fixture units into a guest image, never into the host."""
    units = Path(root, 'etc/systemd/system')
    units.mkdir(parents=True)
    for name, text in UNITS.items():
        (units / name).write_text(text + COMMON)
    (units / 'default.target').write_text(
        '[Unit]\nDefaultDependencies=no\nWants=duo-test.service\n')


if __name__ == '__main__':
    require_guest()
    if sys.argv[1] == 'keeper':
        keeper_service()
    elif sys.argv[1] == 'guardian':
        guardian_service()
    else:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ServiceTests)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        passed = result.wasSuccessful() and result.testsRun == 20 and not result.skipped
        print('DUO-EVDEV-RESULT', 'PASS' if passed else 'FAIL', result.testsRun, flush=True)
