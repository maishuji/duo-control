import unittest

from integrations.numberpad.wayland_xkb import (
    NativeXkbValidator,
    WaylandXkbError,
)


class WaylandXkbTests(unittest.TestCase):
    def test_rejects_unbounded_or_wrong_format_before_library_use(self):
        validator = NativeXkbValidator()
        with self.assertRaisesRegex(WaylandXkbError, "format"):
            validator.validate(b"xkb_keymap", format=2)
        with self.assertRaisesRegex(WaylandXkbError, "bytes"):
            validator.validate(b"")

    def test_rejects_invalid_keymap_without_host_side_effects(self):
        validator = NativeXkbValidator()
        with self.assertRaisesRegex(WaylandXkbError, "parse"):
            validator.validate(b"not an xkb keymap")


if __name__ == "__main__":
    unittest.main()
