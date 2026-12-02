"""Fake-backed selected layout/keymap owner tests; no host input access."""

import unittest

from integrations.numberpad.layout_profile import GX650RX_GX551_PROFILE
from integrations.numberpad.linux_geometry import AxisRange, TouchpadGeometrySnapshot
from integrations.numberpad.layout_runtime import SelectedLayoutRuntime
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.x11_keymap import (
    X11KeymapError,
    X11KeymapSnapshot,
    X11RuntimeKeymapSnapshot,
)


IDENTITY = ("runtime-1", "touchpad-life-1")
KEYBOARD = DeviceIdentity(
    "/dev/input/event9", "/sys/devices/platform/keyboard/input21",
    "ASUE keyboard", 0x18, 0x04F3, 0x31F7, 121, 13, 73,
)
TOUCHPAD = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/platform/touchpad/input20",
    "ASUE touchpad", 0x18, 0x04F3, 0x31F7, 120, 13, 72,
)
DISPLAY = ":test"


def keymap_snapshot(*, instance=IDENTITY[0], lifetime=IDENTITY[1], keyboard=KEYBOARD,
                    display=DISPLAY, generation=1, fingerprint="a" * 64):
    keymap = X11KeymapSnapshot(
        (("Num_Lock", ((77, 0),)), ("Return", ((36, 0),)), ("asterisk", ((55, 0),)),
         ("minus", ((20, 0),)), ("period", ((60, 0),)), ("plus", ((21, 0),)),
         ("slash", ((53, 0),)), ("0", ((19, 0),)), ("1", ((10, 0),)),
         ("2", ((11, 0),)), ("3", ((12, 0),)), ("4", ((13, 0),)),
         ("5", ((14, 0),)), ("6", ((15, 0),)), ("7", ((16, 0),)),
         ("8", ((17, 0),)), ("9", ((18, 0),))),
        (("shift", (50,)), ("lock", ()), ("control", ()), ("mod1", ()),
         ("mod2", ()), ("mod3", ()), ("mod4", ()), ("mod5", ())),
    )
    return X11RuntimeKeymapSnapshot(
        instance, lifetime, keyboard, display, generation, fingerprint, keymap, 10.0)


def geometry_snapshot(*, instance=IDENTITY[0], lifetime=IDENTITY[1], device=TOUCHPAD,
                      profile=GX650RX_GX551_PROFILE, cell_width=240.0):
    return TouchpadGeometrySnapshot(
        instance, lifetime, device, profile, AxisRange(0, 1000), AxisRange(-50, 950),
        20, 980, -50, 950, 5, 4, cell_width, 200.0, 10.0,
    )


class GeometryProvider:
    def __init__(self, result=None):
        self.result = geometry_snapshot() if result is None else result
        self.closed = False
        self.calls = 0

    def __call__(self, *, timeout):
        self.calls += 1
        return self.result

    def close(self):
        self.closed = True


class KeymapMonitor:
    def __init__(self, result=None, changed=None):
        self.result = keymap_snapshot() if result is None else result
        self.changed = changed
        self.closed = False
        self.started = False

    @property
    def current(self):
        return self.result

    def start(self, *, timeout):
        self.started = True
        return self.result

    def next_snapshot(self, *, timeout):
        if self.changed is not None:
            self.result = self.changed
            changed, self.changed = self.changed, None
            return changed
        return None

    def close(self):
        self.closed = True


