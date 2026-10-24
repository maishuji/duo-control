"""Synthetic originals only: normal tests never read the installed driver.

The fixtures below were independently authored for extraction control flow;
no upstream GPL source is vendored into tracked fixtures.
"""

import ast
from dataclasses import FrozenInstanceError
import hashlib
import inspect
import unittest
from unittest import mock

from integrations.numberpad import prepare_driver as prep
from integrations.numberpad import source_transport as extraction
import numberpad_source_transport_smoke as smoke


SYNTHETIC = b'''\
import nonexistent_driver_dependency
raise AssertionError("never execute the original module")

def send_value_to_touchpad_via_i2c(value):
    global device_id
    try:
        with SMBus(int(device_id)) as bus:
            bus.i2c_rdwr(i2c_msg.write(device_addr, [0] * 11 + [int(value, 16), 0]))
    except Exception as e:
        log.error("synthetic transport", e)

def activate_numpad():
    global brightness
    pointer_setup()
    send_value_to_touchpad_via_i2c("0x60")
    send_value_to_touchpad_via_i2c("0x01")
    if not top_left_icon_brightness_func_disabled:
        if default_backlight_level != "0x01":
            send_value_to_touchpad_via_i2c(default_backlight_level)
        else:
            try:
                if len(backlight_levels) > brightness:
                    send_value_to_touchpad_via_i2c(backlight_levels[brightness])
            except:
                pass
    config_set(CONFIG_ENABLED, True)

def deactivate_numpad():
    global brightness
    pointer_cleanup()
    send_value_to_touchpad_via_i2c("0x00")
    config_set(CONFIG_ENABLED, False)

def cancel_idle_numpad():
    global brightness
    try:
        brightness_value = backlight_levels[brightness]
        send_value_to_touchpad_via_i2c(brightness_value)
    except:
        send_value_to_touchpad_via_i2c("0x01")
        pass
    config_set(CONFIG_IDLED, False)
    log.info("synthetic idle")
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture_shapes(source):
    names = dict(extraction.ORIGINAL_SHAPES)
    return tuple((node.name, prep._shape_sha256(node))
                 for node in ast.parse(source).body
                 if type(node) is ast.FunctionDef and node.name in names)


class SourceTransportTests(unittest.TestCase):
    def setUp(self):
        shapes = fixture_shapes(SYNTHETIC)
        for target, name, value in (
            (extraction, "SOURCE_SHA256", digest(SYNTHETIC)),
            (extraction, "ORIGINAL_SHAPES", shapes),
            (prep, "FUNCTION_SHAPES", {name: shape for name, shape in shapes
                                      if name != "deactivate_numpad"}),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        prepared_shapes = fixture_shapes(prep.transform(SYNTHETIC))
        patch = mock.patch.object(extraction, "_PREPARED_SHAPES", prepared_shapes)
        patch.start()
        self.addCleanup(patch.stop)

    def artifact(self, source=SYNTHETIC):
        return extraction.extract_transport(source)

    def test_transport_sequences_and_real_mode3_composition_with_tripwires(self):
        self.assertEqual(smoke.run_cases(self.artifact(), prefix=(0,) * 11, suffix=0), 38)

    def test_artifact_and_nested_provenance_are_immutable_and_identified(self):
        artifact = self.artifact()
        self.assertEqual(artifact.sha256, digest(artifact.source_bytes))
        self.assertEqual(artifact.provenance.source_sha256, digest(SYNTHETIC))
        self.assertEqual(artifact.provenance.prepared_sha256, digest(prep.transform(SYNTHETIC)))
        self.assertEqual(artifact.provenance.upstream_commit, prep.UPSTREAM_COMMIT)
        self.assertEqual(artifact.provenance.license, "GPL-2.0")
        self.assertEqual(artifact.provenance.license_sha256, prep.LICENSE_SHA256)
        self.assertEqual(artifact.provenance.original_function_shapes, extraction.ORIGINAL_SHAPES)
        self.assertEqual(artifact.provenance.extracted_function_shapes,
                         tuple((node.name, prep._shape_sha256(node))
                               for node in ast.parse(artifact.source_bytes).body))
        for obj, field in ((artifact, "sha256"), (artifact.provenance, "license")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, field, "changed")
        self.assertEqual(artifact, self.artifact())
        header = artifact.source_bytes.decode()
        self.assertIn("GPL", header)
        self.assertIn("Modified", header)
        self.assertIn(prep.UPSTREAM_COMMIT, header)
        self.assertIn("legacy entrypoints remain unmodified", header)
        self.assertNotIn("MIT", header)

    def test_extraction_is_inert_no_reads_writes_callbacks_or_whole_module_execution(self):
        original = bytes(SYNTHETIC)
        with mock.patch("builtins.open", side_effect=AssertionError("no file access")), \
                mock.patch("os.open", side_effect=AssertionError("no fd access")), \
                mock.patch.object(prep, "prepare", side_effect=AssertionError("no candidate")), \
                mock.patch.object(prep, "transform", wraps=prep.transform) as transform:
            artifact = self.artifact()
        transform.assert_called_once_with(SYNTHETIC)
        self.assertEqual(SYNTHETIC, original)
        self.assertEqual(list(inspect.signature(extraction.extract_transport).parameters), ["source"])
        tree = ast.parse(artifact.source_bytes)
        self.assertEqual(len(tree.body), 3)
        self.assertTrue(all(type(node) is ast.FunctionDef for node in tree.body))
        forbidden = {"brightness", "mode", "numlock", "enabled_touchpad_pointer",
                     "config_set", "pointer_setup", "pointer_cleanup", "grab", "ungrab",
                     "set_touchpad_prop_tap_to_click"}
        assigned = {node.id for node in ast.walk(tree)
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
        referenced = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(assigned & forbidden)
        self.assertFalse((forbidden - {"brightness"}) & referenced)
        self.assertFalse(any(isinstance(node, (ast.Import, ast.ImportFrom, ast.Global))
                             for node in ast.walk(tree)))

    def test_hash_size_and_type_fail_closed_before_transform(self):
        for source in (SYNTHETIC + b"# drift\n", b"", b"x" * (prep.MAX_SOURCE_BYTES + 1),
                       bytearray(SYNTHETIC), SYNTHETIC.decode(), None):
            with self.subTest(type=type(source)), \
                    mock.patch.object(prep, "transform", side_effect=AssertionError("not reached")), \
                    self.assertRaises(extraction.ExtractionError):
                self.artifact(source)

    def test_each_original_shape_including_deactivate_is_pinned_independently(self):
        for name in dict(extraction.ORIGINAL_SHAPES):
            tree = ast.parse(SYNTHETIC)
            function = next(node for node in tree.body
                            if type(node) is ast.FunctionDef and node.name == name)
            function.body.append(ast.Pass())
            changed = ast.unparse(ast.fix_missing_locations(tree)).encode()
            with self.subTest(name=name), \
                    mock.patch.object(extraction, "SOURCE_SHA256", digest(changed)), \
                    mock.patch.object(prep, "transform", side_effect=AssertionError("shape first")), \
                    self.assertRaisesRegex(extraction.ExtractionError, "shape"):
                self.artifact(changed)

    def test_missing_duplicate_nested_and_async_definitions_are_refused(self):
        for replacement in (
            b"def unrelated_disable():",
            b"async def deactivate_numpad():",
        ):
            changed = SYNTHETIC.replace(b"def deactivate_numpad():", replacement)
            with self.subTest(replacement=replacement), \
                    mock.patch.object(extraction, "SOURCE_SHA256", digest(changed)), \
                    self.assertRaises(extraction.ExtractionError):
                self.artifact(changed)
        for extra in (b"\ndef deactivate_numpad():\n    pass\n",
                      b"\ndef outer():\n    def deactivate_numpad():\n        pass\n"):
            changed = SYNTHETIC + extra
            with mock.patch.object(extraction, "SOURCE_SHA256", digest(changed)), \
                    self.assertRaises(extraction.ExtractionError):
                self.artifact(changed)

    def test_definition_time_execution_and_new_dependencies_are_refused_even_if_repinned(self):
        for old, new in (
            (b"def deactivate_numpad():", b"@config_set('bad', True)\ndef deactivate_numpad():"),
            (b"def deactivate_numpad():", b"def deactivate_numpad(value=config_set('bad', True)):"),
            (b"def deactivate_numpad():", b"def deactivate_numpad() -> config_set('bad', True):"),
            (b"[0] * 11", b"arbitrary_callback() * 11"),
        ):
            changed = SYNTHETIC.replace(old, new)
            shapes = fixture_shapes(changed)
            with self.subTest(new=new), \
                    mock.patch.object(extraction, "SOURCE_SHA256", digest(changed)), \
                    mock.patch.object(extraction, "ORIGINAL_SHAPES", shapes), \
                    mock.patch.object(prep, "FUNCTION_SHAPES", {
                        name: shape for name, shape in shapes if name != "deactivate_numpad"}):
                # Repin both stages to exercise the independent closed-surface
                # guard, not merely fail on the prepared identity mismatch.
                prepared_shapes = fixture_shapes(prep.transform(changed))
                with mock.patch.object(extraction, "_PREPARED_SHAPES", prepared_shapes), \
                        self.assertRaises(extraction.ExtractionError):
                    self.artifact(changed)

    def test_prepared_transport_shape_drift_is_refused_before_extraction(self):
        prepared = prep.transform(SYNTHETIC)
        for changed in (
            prepared.replace(b"0x60", b"0x61"),
            prepared.replace(b"        raise\n", b"        pass\n"),
            prepared + b"\ndef deactivate_numpad():\n    pass\n",
        ):
            self.assertNotEqual(changed, prepared)
            with self.subTest(changed=changed[-80:]), \
                    mock.patch.object(prep, "transform", return_value=changed), \
                    self.assertRaises(extraction.ExtractionError):
                self.artifact()

    def test_preparation_failure_is_not_replaced_with_unpatched_or_legacy_fallback(self):
        with mock.patch.object(prep, "transform", side_effect=prep.PreparationError("drift")), \
                self.assertRaises(extraction.ExtractionError):
            self.artifact()

    def test_lookup_precedes_unlock_unexpected_lookup_error_propagates(self):
        events = []

        class Levels(list):
            def __getitem__(self, index):
                events.append("lookup")
                return super().__getitem__(index)

        bus = smoke.MemoryBus(events=events)
        ns, _ = smoke.definitions(self.artifact(), bus, backlight_levels=Levels(["0x02"]))
        ns["enable_transport"]()
        self.assertEqual(events[0], "lookup")
        self.assertEqual(bus.values, [0x60, 1, 2])

        class BrokenLevels(list):
            def __getitem__(self, index):
                raise OSError("not a missing brightness")

        ns, bus = smoke.definitions(self.artifact(), backlight_levels=BrokenLevels(["0x02"]))
        with self.assertRaisesRegex(OSError, "not a missing"):
            ns["enable_transport"]()
        self.assertEqual(bus.events, [])

    def test_missing_required_brightness_policy_refuses_before_io(self):
        for name in ("default_backlight_level", "top_left_icon_brightness_func_disabled"):
            ns, bus = smoke.definitions(self.artifact())
            del ns[name]
            with self.subTest(name=name), self.assertRaises(NameError):
                ns["enable_transport"]()
            self.assertEqual(bus.events, [])

    def test_optional_smoke_reads_only_explicit_pinned_source_not_candidate(self):
        # Only the optional entrypoint reads installed source; substitute synthetic
        # bytes here, and forbid all real file access in the normal suite.
        with mock.patch.object(prep, "_read_pinned", return_value=SYNTHETIC) as read, \
                mock.patch.object(smoke, "run_cases", return_value=38) as run, \
                mock.patch("builtins.open", side_effect=AssertionError("no installed reads")), \
                mock.patch("builtins.print"):
            self.assertEqual(smoke.main(), 0)
        self.assertEqual(read.call_args_list, [mock.call(
            prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES, extraction.SOURCE_SHA256)] * 2)
        self.assertEqual(run.call_args.args[0], self.artifact())


if __name__ == "__main__":
    unittest.main()
