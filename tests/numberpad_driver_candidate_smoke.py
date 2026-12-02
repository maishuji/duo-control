"""Offline acceptance: compile a pinned candidate, execute ONLY three AST defs.

Run from the repository root with:
PYTHONPATH=. python3 -B tests/numberpad_driver_candidate_smoke.py --in-memory

--in-memory transforms the pinned source without writing or using any published
candidate. Without it, acceptance requires the existing candidate to match the
current transformation; stale candidates are rejected, never overwritten.

No driver imports, hardware, real SMBus, configuration, bus or service actions.
The complete original/candidate modules are parsed/compiled, NEVER executed.
"""

import argparse
import ast
import json
import os
import unittest
from unittest import mock

from integrations.numberpad import prepare_driver as prep


class FakeTransport:
    """SMBus context manager and message encoder confined to process memory."""

    def __init__(self, failure_at=None, phase="write"):
        self.failure_at = failure_at
        self.phase = phase
        self.opens = 0
        self.values = []
        self.error = OSError("in-memory SMBus failure")

    def bus(self, number):
        if number != 7:
            raise AssertionError("unexpected fake bus number")
        self.opens += 1
        return self

    def __enter__(self):
        if self.opens == self.failure_at and self.phase == "enter":
            raise self.error
        return self

    def __exit__(self, *exception):
        if self.opens == self.failure_at and self.phase == "exit":
            raise self.error
        return False

    def encode(self, address, payload):
        if address != 0x38 or len(payload) != 13:
            raise AssertionError("unexpected synthetic message shape")
        if any(type(value) is not int or not 0 <= value <= 255 for value in payload):
            raise ValueError("fake I2C payload elements must be integer bytes")
        return payload[11]

    def i2c_rdwr(self, value):
        self.values.append(value)
        if self.opens == self.failure_at and self.phase == "write":
            raise self.error


def fake_namespace(functions, transport=None, **overrides):
    """Evaluate definitions only; their dependencies are exclusively fakes."""
    transport = transport or FakeTransport()
    namespace = {
        "__builtins__": {name: value for name, value in (
            ("int", int), ("len", len), ("Exception", Exception),
            ("NameError", NameError), ("LookupError", LookupError),
            ("TypeError", TypeError), ("ValueError", ValueError),
        )},
        "SMBus": transport.bus,
        "i2c_msg": mock.Mock(write=transport.encode),
        "device_id": "7", "device_addr": 0x38,
        "log": mock.Mock(), "config_set": mock.Mock(),
        "CONFIG_IDLED": "fake-idled", "CONFIG_ENABLED": "fake-enabled",
        "grab": mock.Mock(), "set_touchpad_prop_tap_to_click": mock.Mock(),
        "brightness": 0, "backlight_levels": ["0x03"],
        "default_backlight_level": "0x01", "enabled_touchpad_pointer": 1,
        "top_left_icon_brightness_func_disabled": False,
    }
    namespace.update(overrides)
    definitions = ast.Module(body=functions, type_ignores=[])
    exec(compile(definitions, "<only three validated functions; fake dependencies>", "exec"), namespace)
    return namespace, transport


