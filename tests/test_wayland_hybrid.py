import unittest

from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.wayland_backend import (
    WaylandKeymapMonitor,
    WaylandKeymapSnapshot,
    WaylandSeatBinding,
)
from integrations.numberpad.wayland_hybrid import WaylandHybridRuntime
from integrations.numberpad.controlled_driver import SliceRefused


BINDING = WaylandSeatBinding("instance", "lifetime", "client", "seat")
DEVICE = DeviceIdentity(
    "/dev/input/event8", "/sys/devices/fake/touchpad", "touchpad", 3, 0x04F3,
    0x31F7, 1, 13, 8,
)


def keymap(generation=1, binding=BINDING):
    return WaylandKeymapSnapshot(
        binding.instance, binding.lifetime, binding.client, binding.seat,
        generation, chr(96 + generation) * 64, (("KP1", (87,)),), 10.0 + generation,
    )


def contacts(ids=(-1, -1)):
    return TypeBContactSnapshot(
        BINDING.instance, BINDING.lifetime, DEVICE, tuple(ids), 0, 1 if any(i >= 0 for i in ids) else 0,
        10.0,
    )


class Source:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.closed = 0
        self.on_close = None

    def start(self, *, timeout):
        return self.snapshots.pop(0)

    def wait_for_change(self, *, timeout):
        return self.snapshots.pop(0) if self.snapshots else None

    def close(self):
        self.closed += 1
        if self.on_close is not None:
            self.on_close()


def monitor(snapshots):
    return WaylandKeymapMonitor(BINDING, source=Source(snapshots))


class WaylandHybridRuntimeTests(unittest.TestCase):
    def test_start_and_quiescent_refresh_publish_one_coherent_snapshot(self):
        provider_values = iter([contacts(), contacts()])
        runtime = WaylandHybridRuntime(
            monitor([keymap(), keymap(2)]),
            contact_provider=lambda **_: next(provider_values),
            quiescence_gate=lambda: True,
        )
        self.assertEqual(runtime.start().epoch, 1)
        refreshed = runtime.refresh()
        self.assertEqual((refreshed.epoch, refreshed.keymap.generation), (2, 2))
        self.assertEqual(refreshed.contacts.tracking_ids, (-1, -1))

    def test_keymap_change_waits_for_all_up_then_publishes_persistently(self):
        provider_values = iter([contacts(), contacts((42, -1)), contacts()])
        runtime = WaylandHybridRuntime(
            monitor([keymap(), keymap(2)]),
            contact_provider=lambda **_: next(provider_values),
            quiescence_gate=lambda: True,
        )
        original = runtime.start()
        with self.assertRaisesRegex(SliceRefused, "all-up"):
            runtime.refresh()
        self.assertIs(runtime.current, original)

        published = runtime.refresh()
        self.assertEqual((published.epoch, published.keymap.generation), (2, 2))
        self.assertEqual(published.contacts.tracking_ids, (-1, -1))

    def test_active_contacts_or_non_quiescent_owner_refuse_without_publish(self):
        provider_values = iter([contacts(), contacts((42, -1))])
        runtime = WaylandHybridRuntime(
            monitor([keymap(), keymap(2)]),
            contact_provider=lambda **_: next(provider_values),
            quiescence_gate=lambda: True,
        )
        original = runtime.start()
        with self.assertRaisesRegex(SliceRefused, "all-up"):
            runtime.refresh()
        self.assertEqual(runtime.current, original)

        provider_values = iter([contacts(), contacts(), contacts()])
        gate = iter([True, False, True])
        runtime = WaylandHybridRuntime(
            monitor([keymap(), keymap(2)]),
            contact_provider=lambda **_: next(provider_values),
            quiescence_gate=lambda: next(gate),
        )
        runtime.start()
        with self.assertRaisesRegex(SliceRefused, "quiescent"):
            runtime.refresh()
        self.assertEqual(runtime.current.epoch, 1)
        resumed = runtime.refresh()
        self.assertEqual((resumed.epoch, resumed.keymap.generation), (2, 2))

    def test_session_loss_retires_runtime_before_closing_compositor_source(self):
        source = Source([keymap()])
        selected_monitor = WaylandKeymapMonitor(BINDING, source=source)
        runtime = WaylandHybridRuntime(
            selected_monitor, contact_provider=lambda **_: contacts(),
            quiescence_gate=lambda: True,
        )
        runtime.start()
        retirement_at_close = []
        source.on_close = lambda: retirement_at_close.append(runtime.retired)

        runtime.session_lost("compositor disconnected")

        self.assertEqual(retirement_at_close, [True])
        self.assertTrue(runtime.retired)
        with self.assertRaisesRegex(SliceRefused, "unavailable"):
            _ = runtime.current

    def test_session_recovery_requires_complete_drain_and_fresh_monitor(self):
        provider_calls = []
        provider_values = iter([contacts(), contacts()])
        fresh = lambda: monitor([keymap()])
        runtime = WaylandHybridRuntime(
            monitor([keymap()]),
            contact_provider=lambda **_: (provider_calls.append(True) or next(provider_values)),
            quiescence_gate=lambda: True,
            monitor_factory=fresh,
        )
        runtime.start()
        runtime.session_lost()
        before = len(provider_calls)
        with self.assertRaisesRegex(SliceRefused, "complete drain"):
            runtime.recover_after_session_loss(lambda: False)
        self.assertEqual(len(provider_calls), before)
        recovered = runtime.recover_after_session_loss(lambda: True)
        self.assertEqual(recovered.epoch, 2)
        self.assertFalse(runtime.retired)

    def test_contact_lifetime_mismatch_is_refused(self):
        other = TypeBContactSnapshot(
            "other", "lifetime", DEVICE, (-1, -1), 0, 0, 10.0,
        )
        runtime = WaylandHybridRuntime(
            monitor([keymap()]), contact_provider=lambda **_: other,
            quiescence_gate=lambda: True,
        )
        with self.assertRaisesRegex(SliceRefused, "lifetime"):
            runtime.start()
        self.assertTrue(runtime.retired)


if __name__ == "__main__":
    unittest.main()
