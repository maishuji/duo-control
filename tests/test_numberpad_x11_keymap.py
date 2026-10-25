# SPDX-License-Identifier: GPL-2.0-only
"""Strict parsing for read-only X11 keyboard-map snapshots."""

import unittest
from typing import cast

from integrations.numberpad.x11_keymap import (
    X11KeymapError,
    parse_xmodmap_snapshot,
)


KEYMAP = b"""\
keycode   8 =
keycode  10 = ampersand 1 ampersand 1
keycode  16 = egrave 7 egrave 7
keycode  36 = Return NoSymbol Return
keycode  50 = Shift_L NoSymbol Shift_L
keycode  77 = Num_Lock NoSymbol Num_Lock
keycode  87 = KP_End KP_1 KP_End KP_1
keycode  89 = first NoSymbol second third
keycode 108 = Alt_R NoSymbol Alt_R
"""
MODIFIERS = b"""\
/usr/bin/xmodmap:  up to 4 keys per modifier, (keycodes in parentheses):

shift       Shift_L (0x32), Shift_R (0x3e)
lock        Caps_Lock (0x42)
control     Control_L (0x25)
mod1        Alt_L (0x40)
mod2        Num_Lock (0x4d)
mod3
mod4        Super_L (0x85), Super_R (0x86)
mod5        ISO_Level3_Shift (0x5c), Mode_switch (0xcb)
"""


class X11KeymapParserTests(unittest.TestCase):
    def test_parses_keysyms_and_modifier_keycodes_without_converting_them(self):
        snapshot = parse_xmodmap_snapshot(KEYMAP, MODIFIERS)
        self.assertEqual(snapshot.keycodes_for("1"), ((10, 1),))
        self.assertEqual(snapshot.keycodes_for("7"), ((16, 1),))
        self.assertEqual(snapshot.keycodes_for("Num_Lock"), ((77, 0),))
        self.assertEqual(snapshot.keycodes_for("Return"), ((36, 0),))
        self.assertEqual(snapshot.evdev_codes_for("1"), (42, 2))
        self.assertEqual(snapshot.evdev_codes_for("Num_Lock"), (69,))
        self.assertEqual(snapshot.evdev_codes_for("second"), (100, 81))
        self.assertEqual(snapshot.evdev_codes_for("third"), (42, 100, 81))
        self.assertEqual(snapshot.evdev_codes_for("missing"), None)
        self.assertEqual(snapshot.modifier_keycodes("shift"), (50, 62))
        self.assertEqual(snapshot.modifier_keycodes("mod5"), (92, 203))

    def test_preserves_duplicate_keysym_candidates_in_keycode_order(self):
        output = KEYMAP + b"keycode  90 = 1 NoSymbol\n"
        snapshot = parse_xmodmap_snapshot(output, MODIFIERS)
        self.assertEqual(snapshot.keycodes_for("1"), ((10, 1), (90, 0)))

    def test_rejects_malformed_or_ambiguous_keymap_records(self):
        invalid = (
            b"keycode 10 = one\nkeycode 10 = two\n",
            b"keycode 7 = one\n",
            b"keycode 256 = one\n",
            b"keycode 10 = one\x00\n",
            b"keycode 10 = " + b" ".join([b"one"] * 9) + b"\n",
            b"not a keymap row\n",
        )
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(X11KeymapError):
                parse_xmodmap_snapshot(data, MODIFIERS)

    def test_rejects_malformed_modifier_records(self):
        invalid = (
            MODIFIERS.replace(b"shift       Shift_L (0x32), Shift_R (0x3e)",
                              b"shift       Shift_L (0x32), Shift_R (0x32)"),
            MODIFIERS + b"shift Shift_L (0x32)\n",
            MODIFIERS.replace(b"(0x32)", b"(0x7)"),
            MODIFIERS.replace(b"(0x32)", b"(not-a-code)"),
        )
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(X11KeymapError):
                parse_xmodmap_snapshot(KEYMAP, data)

    def test_unknown_or_unmapped_symbols_return_no_candidates(self):
        snapshot = parse_xmodmap_snapshot(KEYMAP, MODIFIERS)
        self.assertEqual(snapshot.keycodes_for("not_a_keysym"), ())
        self.assertEqual(snapshot.keycodes_for("NoSymbol"), ())
        self.assertEqual(snapshot.modifier_keycodes("mod3"), ())

    def test_requires_bounded_bytes(self):
        with self.assertRaises(X11KeymapError):
            parse_xmodmap_snapshot(cast(bytes, "keycode 10 = one"), MODIFIERS)
        with self.assertRaises(X11KeymapError):
            parse_xmodmap_snapshot(KEYMAP, MODIFIERS + b"x" * 65536)


if __name__ == "__main__":
    unittest.main()
