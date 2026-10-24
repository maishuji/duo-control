"""Optional pinned-source acceptance; no installed/full-driver execution.

PYTHONPATH=. python3 -B tests/numberpad_source_transport_smoke.py

Reads only the pinned original. Executes ONLY extracted definitions with a closed
builtins namespace and fake SMBus, settings and input dependencies. No candidate,
output, deployment, service, real settings, imports of SMBus, or device access.
Extraction is NOT whole-source adoption: legacy entrypoints remain unmodified.
"""

import ast
from dataclasses import replace
from threading import RLock
from types import SimpleNamespace
import unittest

from integrations.numberpad import prepare_driver as prep
from integrations.numberpad import source_transport as extraction
from integrations.numberpad.controller import Controller, Outcome, State, TappingPolicy
from integrations.numberpad.driver_adapter import (
    AdapterRefused, DriverObservation, Mode3DriverAdapter, Mode3DriverHooks,
)


class Tripwire:
    """Any legacy effect or access is a test failure, not a harmless mock."""

    def __call__(self, *args, **kwargs):
        raise AssertionError("forbidden legacy side effect")

    def __getattr__(self, name):
        raise AssertionError("forbidden legacy dependency")

    def __eq__(self, other):
        raise AssertionError("forbidden pointer/mode read")


class MemoryBus:
    """A bus constructor, context, encoder and writer; never opens a real fd."""

    def __init__(self, failure_at=None, phase=None, events=None):
        self.failure_at = failure_at
        self.phase = phase
        self.events = events if events is not None else []
        self.attempts = 0
        self.values = []
        self.payloads = []
        self.error = OSError("in-memory transport failure")
        self.logged = []

    def step(self, phase):
        self.events.append((phase, self.attempts))
        if self.attempts == self.failure_at and phase == self.phase:
            raise self.error

    def bus(self, number):
        if number != 7:
            raise AssertionError("unexpected fake bus")
        self.attempts += 1
        self.step("open")
        return self

    def __enter__(self):
        self.step("enter")
        return self

    def __exit__(self, *error):
        self.step("exit")
        return False

    def encode(self, address, payload):
        if address != 0x38 or len(payload) != 13:
            raise AssertionError("unexpected I2C message")
        if any(type(value) is not int or not 0 <= value <= 255 for value in payload):
            raise ValueError("message must contain bytes")
        self.step("encode")
        return tuple(payload)

    def i2c_rdwr(self, payload):
        self.values.append(payload[11])
        self.payloads.append(payload)
        self.step("write")

    def log_error(self, *args):
        self.logged.append(args[-1])


def definitions(artifact, bus=None, **overrides):
    """Test-only execution of exactly three inert definitions, never a driver."""
    tree = ast.parse(artifact.source_bytes)
    check = unittest.TestCase()
    check.assertEqual([node.name for node in tree.body if type(node) is ast.FunctionDef],
                      ["_send_transport", "enable_transport", "disable_transport"])
    check.assertEqual(len(tree.body), 3)
    for node in tree.body:
        check.assertIs(type(node), ast.FunctionDef)
        check.assertFalse(node.decorator_list)
        check.assertFalse(node.args.defaults)
        check.assertFalse(node.args.kw_defaults)
        check.assertIsNone(node.returns)
        check.assertTrue(all(arg.annotation is None for arg in node.args.args))
    bus = bus if bus is not None else MemoryBus()
    namespace = {
        "__builtins__": {"int": int, "len": len, "Exception": Exception,
                         "NameError": NameError, "LookupError": LookupError,
                         "TypeError": TypeError, "ValueError": ValueError},
        "SMBus": bus.bus, "i2c_msg": SimpleNamespace(write=bus.encode),
        "log": SimpleNamespace(error=bus.log_error),
        "device_id": "7", "device_addr": 0x38,
        "brightness": 0, "backlight_levels": ["0x03"],
        "default_backlight_level": "0x01",
        "top_left_icon_brightness_func_disabled": False,
    }
    for name in ("config_set", "config", "grab", "ungrab", "ungrab_current_slot",
                 "set_touchpad_prop_tap_to_click", "enabled_touchpad_pointer",
                 "local_numlock_pressed", "numlock", "mode", "CONFIG_ENABLED",
                 "CONFIG_IDLED", "pointer_setup", "pointer_cleanup"):
        namespace[name] = Tripwire()
    namespace.update(overrides)
    exec(compile(tree, "<extracted definitions; memory-only dependencies>", "exec"), namespace)
    check.assertEqual(bus.events, [])
    return namespace, bus


