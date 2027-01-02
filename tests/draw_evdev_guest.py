"""Keeper scenarios on a virtual evdev touchpad. Runs only inside draw_evdev_vm.py.

On a normal desktop this would create an input device that the session could
react to, so it refuses to start without the disposable VM's kernel argument.
"""
import errno
import fcntl
import glob
import os
import select
import signal
import struct
import unittest

import test_numberpad_draw_keeper as shared
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.draw_guardian import PadSnapshot
from integrations.numberpad.draw_trial import EVIOCGRAB
from integrations.numberpad.linux_contacts import BorrowedContactReader
from test_numberpad_draw_keeper import LIFT, REPORT, ask

GUEST = 'duo_draw_evdev_guest=1'
EVENT = struct.Struct('@qqHHi')
BUTTON = 272


def require_guest():
    with open('/proc/cmdline', encoding='ascii') as cmdline:
        if GUEST not in cmdline.read().split():
            raise SystemExit('refusing to create an input device outside the disposable VM')


class Queue:
    """evdev queues events on the same open file as the grab."""

    def __init__(self, node):
        self.node = node

    def fileno(self):
        return self.node

    def close(self):
        pass


class EvdevDevice:
    """A two-slot uinput touchpad and one competing evdev client."""

    @classmethod
    def create(cls, _path):
        require_guest()
        self = cls()
        self.uinput = fd = os.open('/dev/uinput', os.O_WRONLY | os.O_NONBLOCK)
        for request, values in ((0x40045564, (0, 1, 3)), (0x40045565, (BUTTON,)), (0x40045567, (47, 53, 54, 57))):
            for value in values:  # Event types, keys, then absolute axes.
                fcntl.ioctl(fd, request, value)
        for axis, low, high in ((47, 0, 1), (53, 0, 1000), (54, 0, 1000), (57, 0, 65535)):
            fcntl.ioctl(fd, 0x401c5504, struct.pack('@H2x6i', axis, 0, low, high, 0, 0, 0))
        fcntl.ioctl(fd, 0x405c5503, struct.pack('@4H80sI', 3, 1, 1, 1, b'duo-draw-virtual-pad', 0))
        fcntl.ioctl(fd, 0x5501)
        name = bytearray(64)
        fcntl.ioctl(fd, 0x8040552c, name)
        event, = glob.glob('/sys/class/input/%s/event*' % name.split(b'\0')[0].decode())
        self.path = path = '/dev/input/' + os.path.basename(event)
        self.node = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        self.rival = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        self.queue = Queue(self.node)
        self.seen = 0
        return self

    def emit(self, *events):
        for event in events:
            os.write(self.uinput, EVENT.pack(0, 0, *event))

    @property
    def leaks(self):
        while select.select([self.rival], [], [], 0)[0]:
            self.seen += len(os.read(self.rival, 64 * EVENT.size)) // EVENT.size
        return self.seen

    @property
    def grabbed(self):
        try:
            fcntl.ioctl(self.rival, EVIOCGRAB, 1)
        except OSError as error:
            if error.errno == errno.EBUSY:  # Another client holds the grab.
                return True
            raise
        fcntl.ioctl(self.rival, EVIOCGRAB, 0)
        return False

    def hand_over(self):
        os.close(self.node)

    def forget(self):
        """Count only leaks that happen after this point."""
        self.seen -= self.leaks

    def remove(self):
        fcntl.ioctl(self.uinput, 0x5502)
        os.close(self.uinput)
        self.uinput = None

    def close(self):
        os.close(self.rival)
        if self.uinput is not None:
            self.remove()


class EvdevPad(shared.SharedPad):
    """The inherited evdev client, read through the project's contact reader."""

    def __init__(self, node):
        super().__init__(node, Queue(node))
        self.contacts = BorrowedContactReader(2, lambda fd, request, arg, mutate=True:
                                              fcntl.ioctl(fd, request, arg, mutate))

    @property
    def present(self):
        try:
            self.contacts.read_current_slot(self.node)
        except OSError as error:
            return error.errno != errno.ENODEV
        return True

    def owns(self, client):
        return super().owns(client) and self.present

    def read(self):
        self.reads += 1
        return EVENT.unpack(os.read(self.node, EVENT.size))[2:]

    def snapshot(self):
        slots = self.contacts.read_slots(self.node)
        keys = self.contacts.read_keys(self.node)
        down = frozenset(i for i in range(len(keys) * 8) if keys[i // 8] & (1 << (i % 8)))
        return PadSnapshot(self.lifetime, self.reads, self.contacts.read_current_slot(self.node),
                           tuple(slots), down, self.drained and self.empty())

    def grab(self, _client):
        try:
            fcntl.ioctl(self.node, EVIOCGRAB, 1)
        except OSError:
            raise SliceRefused('exclusive acquisition unavailable') from None
        self.grabbed = True
        self.generation += 1
        return self.generation

    def release(self, _client, evidence):
        if not evidence.idle or not self.current(evidence):
            return False
        try:
            fcntl.ioctl(self.node, EVIOCGRAB, 0)
        except OSError as error:
            if error.errno != errno.EINVAL:  # This client holds no grab.
                raise
        self.grabbed = False
        return True


def guardian_role(*fds):
    shared.open_pad = lambda node, _queue: EvdevPad(node)
    shared.guardian_role(*fds)


def keeper_role(*fds):
    shared.open_pad = lambda node, _queue: EvdevPad(node)
    shared.keeper_role(*fds)


class EvdevGuardianLossTests(shared.GuardianLossTests):
    DEVICE = EvdevDevice
    QUEUED = 2  # The kernel delivers only complete reports.

    def test_rival_receives_input_without_a_grab(self):
        self.pad.emit((3, 57, 5), REPORT)
        self.assertEqual(self.pad.leaks, 2)

    def test_held_button_keeps_the_grab(self):
        self.hold()
        self.pad.emit((1, BUTTON, 1), REPORT)
        self.kill(self.guardian)
        self.pad.emit(LIFT, REPORT)
        self.assert_contained()
        self.pad.emit((1, BUTTON, 0), REPORT)
        self.assert_returned()

    def test_dropped_reports_and_a_second_finger_keep_the_grab(self):
        self.hold()
        self.kill(self.guardian)
        self.assert_contained()
        self.keeper.send_signal(signal.SIGSTOP)
        os.waitid(os.P_PID, self.keeper.pid, os.WSTOPPED)
        self.pad.emit((3, 47, 1), (3, 57, 9), REPORT, (3, 47, 0))
        for x in range(1000):  # Overflow the real client buffer.
            self.pad.emit((3, 53, x), REPORT)
        self.pad.emit(LIFT, REPORT)
        self.keeper.send_signal(signal.SIGCONT)
        self.assert_contained()
        self.assertLess(ask(self.keeper_control)[1], 1000)  # Reports really were lost.
        self.pad.emit((3, 47, 1), LIFT, REPORT)
        self.assert_returned()


if __name__ == '__main__':
    require_guest()
    shared.ROLES = 'draw_evdev_guest'
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(EvdevGuardianLossTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    passed = result.wasSuccessful() and result.testsRun == 9 and not result.skipped
    print('DUO-EVDEV-RESULT', 'PASS' if passed else 'FAIL', result.testsRun, flush=True)
