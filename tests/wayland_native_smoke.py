#!/usr/bin/env python3
"""Read-only native Wayland registry and initial-keymap smoke test.

This opens one compositor connection, binds only the single advertised seat and
its keyboard long enough to receive the compositor's initial XKB keymap, then
disconnects. It never creates a surface, reads key events, or sends input.
"""

from integrations.numberpad.wayland_native import NativeWaylandRegistry


if __name__ == "__main__":
    registry = NativeWaylandRegistry()
    globals_snapshot = registry.capture()
    keymap = registry.capture_keymap()
    print(f"DISPLAY: {globals_snapshot.display}")
    print(f"GLOBALS: {len(globals_snapshot.globals)}")
    print(f"SEATS: {len(globals_snapshot.interfaces('wl_seat'))}")
    print(f"KEYMAP_FORMAT: {keymap.format}")
    print(f"KEYMAP_BYTES: {len(keymap.keymap)}")
    print(f"KEYMAP_SHA256: {keymap.sha256}")
    print("PASS: registry and selected-seat keymap only; no key events or surfaces")