class MemoryRuntime:
    """Real MODE3 adapter/controller, fake ownership, tapping and bookkeeping."""

    def __init__(self, artifact, *, enabled=False, bus=None, **overrides):
        self.bus = bus if bus is not None else MemoryBus()
        self.namespace, _ = definitions(artifact, self.bus, **overrides)
        self.events = self.bus.events
        self.tapping = False  # Successful exit forces ON, even if initially OFF.
        self.observation = DriverObservation(
            state=State.ENABLED if enabled else State.DISABLED,
            ownership_ready=True, mode3_profile_ready=True, input_ready=True,
            system_numlock=True, active_contacts=0, owned_keys_down=0,
            conflicting_keys_down=0,
        )
        hooks = Mode3DriverHooks(
            observe=self.observe, enable_transport=self.namespace["enable_transport"],
            disable_transport=self.namespace["disable_transport"],
            release_owned_keys=self.release, commit_enabled=self.commit,
            set_tapping_enabled=self.set_tapping, read_tapping_enabled=self.read_tapping,
        )
        self.adapter = Mode3DriverAdapter(hooks, mutation_lock=RLock())
        self.controller = Controller(self.adapter, self.observation.state,
                                     tapping_policy=TappingPolicy.DRIVER_MODE3)

    def observe(self):
        return self.observation

    def release(self):
        self.events.append(("release",))

    def commit(self, enabled):
        self.events.append(("commit", enabled))
        self.observation = replace(self.observation,
                                   state=State.ENABLED if enabled else State.DISABLED)

    def set_tapping(self, enabled):
        self.events.append(("tap", enabled))
        self.tapping = enabled

    def read_tapping(self):
        self.events.append(("read-tap", self.tapping))
        return self.tapping


