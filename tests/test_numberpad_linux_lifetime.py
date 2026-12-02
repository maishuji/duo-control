import queue
import socket
import unittest
from threading import Event

from integrations.numberpad.linux_lifetime import (
    NETLINK_KOBJECT_UEVENT,
    LinuxInputLifetimeMonitor,
)
from integrations.numberpad.source_identity import DeviceIdentity


KEYBOARD = DeviceIdentity(
    "/dev/input/event9", "/sys/devices/platform/keyboard/input/input20",
    "keyboard", 3, 1, 2, 120, 13, 73,
)
TOUCHPAD = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/platform/touchpad/input/input19",
    "touchpad", 3, 1, 2, 119, 13, 72,
)


class FakeSocket:
    def __init__(self, *args):
        self.args = args
        self.events = queue.Queue()
        self.closed = Event()
        self.bound = None
        self.timeout = None
        self.options = []

    def setsockopt(self, *args):
        self.options.append(args)

    def bind(self, address):
        self.bound = address

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, size):
        if self.closed.is_set():
            raise OSError("socket closed")
        try:
            return self.events.get(timeout=self.timeout)
        except queue.Empty as error:
            raise socket.timeout from error

    def close(self):
        self.closed.set()

    def emit(self, event):
        self.events.put(event)


class LinuxInputLifetimeMonitorTests(unittest.TestCase):
    def monitor(self):
        sockets = []
        retired = Event()
        def socket_factory(*args):
            listener = FakeSocket(*args)
            sockets.append(listener)
            return listener
        monitor = LinuxInputLifetimeMonitor(
            (KEYBOARD, TOUCHPAD), retired.set, socket_factory=socket_factory)
        return monitor, sockets, retired

    def test_subscribes_before_worker_and_retires_on_selected_child_removal(self):
        monitor, sockets, retired = self.monitor()
        self.assertTrue(monitor.start())
        listener = sockets[0]
        self.assertEqual(listener.args, (socket.AF_NETLINK, socket.SOCK_DGRAM,
                                         NETLINK_KOBJECT_UEVENT))
        self.assertEqual(listener.bound, (0, 1))
        listener.emit(b"add@/devices/unrelated\x00ACTION=add\x00DEVPATH=/devices/unrelated\x00SUBSYSTEM=input\x00")
        listener.emit(b"remove@/devices/platform/keyboard/input/input20/event9\x00ACTION=remove\x00DEVPATH=/devices/platform/keyboard/input/input20/event9\x00SUBSYSTEM=input\x00")
        self.assertTrue(retired.wait(1))
        self.assertTrue(monitor.retired)
        self.assertTrue(monitor.stop(1))
        self.assertFalse(monitor.start())

    def test_watch_all_mode_retires_on_any_input_hotplug(self):
        sockets = []
        retired = Event()
        monitor = LinuxInputLifetimeMonitor(
            (KEYBOARD, TOUCHPAD), retired.set, watch_all_input=True,
            socket_factory=lambda *args: sockets.append(FakeSocket(*args)) or sockets[-1],
        )
        self.assertTrue(monitor.start())
        sockets[0].emit(b"add@/devices/platform/new-keyboard/input/input31\x00ACTION=add\x00DEVPATH=/devices/platform/new-keyboard/input/input31\x00SUBSYSTEM=input\x00")
        self.assertTrue(retired.wait(1))
        self.assertTrue(monitor.retired)
        self.assertTrue(monitor.stop(1))

    def test_addition_at_selected_path_also_retires_old_lifetime(self):
        monitor, sockets, retired = self.monitor()
        self.assertTrue(monitor.start())
        sockets[0].emit(b"add@/devices/platform/touchpad/input/input19\x00ACTION=add\x00DEVPATH=/devices/platform/touchpad/input/input19\x00SUBSYSTEM=input\x00")
        self.assertTrue(retired.wait(1))
        self.assertTrue(monitor.retired)
        self.assertTrue(monitor.stop(1))

    def test_monitor_failure_or_malformed_uevent_retires_fail_closed(self):
        monitor, sockets, retired = self.monitor()
        self.assertTrue(monitor.start())
        sockets[0].emit(b"not-an-input-uevent")
        self.assertTrue(retired.wait(1))
        self.assertTrue(monitor.retired)
        self.assertTrue(monitor.stop(1))

    def test_stop_before_matching_event_is_clean_and_not_retired(self):
        monitor, _, retired = self.monitor()
        self.assertTrue(monitor.start())
        self.assertTrue(monitor.stop(1))
        self.assertFalse(monitor.retired)
        self.assertFalse(retired.is_set())
        self.assertFalse(monitor.start())

    def test_duplicate_and_untrusted_device_paths_are_rejected(self):
        with self.assertRaises(ValueError):
            LinuxInputLifetimeMonitor((KEYBOARD, KEYBOARD), lambda: None)
        monitor, _, _ = self.monitor()
        for event in (
            b"remove@/devices/x\x00ACTION=remove\x00ACTION=add\x00DEVPATH=/devices/x\x00SUBSYSTEM=input\x00",
            b"remove@/devices/x\x00ACTION=remove\x00DEVPATH=/devices/../x\x00SUBSYSTEM=input\x00",
        ):
            with self.subTest(event=event), self.assertRaises(ValueError):
                monitor._fields(event)


if __name__ == "__main__":
    unittest.main()