def run_fake_cases(functions):
    """Check real transformed definitions, not the complete candidate module."""
    check = unittest.TestCase()
    cases = 0
    for phase in ("enter", "write", "exit"):
        for fail_on in (1, 2, 3):
            transport = FakeTransport(fail_on, phase)
            ns, _ = fake_namespace(functions, transport)
            with check.assertRaises(OSError) as raised:
                ns["activate_numpad"]()
            check.assertIs(raised.exception, transport.error)
            check.assertEqual(transport.opens, fail_on)
            ns["log"].error.assert_called_once()
            ns["config_set"].assert_not_called()
            cases += 1

    for overrides, values in (
        ({}, [0x60, 1, 3]),
        ({"default_backlight_level": "0x05"}, [0x60, 1, 5]),
        ({"default_backlight_level": "0x00"}, [0x60, 1, 0]),
        ({"default_backlight_level": "0xff"}, [0x60, 1, 255]),
        ({"top_left_icon_brightness_func_disabled": True,
          "default_backlight_level": "invalid"}, [0x60, 1]),
        ({"top_left_icon_brightness_func_disabled": True}, [0x60, 1]),
        ({"brightness": None}, [0x60, 1]),
        ({"brightness": 99}, [0x60, 1]),
        ({"backlight_levels": ["not hexadecimal"]}, [0x60, 1]),
        ({"backlight_levels": ["0x100"]}, [0x60, 1]),
        ({"backlight_levels": ["-0x01"]}, [0x60, 1]),
        ({"backlight_levels": [None]}, [0x60, 1]),
    ):
        ns, transport = fake_namespace(functions, **overrides)
        ns["activate_numpad"]()
        check.assertEqual(transport.values, values)
        ns["config_set"].assert_called_once_with("fake-enabled", True)
        cases += 1

    for value in ("not-hex", "0x100", "-0x01", None, 3):
        ns, transport = fake_namespace(functions, default_backlight_level=value)
        with check.assertRaises((ValueError, TypeError)):
            ns["activate_numpad"]()
        check.assertEqual(transport.opens, 0)
        check.assertEqual(transport.values, [])
        ns["config_set"].assert_not_called()
        ns["log"].error.assert_not_called()
        cases += 1

    events = []

    class ObservedLevels(list):
        def __getitem__(self, key):
            events.append("lookup")
            return super().__getitem__(key)

    ns, transport = fake_namespace(functions, backlight_levels=ObservedLevels(["0x02"]))
    bus = ns["SMBus"]

    def record_bus(number):
        events.append("transport")
        return bus(number)

    ns["SMBus"] = record_bus
    ns["activate_numpad"]()
    check.assertEqual(events, ["lookup", "transport", "transport", "transport"])
    cases += 1

    for overrides, expected in (
        ({}, 3), ({"brightness": None}, 1), ({"brightness": 99}, 1),
        ({"backlight_levels": ["bad"]}, 1),
        ({"backlight_levels": ["0x100"]}, 1),
    ):
        for fail in (False, True):
            ns, transport = fake_namespace(functions, FakeTransport(1 if fail else None), **overrides)
            if fail:
                with check.assertRaises(OSError):
                    ns["cancel_idle_numpad"]()
                ns["config_set"].assert_not_called()
            else:
                ns["cancel_idle_numpad"]()
                ns["config_set"].assert_called_once_with("fake-idled", False)
            check.assertEqual(transport.opens, 1)
            check.assertEqual(transport.values, [expected])
            cases += 1

    for name, expected in (("activate_numpad", [0x60, 1]), ("cancel_idle_numpad", [1])):
        ns, transport = fake_namespace(functions)
        del ns["brightness"]
        ns[name]()
        check.assertEqual(transport.values, expected)
        cases += 1
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in-memory", action="store_true")
    args = parser.parse_args(argv)
    source = prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, prep.SOURCE_SHA256)
    try:
        transformed = prep.transform(source)
        check = unittest.TestCase()
        if args.in_memory:
            candidate = transformed
        else:
            output = prep.PROJECT_ROOT / ".private" / prep.OUTPUT_NAME
            # Verify output ancestors without importing from that directory.
            fd = prep._open_directory(output)
            os.close(fd)
            # The manifest is bounded metadata, not a trust anchor; the source is.
            manifest_bytes = prep._read_bounded(output / "provenance.json", 8192)
            manifest = json.loads(manifest_bytes)
            check.assertEqual(manifest["source_sha256"], prep.SOURCE_SHA256)
            check.assertEqual(manifest["upstream_commit"], prep.UPSTREAM_COMMIT)
            check.assertEqual(manifest["license_sha256"], prep.LICENSE_SHA256)
            check.assertIs(manifest["deployment_ready"], False)
            prep._read_pinned(output / "LICENSE.md", prep.MAX_LICENSE_BYTES, prep.LICENSE_SHA256)
            candidate = prep._read_pinned(output / "numberpad.py", prep.MAX_SOURCE_BYTES + 8192,
                                          manifest["candidate_sha256"])
        tree = ast.parse(candidate)
        check.assertEqual(ast.dump(tree), ast.dump(ast.parse(transformed)),
                          "published candidate is stale; refusing acceptance, use --in-memory to test current transform")
        compile(candidate, "<real candidate: compile only>", "exec")
        functions = [node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name in prep.FUNCTION_SHAPES]
        check.assertEqual(len(functions), 3)
        # Definition-time decorators/default expressions would execute, so refuse them.
        for function in functions:
            check.assertFalse(function.decorator_list)
            check.assertFalse(function.args.defaults)
            check.assertFalse(function.args.kw_defaults)
        cases = run_fake_cases(functions)
        print(f"PASS: {cases} in-memory cases; only three function AST definitions executed")
        print(f"source_sha256={prep.SOURCE_SHA256}")
        label = "in_memory_transform_sha256" if args.in_memory else "candidate_sha256"
        print(f"{label}={prep._sha256(candidate)}")
        print("NOT deployment-ready; no hardware/full-driver execution")
        return 0
    finally:
        after = prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, prep.SOURCE_SHA256)
        if after != source:
            raise AssertionError("source changed during offline acceptance")


if __name__ == "__main__":
    raise SystemExit(main())