def run_cases(artifact, prefix=(5, 0, 61, 3, 6, 0, 7, 0, 13, 20, 3), suffix=173):
    """Shared synthetic/real-source acceptance, with tripwires on every case."""
    check = unittest.TestCase()
    cases = 0
    for overrides, expected in (
        ({}, [0x60, 1, 3]),
        ({"default_backlight_level": "0x00"}, [0x60, 1, 0]),
        ({"default_backlight_level": "0xff"}, [0x60, 1, 255]),
        ({"top_left_icon_brightness_func_disabled": True,
          "default_backlight_level": "bad"}, [0x60, 1]),
        ({"brightness": None}, [0x60, 1]),
        ({"brightness": 99}, [0x60, 1]),
        ({"backlight_levels": ["invalid"]}, [0x60, 1]),
        ({"backlight_levels": ["0x100"]}, [0x60, 1]),
        ({"backlight_levels": ["-0x01"]}, [0x60, 1]),
        ({"backlight_levels": [None]}, [0x60, 1]),
    ):
        ns, bus = definitions(artifact, **overrides)
        check.assertIsNone(ns["enable_transport"]())
        check.assertEqual(bus.values, expected)
        check.assertEqual(bus.payloads, [(*prefix, value, suffix) for value in expected])
        check.assertIsNone(ns["disable_transport"]())
        check.assertEqual(bus.values, [*expected, 0])
        check.assertEqual(ns["brightness"], overrides.get("brightness", 0))
        cases += 1

    for missing in ("brightness", "backlight_levels"):
        ns, bus = definitions(artifact)
        del ns[missing]
        ns["enable_transport"]()
        check.assertEqual(bus.values, [0x60, 1])
        cases += 1

    for value in ("invalid", "0x100", "-0x01", None, 3):
        ns, bus = definitions(artifact, default_backlight_level=value)
        with check.assertRaises((ValueError, TypeError)):
            ns["enable_transport"]()
        check.assertEqual(bus.events, [])
        check.assertEqual(bus.logged, [])
        runtime = MemoryRuntime(artifact, default_backlight_level=value)
        result = runtime.controller.set_enabled(True, 0)
        check.assertIs(result.outcome, Outcome.UNCERTAIN)
        check.assertIs(result.snapshot.state, State.UNKNOWN)
        check.assertTrue(runtime.adapter.uncertain)
        check.assertEqual(runtime.events, [("tap", False), ("read-tap", False)])
        check.assertEqual(runtime.bus.attempts, 0)
        cases += 1

    # Failures at construction, context entry, encoding, write and context exit
    # propagate the same exception. No retries, optional-command fallback or ON.
    for enabled, commands in ((False, 3), (True, 1)):
        for phase in ("open", "enter", "encode", "write", "exit"):
            for failure_at in range(1, commands + 1):
                bus = MemoryBus(failure_at, phase)
                ns, _ = definitions(artifact, bus)
                with check.assertRaises(OSError) as raised:
                    ns["disable_transport" if enabled else "enable_transport"]()
                check.assertIs(raised.exception, bus.error)
                check.assertEqual(bus.attempts, failure_at)
                check.assertEqual(bus.logged, [bus.error])
                runtime = MemoryRuntime(artifact, enabled=enabled,
                                        bus=MemoryBus(failure_at, phase))
                result = runtime.controller.set_enabled(not enabled, 0)
                check.assertIs(result.outcome, Outcome.UNCERTAIN)
                check.assertIs(result.snapshot.state, State.UNKNOWN)
                check.assertTrue(runtime.adapter.uncertain)
                check.assertEqual(runtime.bus.attempts, failure_at)
                check.assertEqual(runtime.bus.logged, [runtime.bus.error])
                check.assertNotIn(("tap", True), runtime.events)
                check.assertFalse(any(event[0] == "commit" for event in runtime.events))
                before = list(runtime.events)
                check.assertIs(runtime.controller.set_enabled(not enabled, 2).outcome, Outcome.REFUSED)
                with check.assertRaises(AdapterRefused):
                    runtime.adapter.set_device_enabled(not enabled)
                check.assertEqual(runtime.events, before)
                cases += 1

    runtime = MemoryRuntime(artifact)
    for cycle in range(2):
        check.assertIs(runtime.controller.set_enabled(True, cycle * 4).outcome,
                       Outcome.APPLIED_UNVERIFIED)
        check.assertFalse(runtime.tapping)
        check.assertIs(runtime.controller.set_enabled(False, cycle * 4 + 2).outcome,
                       Outcome.APPLIED_UNVERIFIED)
        check.assertTrue(runtime.tapping)
    command_events = [(phase, number) for number in (1, 2, 3)
                      for phase in ("open", "enter", "encode", "write", "exit")]
    disable_events = [(phase, 4) for phase in ("open", "enter", "encode", "write", "exit")]
    check.assertEqual(runtime.events[:24], [
        ("tap", False), ("read-tap", False), *command_events, ("commit", True),
        ("release",), *disable_events,
    ])
    check.assertEqual(runtime.events[24:27], [("tap", True), ("read-tap", True), ("commit", False)])
    check.assertEqual(runtime.bus.values, [0x60, 1, 3, 0] * 2)
    return cases + 1


def main():
    source = prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, extraction.SOURCE_SHA256)
    artifact = extraction.extract_transport(source)
    cases = run_cases(artifact)
    after = prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, extraction.SOURCE_SHA256)
    if after != source:
        raise AssertionError("original changed during acceptance")
    print(f"PASS: {cases} memory-only source-derived transport/MODE3 cases")
    print(f"original_sha256={artifact.provenance.source_sha256}")
    print(f"prepared_sha256={artifact.provenance.prepared_sha256}")
    print(f"extracted_sha256={artifact.sha256}")
    print("GPL-2.0 derivative; extraction NOT whole-source adoption; legacy entrypoints unmodified")
    print("No hardware/settings/services/candidate writes; no full-driver execution")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
