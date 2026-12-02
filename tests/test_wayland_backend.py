import unittest

from integrations.numberpad.wayland_backend import (
    WaylandKeymapError,
    WaylandKeymapMonitor,
    WaylandKeymapSnapshot,
    WaylandSeatBinding,
)


BINDING = WaylandSeatBinding("instance", "lifetime", "client-1", "seat-0")


def snapshot(generation=1, *, binding=BINDING, fingerprint=None):
    return WaylandKeymapSnapshot(
        binding.instance, binding.lifetime, binding.client, binding.seat,
        generation, fingerprint or ("a" * 64), (("Num1", (2,)),), 10.0 + generation,
    )


class FakeWaylandSource:
    def __init__(self, snapshots=()):
        self.snapshots = list(snapshots)
        self.started = 0
        self.closed = 0

    def start(self, *, timeout):
        self.started += 1
        return self.snapshots.pop(0)

    def wait_for_change(self, *, timeout):
        return self.snapshots.pop(0) if self.snapshots else None

    def close(self):
        self.closed += 1


class WaylandBackendTests(unittest.TestCase):
    def test_selected_source_publishes_only_bound_generations(self):
        source = FakeWaylandSource([snapshot(), snapshot(2, fingerprint="b" * 64)])
        monitor = WaylandKeymapMonitor(BINDING, source=source)
        self.assertEqual(monitor.start().generation, 1)
        self.assertEqual(monitor.next_snapshot().generation, 2)
        self.assertEqual(monitor.current.fingerprint, "b" * 64)
        monitor.close()
        self.assertEqual(source.closed, 1)

    def test_stale_or_cross_seat_snapshot_retires_stream(self):
        stale = FakeWaylandSource([snapshot(), snapshot(1)])
        monitor = WaylandKeymapMonitor(BINDING, source=stale)
        monitor.start()
        with self.assertRaisesRegex(WaylandKeymapError, "generation"):
            monitor.next_snapshot()
        self.assertEqual(stale.closed, 1)
        with self.assertRaises(WaylandKeymapError):
            _ = monitor.current

        other = WaylandSeatBinding("instance", "lifetime", "client-2", "seat-0")
        crossed = FakeWaylandSource([snapshot(1, binding=other)])
        monitor = WaylandKeymapMonitor(BINDING, source=crossed)
        with self.assertRaisesRegex(WaylandKeymapError, "binding"):
            monitor.start()
        self.assertEqual(crossed.closed, 1)

    def test_session_loss_is_terminal_and_does_not_restart(self):
        source = FakeWaylandSource([snapshot()])
        monitor = WaylandKeymapMonitor(BINDING, source=source)
        monitor.start()
        monitor.session_lost("compositor disconnected")
        self.assertEqual(monitor.retirement_reason, "compositor disconnected")
        self.assertEqual(source.closed, 1)
        with self.assertRaisesRegex(WaylandKeymapError, "unavailable"):
            monitor.next_snapshot()
        with self.assertRaisesRegex(WaylandKeymapError, "restarted"):
            monitor.start()

    def test_malformed_source_and_invalid_timeout_fail_closed(self):
        source = FakeWaylandSource([object()])
        monitor = WaylandKeymapMonitor(BINDING, source=source)
        with self.assertRaisesRegex(WaylandKeymapError, "malformed"):
            monitor.start()
        self.assertEqual(source.closed, 1)
        with self.assertRaisesRegex(ValueError, "timeout"):
            WaylandKeymapMonitor(BINDING, source=FakeWaylandSource()).start(timeout=float("inf"))


if __name__ == "__main__":
    unittest.main()
