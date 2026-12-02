"""Original synthetic fixtures only; never read or execute an installed driver."""

import ast
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from integrations.numberpad import prepare_driver as prep
import numberpad_driver_candidate_smoke as smoke


# Independently authored minimal control-flow fixtures, not upstream source.
SYNTHETIC = '''\
raise AssertionError("whole module must never execute")

def unrelated():
    return "unchanged"

def send_value_to_touchpad_via_i2c(value):
    global bus_number
    try:
        deliver(value)
    except Exception as problem:
        log.error("synthetic failure", problem)

def activate_numpad():
    global brightness
    pointer_setup()
    send_value_to_touchpad_via_i2c("unlock")
    send_value_to_touchpad_via_i2c("enable")
    if not disabled:
        if preferred != "automatic":
            send_value_to_touchpad_via_i2c(preferred)
        else:
            try:
                if len(backlight_levels) > brightness:
                    send_value_to_touchpad_via_i2c(backlight_levels[brightness])
            except:
                pass
    config_set("enabled", True)

def cancel_idle_numpad():
    global brightness
    try:
        brightness_value = backlight_levels[brightness]
        send_value_to_touchpad_via_i2c(brightness_value)
    except:
        send_value_to_touchpad_via_i2c("0x01")
        pass
    config_set("idle", False)
    log.info("synthetic done")
'''
LICENSE = b"Synthetic test license identity; not the upstream license.\n"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def shapes(text):
    return {node.name: prep._shape_sha256(node)
            for node in ast.parse(text).body
            if isinstance(node, ast.FunctionDef) and node.name in prep.FUNCTION_SHAPES}


