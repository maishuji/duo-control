# SPDX-License-Identifier: GPL-2.0-only
"""Strict parsing for read-only X11 keyboard-map snapshots."""

import subprocess
import unittest
from threading import Event, Thread
from typing import cast

from integrations.numberpad.x11_keymap import (
    X11KeymapError,
    X11KeymapSnapshotProvider,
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


class X11KeymapProviderTests(unittest.TestCase):
    def setUp(self):
        from integrations.numberpad.source_identity import DeviceIdentity
        self.device = DeviceIdentity(
            "/dev/input/event9", "/sys/devices/platform/keyboard", "selected keyboard",
            3, 0x04F3, 0x31F7, 1234, 13, 73,
        )

    def outputs(self, keymap=KEYMAP, modifiers=MODIFIERS):
        return (keymap, modifiers, modifiers, keymap)

    def runner(self, outputs, calls=None):
        results = iter(outputs)

        def run(argv, *, timeout, max_output_bytes):
            if calls is not None:
                calls.append((argv, timeout, max_output_bytes))
            stdout = next(results)
            return subprocess.CompletedProcess(argv, 0, stdout, b"")

        return run

    def provider(self, outputs, **kwargs):
        runner = kwargs.pop("runner", self.runner(outputs))
        clock = kwargs.pop("clock", lambda: 12.5)
        return X11KeymapSnapshotProvider(
            ("runtime-instance", "driver-lifetime"), self.device, display=":0.0",
            runner=runner, clock=clock, **kwargs,
        )

    def test_captures_consistent_identity_bound_map_and_advances_only_on_change(self):
        outputs = self.outputs() * 2 + self.outputs(keymap=KEYMAP.replace(b"first", b"other"))
        provider = self.provider(outputs)
        first = provider(timeout=1.0)
        same = provider(timeout=1.0)
        changed = provider(timeout=1.0)
        self.assertEqual((first.instance, first.lifetime), ("runtime-instance", "driver-lifetime"))
        self.assertEqual(first.keyboard, self.device)
        self.assertEqual((first.generation, same.generation, changed.generation), (1, 1, 2))
        self.assertNotEqual(first.fingerprint, changed.fingerprint)
        self.assertEqual(first.keymap.evdev_codes_for("1"), (42, 2))
        self.assertEqual(first.captured_at, 12.5)

    def test_uses_fixed_read_only_command_sequence_and_shared_deadline(self):
        calls = []
        provider = X11KeymapSnapshotProvider(
            ("runtime-instance", "driver-lifetime"), self.device, display=":0.0",
            runner=self.runner(self.outputs(), calls), clock=lambda: 12.5,
        )
        snapshot = provider(timeout=1.0)
        self.assertEqual(snapshot.generation, 1)
        self.assertEqual([call[0][-1] for call in calls], ["-pke", "-pm", "-pm", "-pke"])
        self.assertTrue(all(call[0][:3] == ("/usr/bin/xmodmap", "-display", ":0.0")
                            for call in calls))
        self.assertTrue(all(0 < call[1] <= 1.0 and call[2] == 65536 for call in calls))

    def test_refuses_inconsistent_keymap_or_modifier_pairs(self):
        for outputs in (
            (KEYMAP, MODIFIERS, MODIFIERS, KEYMAP + b"keycode 99 = x\n"),
            (KEYMAP, MODIFIERS, MODIFIERS + b"shift Shift_L (0x32)\n", KEYMAP),
        ):
            with self.subTest(outputs=outputs), self.assertRaises(X11KeymapError):
                self.provider(outputs)(timeout=1.0)

    def test_retirement_closes_admission_without_reopening(self):
        provider = self.provider(self.outputs())
        provider.close()
        with self.assertRaises(X11KeymapError):
            provider(timeout=1.0)

    def test_close_quiesces_an_inflight_capture_before_returning(self):
        started, resume = Event(), Event()
        outputs = iter(self.outputs())

        def blocking_runner(argv, *, timeout, max_output_bytes):
            started.set()
            if not resume.wait(1.0):
                raise TimeoutError("test runner was not resumed")
            return subprocess.CompletedProcess(argv, 0, next(outputs), b"")

        provider = self.provider((), runner=blocking_runner)
        failures = []

        def capture():
            try:
                provider(timeout=1.0)
            except BaseException as error:
                failures.append(error)

        worker = Thread(target=capture)
        worker.start()
        self.assertTrue(started.wait(1.0))
        closed = Event()
        closer = Thread(target=lambda: (provider.close(), closed.set()))
        closer.start()
        self.assertTrue(provider._closing.wait(1.0))
        resume.set()
        worker.join(2.0)
        closer.join(2.0)
        self.assertFalse(worker.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], X11KeymapError)

    def test_rejects_invalid_runtime_and_display_binding(self):
        for identity, display in ((("", "life"), ":0"), (("i", "l"), "bad display")):
            with self.subTest(identity=identity, display=display), self.assertRaises(
                    (TypeError, ValueError)):
                X11KeymapSnapshotProvider(
                    identity, self.device, display=display, runner=self.runner(()),
                    clock=lambda: 1.0,
                )

    def test_rejects_runner_mismatch_and_invalid_capture_time(self):
        provider = self.provider(self.outputs(), clock=lambda: float("nan"))
        with self.assertRaises(ValueError):
            provider(timeout=1.0)
        with self.assertRaises(ValueError):
            self.provider(self.outputs())(timeout=2 ** 1000)

        def wrong_args(argv, *, timeout, max_output_bytes):
            return subprocess.CompletedProcess(("/usr/bin/xmodmap",), 0, KEYMAP, b"")

        provider = self.provider(self.outputs(), runner=wrong_args)
        with self.assertRaises(X11KeymapError):
            provider(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