class SelectedLayoutRuntimeTests(unittest.TestCase):
    def runtime(self, *, geometry=None, monitor=None):
        geometry = GeometryProvider() if geometry is None else geometry
        monitor = KeymapMonitor() if monitor is None else monitor
        owner = SelectedLayoutRuntime(
            IDENTITY, KEYBOARD, TOUCHPAD, GX650RX_GX551_PROFILE, DISPLAY,
            geometry_provider=geometry, keymap_monitor=monitor,
        )
        return owner, geometry, monitor

    def test_starts_and_publishes_one_identity_bound_geometry_and_keymap(self):
        owner, geometry, monitor = self.runtime()
        snapshot = owner.start(timeout=0.2)
        self.assertEqual(snapshot.generation, 1)
        self.assertEqual(snapshot.geometry.device, TOUCHPAD)
        self.assertEqual(snapshot.keymap.keyboard, KEYBOARD)
        self.assertEqual(snapshot.keymap.display, DISPLAY)
        self.assertEqual(dict(snapshot.evdev_codes)["7"], (8,))
        self.assertEqual(geometry.calls, 1)
        owner.close()
        self.assertTrue(geometry.closed)
        self.assertTrue(monitor.closed)

    def test_poll_rechecks_geometry_but_keeps_generation_when_unchanged(self):
        owner, geometry, _ = self.runtime()
        owner.start(timeout=0.2)
        self.assertIsNone(owner.prepare_refresh(timeout=0.2, wait_timeout=0.1))
        self.assertEqual(geometry.calls, 2)
        self.assertEqual(owner.current.generation, 1)
        owner.close()

    def test_staged_keymap_generation_does_not_replace_current_until_commit(self):
        new_map = keymap_snapshot(generation=2, fingerprint="b" * 64)
        owner, _, _ = self.runtime(monitor=KeymapMonitor(changed=new_map))
        previous = owner.start(timeout=0.2)
        staged = owner.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        self.assertIsNotNone(staged)
        if staged is None:
            self.fail("expected changed layout generation to be staged")
        self.assertIs(owner.current, previous)
        self.assertEqual(owner.current.keymap.fingerprint, "a" * 64)
        published = owner._publish_staged(staged)
        self.assertIs(published, staged)
        self.assertIs(owner.current, staged)
        self.assertEqual(owner.current.generation, 2)
        owner.close()

    def test_stale_or_foreign_staged_generation_cannot_be_published(self):
        first, _, _ = self.runtime(monitor=KeymapMonitor(changed=keymap_snapshot(
            generation=2, fingerprint="b" * 64)))
        first.start(timeout=0.2)
        staged = first.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        if staged is None:
            self.fail("expected changed layout generation to be staged")
        second, _, _ = self.runtime()
        second.start(timeout=0.2)
        with self.assertRaisesRegex(ValueError, "stale, foreign"):
            second._publish_staged(staged)
        first.close()
        second.close()

    def test_geometry_change_publishes_new_composite_generation(self):
        owner, geometry, _ = self.runtime()
        owner.start(timeout=0.2)
        geometry.result = geometry_snapshot(cell_width=239.0)
        staged = owner.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        if staged is None:
            self.fail("geometry change was not staged")
        updated = owner._publish_staged(staged)
        self.assertEqual(updated.generation, 2)
        self.assertEqual(updated.geometry.cell_width, 239.0)
        owner.close()

    def test_keymap_change_publishes_new_composite_generation(self):
        new_map = keymap_snapshot(generation=2, fingerprint="b" * 64)
        owner, _, _ = self.runtime(monitor=KeymapMonitor(changed=new_map))
        owner.start(timeout=0.2)
        staged = owner.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        if staged is None:
            self.fail("keymap change was not staged")
        updated = owner._publish_staged(staged)
        self.assertEqual(updated.generation, 2)
        self.assertEqual(updated.keymap.fingerprint, "b" * 64)
        owner.close()

    def test_wrong_runtime_device_display_or_profile_never_publishes(self):
        cases = (
            (GeometryProvider(geometry_snapshot(instance="other")), KeymapMonitor()),
            (GeometryProvider(geometry_snapshot(device=KEYBOARD)), KeymapMonitor()),
            (GeometryProvider(), KeymapMonitor(keymap_snapshot(display=":other"))),
            (GeometryProvider(), KeymapMonitor(keymap_snapshot(keyboard=TOUCHPAD))),
        )
        for geometry, monitor in cases:
            owner, _, _ = self.runtime(geometry=geometry, monitor=monitor)
            with self.subTest(geometry=geometry.result, monitor=monitor.result), self.assertRaises(ValueError):
                owner.start(timeout=0.2)
            self.assertTrue(geometry.closed)
            self.assertTrue(monitor.closed)
            with self.assertRaises(ValueError):
                _ = owner.current

    def test_provider_failure_on_refresh_retires_both_sides(self):
        monitor = KeymapMonitor()
        failing = FailingGeometry(fail_on_call=2)
        owner, _, _ = self.runtime(geometry=failing, monitor=monitor)
        owner.start(timeout=0.2)
        with self.assertRaises(OSError):
            owner.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        self.assertTrue(failing.closed)
        self.assertTrue(monitor.closed)
        with self.assertRaises(ValueError):
            _ = owner.current

    def test_inconsistent_keymap_generation_retires_owner(self):
        inconsistent = keymap_snapshot(generation=2, fingerprint="a" * 64)
        owner, geometry, monitor = self.runtime(
            monitor=KeymapMonitor(changed=inconsistent))
        owner.start(timeout=0.2)
        with self.assertRaisesRegex(X11KeymapError, "generation"):
            owner.prepare_refresh(timeout=0.2, wait_timeout=0.1)
        self.assertTrue(geometry.closed)
        self.assertTrue(monitor.closed)
        with self.assertRaises(ValueError):
            _ = owner.current

    def test_missing_layout_symbols_refuse_owner_start(self):
        no_symbol = X11KeymapSnapshot((("Num_Lock", ((77, 0),)),),
            (("shift", ()), ("lock", ()), ("control", ()), ("mod1", ()),
             ("mod2", ()), ("mod3", ()), ("mod4", ()), ("mod5", ())))
        result = X11RuntimeKeymapSnapshot(
            *IDENTITY, KEYBOARD, DISPLAY, 1, "a" * 64, no_symbol, 10.0)
        owner, geometry, monitor = self.runtime(monitor=KeymapMonitor(result))
        with self.assertRaises(ValueError):
            owner.start(timeout=0.2)
        self.assertTrue(geometry.closed)
        self.assertTrue(monitor.closed)


class FailingGeometry(GeometryProvider):
    def __init__(self, *, fail_on_call):
        super().__init__()
        self.fail_on_call = fail_on_call

    def __call__(self, *, timeout):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise OSError("identity lost")
        return self.result


if __name__ == "__main__":
    unittest.main()
