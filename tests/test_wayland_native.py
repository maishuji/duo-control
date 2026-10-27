import unittest

from integrations.numberpad.wayland_native import (
    WaylandDisplayEventPump,
    WaylandGlobal,
    WaylandNativeError,
    WaylandRegistrySnapshot,
)


class FakeDisplayApi:
    def __init__(self, *, prepare=(0,), flush=0, read=0, dispatch=(0,)):
        self.prepare_results = list(prepare)
        self.flush_result = flush
        self.read_result = read
        self.dispatch_results = list(dispatch)
        self.calls = []

    def wl_display_prepare_read(self, display):
        self.calls.append(("prepare", display))
        return self.prepare_results.pop(0)

    def wl_display_dispatch_pending(self, display):
        self.calls.append(("dispatch", display))
        return self.dispatch_results.pop(0)

    def wl_display_flush(self, display):
        self.calls.append(("flush", display))
        return self.flush_result

    def wl_display_read_events(self, display):
        self.calls.append(("read", display))
        return self.read_result

    def wl_display_cancel_read(self, display):
        self.calls.append(("cancel", display))


class WaylandNativeEvidenceTests(unittest.TestCase):
    def test_event_pump_dispatches_prepared_events_and_cancels_on_timeout(self):
        api = FakeDisplayApi(prepare=(-1, 0, 0), dispatch=(0, 0, 0))
        selectors = [([7], [], []), ([], [], [])]
        pump = WaylandDisplayEventPump(api, select_fn=lambda *args: selectors.pop(0))

        self.assertTrue(pump.wait_for_events(5, 7, timeout=0.5))
        self.assertFalse(pump.wait_for_events(5, 7, timeout=0.5))
        self.assertEqual([call[0] for call in api.calls], [
            "prepare", "dispatch", "prepare", "flush", "read", "dispatch",
            "prepare", "flush", "cancel",
        ])

    def test_event_pump_fails_closed_on_read_and_flush_errors(self):
        api = FakeDisplayApi(read=-1)
        pump = WaylandDisplayEventPump(api, select_fn=lambda *args: ([7], [], []))
        with self.assertRaisesRegex(WaylandNativeError, "read"):
            pump.wait_for_events(5, 7, timeout=0.5)
        self.assertIn(("read", 5), api.calls)
        self.assertNotIn(("cancel", 5), api.calls)

        api = FakeDisplayApi(flush=-1)
        pump = WaylandDisplayEventPump(api, select_fn=lambda *args: ([7], [], []))
        with self.assertRaisesRegex(WaylandNativeError, "flush"):
            pump.wait_for_events(5, 7, timeout=0.5)
        self.assertEqual(api.calls[-1], ("cancel", 5))

    def test_registry_snapshot_filters_exact_interfaces(self):
        snapshot = WaylandRegistrySnapshot(
            "wayland-0",
            (
                WaylandGlobal(3, "wl_seat", 8),
                WaylandGlobal(2, "wl_compositor", 6),
                WaylandGlobal(4, "wl_seat", 8),
            ),
        )
        self.assertEqual(snapshot.interfaces("wl_seat"), (
            WaylandGlobal(3, "wl_seat", 8), WaylandGlobal(4, "wl_seat", 8),
        ))
        self.assertEqual(snapshot.interfaces("wl_keyboard"), ())
        with self.assertRaises(ValueError):
            snapshot.interfaces("")

    def test_global_evidence_is_immutable(self):
        item = WaylandGlobal(1, "wl_registry", 1)
        with self.assertRaises(AttributeError):
            item.version = 2


if __name__ == "__main__":
    unittest.main()
