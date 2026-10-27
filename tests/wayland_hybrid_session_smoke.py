#!/usr/bin/env python3
"""Hybrid acceptance smoke: real Wayland keymap plus private fake contacts.

The compositor supplies only the initial keymap. Contact snapshots and recovery
are private fakes, so this smoke never opens a touchpad event device, creates a
surface, receives key events, or changes the active session.
"""

from time import monotonic

from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.wayland_backend import WaylandKeymapMonitor, WaylandKeymapSnapshot, WaylandSeatBinding
from integrations.numberpad.wayland_hybrid import WaylandHybridRuntime
from integrations.numberpad.wayland_native import NativeWaylandRegistry
from integrations.numberpad.wayland_xkb import NativeXkbValidator


DEVICE = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/fake/touchpad", "fake-selected-touchpad", 3,
    0x04F3, 0x31F7, 1, 13, 8,
)


class Source:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)

    def start(self, *, timeout):
        return self.snapshots.pop(0)

    def wait_for_change(self, *, timeout):
        return self.snapshots.pop(0) if self.snapshots else None

    def close(self):
        return None


def main():
    native = NativeWaylandRegistry()
    registry = native.capture()
    keymap = native.capture_keymap()
    xkb = NativeXkbValidator().validate(keymap.keymap, format=keymap.format)
    binding = WaylandSeatBinding("wayland-session", "probe-lifetime", "native-probe", "seat-0")
    snapshot = WaylandKeymapSnapshot(
        binding.instance, binding.lifetime, binding.client, binding.seat, 1,
        keymap.sha256, tuple((name, (code,)) for name, code in xkb.named_keycodes), monotonic(),
    )
    monitor = WaylandKeymapMonitor(binding, source=Source([snapshot]))
    calls = []

    def contacts(**_kwargs):
        calls.append(True)
        return TypeBContactSnapshot(
            binding.instance, binding.lifetime, DEVICE, (-1, -1), 0, 0, monotonic(),
        )

    runtime = WaylandHybridRuntime(
        monitor, contact_provider=contacts, quiescence_gate=lambda: True,
        monitor_factory=lambda: WaylandKeymapMonitor(binding, source=Source([snapshot])),
    )
    started = runtime.start()
    runtime.session_lost("smoke session retirement")
    recovered = runtime.recover_after_session_loss(lambda: True)
    assert started.epoch == 1 and recovered.epoch == 2
    assert len(calls) == 2
    print(f"GLOBALS: {len(registry.globals)}")
    print(f"SEAT_GLOBAL: {keymap.seat_global.name}")
    print(f"XKB_NAMED_KEYS: {xkb.named_keycodes}")
    print(f"HYBRID_EPOCHS: {started.epoch}->{recovered.epoch}")
    print("PASS: real Wayland keymap + private contacts/recovery; no host touchpad input")


if __name__ == "__main__":
    main()
