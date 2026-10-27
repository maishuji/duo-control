import unittest

from integrations.numberpad.wayland_native import (
    WaylandGlobal,
    WaylandRegistrySnapshot,
)


class WaylandNativeEvidenceTests(unittest.TestCase):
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