def isolated_functions(text, **namespace):
    """Execute only explicitly selected definitions against in-memory fakes."""
    nodes = [node for node in ast.parse(text).body
             if isinstance(node, ast.FunctionDef) and node.name in prep.FUNCTION_SHAPES]
    if len(nodes) != 3:
        raise AssertionError("expected exactly three definitions")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<three synthetic functions>", "exec"), namespace)
    return namespace


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / ".private").mkdir()
        self.source = self.root / "input.py"
        self.source.write_text(SYNTHETIC)
        self.license = self.root / "license.txt"
        self.license.write_bytes(LICENSE)
        for name, value in {
            "PROJECT_ROOT": self.project,
            "SOURCE_SHA256": digest(SYNTHETIC.encode()),
            "LICENSE_SHA256": digest(LICENSE),
            "FUNCTION_SHAPES": shapes(SYNTHETIC),
        }.items():
            patch = mock.patch.object(prep, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.output = self.project / ".private" / "numberpad-driver-candidate"

    def prepare(self):
        return prep.prepare(self.source, self.license)

    def assert_unpublished(self):
        self.assertEqual(list((self.project / ".private").iterdir()), [])

    def test_prepare_preserves_original_inputs_license_and_unrelated_code(self):
        before = self.source.read_bytes()
        self.assertEqual(self.prepare(), self.output)
        candidate = (self.output / "numberpad.py").read_bytes()
        compile(candidate, "<compile only>", "exec")
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual((self.output / "LICENSE.md").read_bytes(), LICENSE)
        manifest = json.loads((self.output / "provenance.json").read_text())
        self.assertEqual(manifest["source_sha256"], digest(before))
        self.assertEqual(manifest["candidate_sha256"], digest(candidate))
        self.assertEqual(manifest["license_sha256"], digest(LICENSE))
        self.assertEqual(manifest["upstream_commit"], prep.UPSTREAM_COMMIT)
        self.assertFalse(manifest["deployment_ready"])
        notice = (self.output / "NOTICE.txt").read_text()
        for word in ("NOT deployment-ready", "GPL", "NumLock", "tapping", "lifecycle", "races"):
            self.assertIn(word, notice)
        self.assertIn('def unrelated():\n    return "unchanged"', candidate.decode())
        self.assertEqual(set(p.name for p in self.output.iterdir()),
                         {"numberpad.py", "LICENSE.md", "provenance.json", "NOTICE.txt"})
        original_ast = ast.parse(before)
        new_ast = ast.parse(candidate)
        for old, new in zip(original_ast.body, new_ast.body):
            if not isinstance(old, ast.FunctionDef) or old.name not in prep.FUNCTION_SHAPES:
                self.assertEqual(ast.dump(old), ast.dump(new))

    def test_source_and_license_hash_mismatches_fail_closed(self):
        for path in (self.source, self.license):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                with self.assertRaisesRegex(prep.PreparationError, "SHA-256"):
                    self.prepare()
                path.write_bytes(original)
                self.assert_unpublished()

    def test_ast_drift_is_rejected_even_with_matching_file_identity(self):
        for changed in (
            SYNTHETIC.replace('deliver(value)', 'other_delivery(value)'),
            SYNTHETIC + '\ndef activate_numpad():\n    pass\n',
            SYNTHETIC.replace('def cancel_idle_numpad():', 'def renamed():')
        ):
            with self.subTest(changed=changed[-80:]):
                self.source.write_text(changed)
                with mock.patch.object(prep, "SOURCE_SHA256", digest(changed.encode())):
                    with self.assertRaisesRegex(prep.PreparationError, "shape|definitions"):
                        self.prepare()
                self.assert_unpublished()

    def test_input_size_and_nonregular_and_symlink_refusal(self):
        with mock.patch.object(prep, "MAX_SOURCE_BYTES", 16):
            with self.assertRaisesRegex(prep.PreparationError, "bounded|large"):
                self.prepare()
        real = self.root / "real.py"
        self.source.rename(real)
        self.source.symlink_to(real)
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.source.unlink()
        self.source.mkdir()
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.assert_unpublished()

    def test_existing_directory_file_or_dangling_output_symlink_is_never_touched(self):
        for kind in ("directory", "file", "symlink"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    self.output.mkdir()
                elif kind == "file":
                    self.output.write_text("do not overwrite")
                else:
                    self.output.symlink_to(self.root / "absent")
                with self.assertRaises(prep.PreparationError):
                    self.prepare()
                if kind == "directory":
                    self.output.rmdir()
                else:
                    self.output.unlink()

    def test_private_parent_symlink_and_project_ancestor_symlink_refused(self):
        private = self.project / ".private"
        private.rmdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        private.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.assertEqual(list(elsewhere.iterdir()), [])
        private.unlink()
        private.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        with mock.patch.object(prep, "PROJECT_ROOT", alias):
            with self.assertRaises(prep.PreparationError):
                self.prepare()
        self.assert_unpublished()

    def test_cli_has_no_output_override(self):
        with mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit) as error:
                prep.main(["--license", str(self.license), "--output", str(self.root / "outside")])
        self.assertEqual(error.exception.code, 2)
        self.assertFalse((self.root / "outside").exists())

    def test_cli_requires_explicit_license_before_any_preparation(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            with mock.patch.object(prep, "prepare") as prepare:
                with self.assertRaises(SystemExit) as error:
                    prep.main([])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("--license", stderr.getvalue())
        prepare.assert_not_called()
        self.assert_unpublished()

    def test_cli_explicit_license_preserves_default_source(self):
        with mock.patch("sys.stdout"):
            with mock.patch.object(prep, "prepare", return_value=self.output) as prepare:
                self.assertEqual(prep.main(["--license", str(self.license)]), 0)
        prepare.assert_called_once_with(prep.DEFAULT_SOURCE, self.license)
        self.assert_unpublished()

    def test_prepare_requires_both_input_paths_without_reading_defaults(self):
        with mock.patch.object(prep, "_prepare") as prepare:
            for args in ((), (self.source,)):
                with self.subTest(args=args), self.assertRaises(TypeError):
                    prep.prepare(*args)
        prepare.assert_not_called()
        self.assertFalse(hasattr(prep, "DEFAULT_LICENSE"))
        self.assert_unpublished()

    def test_compile_write_and_publish_failures_cleanup_staging(self):
        failures = (
            mock.patch.object(prep, "compile", side_effect=SyntaxError("test syntax"), create=True),
            mock.patch.object(prep, "_write_file", side_effect=OSError("test write")),
            mock.patch.object(prep, "_publish", side_effect=OSError("test rename")),
        )
        for patch in failures:
            with self.subTest(patch=patch):
                with patch, self.assertRaises(prep.PreparationError):
                    self.prepare()
                self.assert_unpublished()

    def test_atomic_publish_refuses_racing_existing_empty_directory(self):
        publish = prep._publish

        def race(parent_fd, staging_name):
            self.output.mkdir()
            return publish(parent_fd, staging_name)

        with mock.patch.object(prep, "_publish", side_effect=race):
            with self.assertRaises(prep.PreparationError):
                self.prepare()
        self.assertTrue(self.output.is_dir())
        self.assertEqual(list((self.project / ".private").iterdir()), [self.output])

    def test_partial_write_failure_and_interrupt_cleanup_owned_files(self):
        write = prep._write_file
        for failure in (OSError("partial write"), KeyboardInterrupt()):
            calls = []

            def fail_after_first(fd, name, data):
                calls.append(name)
                write(fd, name, data)
                if len(calls) == 2:
                    raise failure

            with mock.patch.object(prep, "_write_file", side_effect=fail_after_first):
                expected = prep.PreparationError if isinstance(failure, OSError) else KeyboardInterrupt
                with self.assertRaises(expected):
                    self.prepare()
            self.assert_unpublished()

    def test_unavailable_atomic_noreplace_has_no_unsafe_fallback(self):
        with mock.patch.object(prep.ctypes, "CDLL", return_value=object()):
            with self.assertRaisesRegex(prep.PreparationError, "renameat2"):
                self.prepare()
        self.assert_unpublished()

    def test_license_symlink_fifo_and_private_nondirectory_refused(self):
        real_license = self.root / "real-license"
        self.license.rename(real_license)
        self.license.symlink_to(real_license)
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.license.unlink()
        real_license.rename(self.license)
        self.source.unlink()
        os.mkfifo(self.source)
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.source.unlink()
        self.source.write_text(SYNTHETIC)
        private = self.project / ".private"
        private.rmdir()
        private.write_text("keep")
        with self.assertRaises(prep.PreparationError):
            self.prepare()
        self.assertEqual(private.read_text(), "keep")

    def test_source_and_license_change_during_read_is_bounded(self):
        with mock.patch.object(prep.os, "fstat", return_value=mock.Mock(st_mode=0o100600, st_size=1)):
            with mock.patch.object(prep, "MAX_SOURCE_BYTES", 16):
                with self.assertRaisesRegex(prep.PreparationError, "large"):
                    self.prepare()
        self.assert_unpublished()

    def test_notice_does_not_change_multiline_module_docstring(self):
        source = '"""Synthetic module\nwith a multiline\nstring."""\n' + SYNTHETIC
        self.source.write_text(source)
        with mock.patch.object(prep, "SOURCE_SHA256", digest(source.encode())):
            self.prepare()
        candidate_tree = ast.parse((self.output / "numberpad.py").read_bytes())
        self.assertEqual(ast.get_docstring(candidate_tree), ast.get_docstring(ast.parse(source)))

    def test_no_input_or_output_bytecode_is_created(self):
        self.prepare()
        self.assertEqual(list(self.root.rglob("*.pyc")), [])

    def functions(self, **overrides):
        candidate = prep.transform(SYNTHETIC.encode()).decode()
        namespace = dict(log=mock.Mock(), deliver=mock.Mock(), pointer_setup=mock.Mock(),
                         config_set=mock.Mock(), disabled=False, preferred="automatic",
                         backlight_levels=["0x03"], brightness=0)
        namespace.update(overrides)
        return isolated_functions(candidate, **namespace)

    def test_transport_logs_and_reraises_same_exception(self):
        error = OSError("in-memory transport failure")
        ns = self.functions(deliver=mock.Mock(side_effect=error))
        with self.assertRaises(OSError) as raised:
            ns["send_value_to_touchpad_via_i2c"]("0x02")
        self.assertIs(raised.exception, error)
        ns["log"].error.assert_called_once()

    def test_activation_success_order_and_existing_direct_preference(self):
        for overrides, expected in (
            ({}, ["unlock", "enable", "0x03"]),
            ({"disabled": True}, ["unlock", "enable"]),
            ({"preferred": "0x05"}, ["unlock", "enable", "0x05"]),
        ):
            ns = self.functions(**overrides)
            ns["activate_numpad"]()
            self.assertEqual(ns["deliver"].call_args_list, [mock.call(v) for v in expected])
            ns["config_set"].assert_called_once_with("enabled", True)
            ns["pointer_setup"].assert_called_once()

    def test_invalid_explicit_default_raises_before_mandatory_transport(self):
        for value in ("not-hex", "0x100", "-0x01", None, 3):
            with self.subTest(value=value):
                ns = self.functions(preferred=value)
                with self.assertRaises((ValueError, TypeError)):
                    ns["activate_numpad"]()
                ns["deliver"].assert_not_called()
                ns["config_set"].assert_not_called()
                ns["log"].error.assert_not_called()

    def test_valid_explicit_byte_boundaries_and_disabled_branch_are_preserved(self):
        for overrides, expected in (
            ({"preferred": "0x00"}, ["unlock", "enable", "0x00"]),
            ({"preferred": "0xff", "brightness": None, "backlight_levels": None},
             ["unlock", "enable", "0xff"]),
            ({"brightness": 1, "backlight_levels": ["0x02", "0x04"]},
             ["unlock", "enable", "0x04"]),
            ({"disabled": True, "preferred": "invalid"}, ["unlock", "enable"]),
        ):
            with self.subTest(overrides=overrides):
                ns = self.functions(**overrides)
                ns["activate_numpad"]()
                self.assertEqual(ns["deliver"].call_args_list, [mock.call(v) for v in expected])
                ns["config_set"].assert_called_once_with("enabled", True)

    def test_activation_propagates_failure_on_each_transport_without_config_success(self):
        for fail_on in (1, 2, 3):
            attempts = []
            error = OSError("transport")

            def fail(value):
                attempts.append(value)
                if len(attempts) == fail_on:
                    raise error

            ns = self.functions(deliver=fail)
            with self.assertRaises(OSError) as raised:
                ns["activate_numpad"]()
            self.assertIs(raised.exception, error)
            self.assertEqual(len(attempts), fail_on)
            ns["config_set"].assert_not_called()

    def test_missing_or_invalid_optional_brightness_is_tolerated_before_io(self):
        for value in (None, "bad-index", 99):
            ns = self.functions(brightness=value)
            ns["activate_numpad"]()
            self.assertEqual(ns["deliver"].call_args_list, [mock.call("unlock"), mock.call("enable")])
        for levels in (["not-hex"], [None], ["0x100"]):
            ns = self.functions(backlight_levels=levels)
            ns["activate_numpad"]()
            self.assertEqual(ns["deliver"].call_count, 2)
        ns = self.functions()
        del ns["brightness"]
        ns["activate_numpad"]()
        self.assertEqual(ns["deliver"].call_count, 2)

    def test_optional_lookup_happens_before_any_transport(self):
        events = []

        class Levels(list):
            def __getitem__(self, key):
                events.append("lookup")
                return super().__getitem__(key)

        ns = self.functions(backlight_levels=Levels(["0x02"]),
                            deliver=lambda value: events.append(value))
        ns["activate_numpad"]()
        self.assertEqual(events, ["lookup", "unlock", "enable", "0x02"])

    def test_idle_has_one_attempt_and_fallback_only_for_lookup_errors(self):
        for brightness, levels, expected in (
            (0, ["0x04"], "0x04"), (99, [], "0x01"),
            (None, ["0x04"], "0x01"), (0, ["bad"], "0x01"),
            (0, [None], "0x01"), (0, ["0x100"], "0x01"),
        ):
            for failure in (None, OSError("transport")):
                with self.subTest(brightness=brightness, levels=levels, failure=failure):
                    ns = self.functions(brightness=brightness, backlight_levels=levels,
                                        deliver=mock.Mock(side_effect=failure))
                    if failure:
                        with self.assertRaises(OSError):
                            ns["cancel_idle_numpad"]()
                        ns["config_set"].assert_not_called()
                    else:
                        ns["cancel_idle_numpad"]()
                        ns["config_set"].assert_called_once_with("idle", False)
                    ns["deliver"].assert_called_once_with(expected)
        ns = self.functions()
        del ns["brightness"]
        ns["cancel_idle_numpad"]()
        ns["deliver"].assert_called_once_with("0x01")

    def test_unexpected_lookup_failure_is_not_misreported_as_missing_brightness(self):
        class BrokenLevels(list):
            def __getitem__(self, key):
                raise RuntimeError("not a lookup error")

        for name in ("activate_numpad", "cancel_idle_numpad"):
            ns = self.functions(backlight_levels=BrokenLevels(["0x02"]))
            with self.assertRaises(RuntimeError):
                ns[name]()
            ns["deliver"].assert_not_called()


class EncoderTests(unittest.TestCase):
    def test_fake_encoder_rejects_every_nonbyte_element(self):
        transport = smoke.FakeTransport()
        for index in (0, 11, 12):
            for value in (-1, 256, "3", None, 3.0, True):
                with self.subTest(index=index, value=value):
                    payload = [0] * 13
                    payload[index] = value
                    with self.assertRaises((TypeError, ValueError)):
                        transport.encode(0x38, payload)
        self.assertEqual(transport.opens, 0)
        self.assertEqual(transport.values, [])
        self.assertEqual(transport.encode(0x38, [255] * 13), 255)


class SmokeModeTests(unittest.TestCase):
    def test_in_memory_mode_never_opens_or_publishes_candidate(self):
        with mock.patch.object(prep, "_read_pinned", return_value=SYNTHETIC.encode()) as read:
            with mock.patch.object(prep, "transform", return_value=SYNTHETIC.encode()) as transform:
                with mock.patch.object(prep, "_open_directory") as open_output:
                    with mock.patch.object(prep, "_publish") as publish:
                        with mock.patch.object(smoke, "run_fake_cases", return_value=39) as cases:
                            with mock.patch("sys.stdout"):
                                self.assertEqual(smoke.main(["--in-memory"]), 0)
        self.assertEqual(read.call_args_list, [
            mock.call(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, prep.SOURCE_SHA256),
            mock.call(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, prep.SOURCE_SHA256),
        ])
        transform.assert_called_once_with(SYNTHETIC.encode())
        open_output.assert_not_called()
        publish.assert_not_called()
        self.assertEqual(len(cases.call_args.args[0]), 3)
        self.assertTrue(all(isinstance(node, ast.FunctionDef) for node in cases.call_args.args[0]))


class ShapeNormalizationTests(unittest.TestCase):
    """Golden synthetic shapes; normal discovery never reads an installed driver."""

    def function(self):
        return next(node for node in ast.parse(SYNTHETIC).body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "send_value_to_touchpad_via_i2c")

    def test_reviewed_empty_type_params_matches_version_independent_golden(self):
        original = self.function()
        before = ast.dump(original)
        for include_type_params in (False, True):
            node = copy.deepcopy(original)
            node._fields = tuple(field for field in node._fields if field != "type_params")
            if hasattr(node, "type_params"):
                del node.type_params
            if include_type_params:
                node._fields += ("type_params",)
                node.type_params = []
            with self.subTest(include_type_params=include_type_params):
                self.assertEqual(prep._shape_sha256(node),
                                 "af63a41c9a37d6a3063a4716f7beb07b96d06503d9eab67bd03b4838c529282e")
        self.assertEqual(ast.dump(original), before)

    def test_nonempty_invalid_or_unknown_shape_fields_fail_closed(self):
        original = self.function()
        for value in ([ast.Name(id="T", ctx=ast.Load())], None, ()):
            node = copy.deepcopy(original)
            if "type_params" not in node._fields:
                node._fields += ("type_params",)
            node.type_params = value
            with self.subTest(value=value), self.assertRaises(prep.PreparationError):
                prep._shape_sha256(node)
        node = copy.deepcopy(original)
        node._fields += ("future_field",)
        node.future_field = []
        with self.assertRaises(prep.PreparationError):
            prep._shape_sha256(node)

    def test_normal_fixture_transformation_does_not_read_host_source(self):
        with mock.patch.object(prep, "FUNCTION_SHAPES", shapes(SYNTHETIC)):
            with mock.patch.object(prep, "_read_bounded", side_effect=AssertionError("host read")):
                transformed = prep.transform(SYNTHETIC.encode())
        compile(transformed, "<synthetic transformed definitions only>", "exec")


if __name__ == "__main__":
    unittest.main()
