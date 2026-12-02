"""Pure configuration tests; never read installed settings, source or devices."""

from dataclasses import FrozenInstanceError, replace
import importlib.util
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from integrations.numberpad import configuration as cfg


LEVELS = ("0x01", "0x08", "0x10", "0x18")
# Independently authored, source-shaped legacy numberpad_dev data.
LEGACY = b"""[main]
enabled = 1
idled = 1
brightness = 0x08
default_backlight_level = 0x01
enabled_touchpad_pointer = 3
activation_time = 0.75
top_left_icon_activation_time = 1.25
top_left_icon_slide_func_activation_radius = 900
top_right_icon_slide_func_activation_radius = 1000
top_left_icon_slide_func_activates_numpad = 0
top_left_icon_slide_func_disabled = 2
top_left_icon_brightness_func_disabled = 0
top_left_icon_brightness_func_max_min_only = 0
press_key_when_is_done_untouch = 0
key_repetitions = 1
multitouch = 1
one_touch_key_rotation = 1
distance_to_move_only_pointer = 150
idle_enabled = 1
idle_time = 20
idle_brightness = 25
disable_due_inactivity_time = 180
numpad_disables_sys_numlock = 0
touchpad_disables_numpad = 1
sys_numlock_enables_numpad = 0
"""


def parse(data=b"", levels=LEVELS):
    return cfg.parse_configuration(data, model_backlight_levels=levels)


class ConfigurationTests(unittest.TestCase):
    def test_legacy_defaults_and_source_mapping(self):
        value = parse()
        self.assertEqual(value.schema_version, 1)
        self.assertEqual(value.enabled_touchpad_pointer, 3)
        self.assertEqual(value.activation_time, 1.0)
        self.assertEqual(value.top_left_icon_activation_time, 1.0)
        self.assertEqual(value.top_left_icon_slide_func_activation_radius, 1200.0)
        self.assertEqual(value.top_right_icon_slide_func_activation_radius, 1200.0)
        self.assertTrue(value.top_left_icon_slide_func_activates_numpad)
        self.assertEqual(value.top_left_icon_slide_func_disabled, 0)
        self.assertTrue(value.press_key_when_is_done_untouch)
        self.assertFalse(value.key_repetitions)
        self.assertFalse(value.multitouch)
        self.assertFalse(value.one_touch_key_rotation)
        self.assertEqual(value.distance_to_move_only_pointer, 0.0)
        self.assertFalse(value.idle_enabled)
        self.assertEqual(value.idle_time, 10)
        self.assertEqual(value.idle_brightness, 30.0)
        self.assertEqual(value.disable_due_inactivity_time, 0.0)
        self.assertTrue(value.numpad_disables_sys_numlock)
        self.assertTrue(value.touchpad_disables_numpad)
        self.assertTrue(value.sys_numlock_enables_numpad)
        self.assertFalse(value.top_left_icon_brightness_func_disabled)
        self.assertFalse(value.top_left_icon_brightness_func_max_min_only)
        self.assertEqual(value.default_backlight_level, "0x01")
        self.assertIsNone(value.last_backlight_level)
        self.assertEqual(value.model_backlight_levels, LEVELS)
        self.assertEqual(value.backlight_levels, LEVELS)
        self.assertEqual(value.requested_brightness_index, 3)
        self.assertEqual(value.requested_backlight_level, "0x18")
        fields = value.source_namespace()
        self.assertEqual(fields["brightness"], 3)
        self.assertEqual(fields["backlight_levels"], LEVELS)
        self.assertEqual(fields["support_for_maximum_abs_mt_slots"], 1)
        self.assertIs(type(fields["press_key_when_is_done_untouch"]), int)
        self.assertIs(type(fields["top_left_icon_slide_func_activates_numpad"]), float)
        self.assertEqual(value.unsupported_names, ())
        self.assertEqual(value.ignored_metadata_names, ())

    def test_source_shaped_fixture_and_saved_state_are_not_observation(self):
        value = parse(LEGACY)
        self.assertEqual(value.requested_brightness_index, 1)
        self.assertEqual(value.last_backlight_level, "0x08")
        self.assertEqual(value.activation_time, 0.75)
        self.assertEqual(value.top_left_icon_slide_func_disabled, 2)
        self.assertTrue(value.multitouch)
        self.assertTrue(value.key_repetitions)
        self.assertEqual(value.idle_time, 20)
        self.assertEqual(value.disable_due_inactivity_time, 180.0)
        self.assertEqual(value.ignored_metadata_names, ("main.enabled", "main.idled"))
        fields = value.source_namespace()
        self.assertEqual(fields["support_for_maximum_abs_mt_slots"], 5)
        for name in ("numlock", "is_idled", "enabled", "idled", "system_numlock"):
            self.assertNotIn(name, fields)
            self.assertFalse(hasattr(value, name))
        self.assertEqual(parse(LEGACY.replace(b"enabled = 1\nidled = 1", b"enabled = 0\nidled = 0")), value)

    def test_brightness_preferences_are_distinct_from_runtime_or_readback(self):
        value = parse(b"[main]\nbrightness = 0x08\ndefault_backlight_level = 0x10\n")
        self.assertEqual(value.default_backlight_level, "0x10")
        self.assertEqual(value.last_backlight_level, "0x08")
        self.assertEqual(value.requested_brightness_index, 2)
        self.assertEqual(value.requested_backlight_level, "0x10")
        outside = parse(b"[main]\ndefault_backlight_level = 0x2f\n")
        self.assertIsNone(outside.requested_brightness_index)
        self.assertEqual(outside.requested_backlight_level, "0x2f")
        self.assertIsNone(outside.source_namespace()["brightness"])
        stale = parse(b"[main]\nbrightness = 0xff\n")
        self.assertEqual(stale.last_backlight_level, "0xff")
        self.assertEqual(stale.requested_brightness_index, 3)

    def test_effective_endpoint_table_does_not_mutate_model_or_saved_preference(self):
        value = parse(b"[main]\ntop_left_icon_brightness_func_max_min_only = 1\nbrightness = 0x08\n")
        self.assertEqual(value.model_backlight_levels, LEVELS)
        self.assertEqual(value.backlight_levels, ("0x01", "0x18"))
        self.assertEqual(value.last_backlight_level, "0x08")
        self.assertEqual(value.requested_brightness_index, 1)
        self.assertEqual(parse(b"[main]\ntop_left_icon_brightness_func_max_min_only=1", ("0x01",)).backlight_levels, ("0x01",))

    def test_missing_or_empty_table_never_invents_an_index_or_hardware_support(self):
        empty = cfg.parse_configuration(b"")
        self.assertEqual(empty.model_backlight_levels, ())
        self.assertEqual(empty.backlight_levels, ())
        self.assertIsNone(empty.requested_brightness_index)
        self.assertEqual(empty.requested_backlight_level, "0x01")
        self.assertFalse(empty.top_left_icon_brightness_func_disabled)
        self.assertTrue(empty.source_namespace()["top_left_icon_brightness_func_disabled"])
        self.assertEqual(cfg.DriverConfiguration(), empty)

    def test_unknown_names_and_sections_are_bounded_immutable_and_not_applied(self):
        value = parse(b"[main]\nFuture_FLAG = 1\n[future]\nmode = demo\n[empty]\n")
        self.assertEqual(value.unsupported_names, ("[empty]", "future.mode", "main.future_flag"))
        self.assertNotIn("future_flag", value.source_namespace())
        self.assertNotIn("mode", value.source_namespace())
        with self.assertRaises(FrozenInstanceError):
            value.idle_enabled = True
        self.assertFalse(hasattr(value, "__dict__"))
        fields = value.source_namespace()
        fields["activation_time"] = 123
        self.assertEqual(value.activation_time, 1.0)
        self.assertEqual(value.source_namespace()["activation_time"], 1.0)

    def test_numeric_boundaries_are_explicit_policy_not_device_inference(self):
        value = parse(b"[main]\nactivation_time=0\ntop_left_icon_activation_time=60\nidle_time=86400\ndisable_due_inactivity_time=86400\nidle_brightness=100\ndistance_to_move_only_pointer=65535\ntop_left_icon_slide_func_activation_radius=65535\n")
        self.assertEqual(value.activation_time, 0.0)
        self.assertEqual(value.idle_time, 86400)
        self.assertEqual(value.distance_to_move_only_pointer, 65535.0)
        for mode in range(4):
            self.assertEqual(parse(f"[main]\ntop_left_icon_slide_func_disabled={mode}".encode()).top_left_icon_slide_func_disabled, mode)

    def test_strict_booleans_including_saved_metadata(self):
        names = ("enabled", "idled", "idle_enabled", "multitouch", "key_repetitions",
                 "one_touch_key_rotation", "top_left_icon_slide_func_activates_numpad",
                 "top_left_icon_brightness_func_disabled", "top_left_icon_brightness_func_max_min_only",
                 "numpad_disables_sys_numlock", "touchpad_disables_numpad", "sys_numlock_enables_numpad",
                 "press_key_when_is_done_untouch")
        for name in names:
            for bad in ("true", "False", "yes", "on", "2", "-1", "1.0", "", "01"):
                with self.subTest(name=name, value=bad), self.assertRaises(cfg.ConfigurationError):
                    parse(f"[main]\n{name}={bad}\n".encode())

    def test_rejects_invalid_modes_numbers_and_bytes(self):
        cases = {
            "enabled_touchpad_pointer": ("0", "1", "2", "4", "3.0", "03", "-3"),
            "top_left_icon_slide_func_disabled": ("-1", "4", "1.0", "true"),
            "idle_time": ("1.5", "-1", "86401", "NaN", "inf"),
            "idle_brightness": ("-0.1", "100.1", "nan", "NaN", "inf", "1e309"),
            "activation_time": ("-1", "60.01", "nan", "-inf", "True", "1_0"),
            "top_left_icon_activation_time": ("-1", "61"),
            "disable_due_inactivity_time": ("-1", "86401", "inf"),
            "distance_to_move_only_pointer": ("-1", "65536", "nan"),
            "top_left_icon_slide_func_activation_radius": ("-1", "65536"),
            "top_right_icon_slide_func_activation_radius": ("-1", "65536"),
            "brightness": ("", "256", "0x100", "-1", "0xgg", "1", "0x1"),
            "default_backlight_level": ("0x100", "0xgg", "__import__('os')", "1"),
        }
        for name, values in cases.items():
            for bad in values:
                with self.subTest(name=name, value=bad), self.assertRaises(cfg.ConfigurationError):
                    parse(f"[main]\n{name}={bad}\n".encode())

    def test_rejects_non_ascii_option_names_before_lowercasing(self):
        for section, name in (("main", "\u212aey_repetitions"),
                              ("main", "\u212austom"), ("future", "\u212aey_repetitions")):
            with self.subTest(section=section, name=name), self.assertRaises(cfg.ConfigurationError):
                parse(f"[{section}]\n{name}=1\n".encode("utf-8"))

    def test_ascii_option_names_remain_case_insensitive_including_duplicates(self):
        self.assertTrue(parse(b"[main]\nKEY_Repetitions=1\n").key_repetitions)
        self.assertEqual(parse(b"[main]\nFuture_FLAG=1\n").unsupported_names, ("main.future_flag",))
        for data in (b"[main]\nKEY_Repetitions=1\nkey_repetitions=0\n",
                     b"[future]\nFuture_FLAG=1\nfuture_flag=0\n"):
            with self.subTest(data=data), self.assertRaises(cfg.ConfigurationError):
                parse(data)

    def test_rejects_duplicate_sections_keys_and_default_inheritance(self):
        for data in (b"[main]\nidle_time=1\nidle_time=2", b"[main]\nIdle_Time=1\nidle_time=2",
                     b"[main]\n[main]", b"[other]\nx=1\nx=2", b"[DEFAULT]\nidle_time=1\n[main]",
                     b"[DEFAULT]\n[main]", b"idle_time=2", b"[main]\nidle_time: 2"):
            with self.subTest(data=data), self.assertRaises(cfg.ConfigurationError):
                parse(data)

    def test_rejects_interpolation_multiline_bad_encoding_and_nuls(self):
        for data in (b"[main]\nx=%(idle_time)s", b"[other]\nx=${HOME}", b"[main]\nx=100%",
                     b"[main]\nx=one\n two", b"[main]\nx=\xff", b"\xff\xfe[main]",
                     b"\xef\xbb\xbf[main]", b"[main]\nx=hello\x00world"):
            with self.subTest(data=data), self.assertRaises(cfg.ConfigurationError):
                parse(data)
        self.assertEqual(parse(b"[main]\nx=\xc3\xa9").unsupported_names, ("main.x",))

    def test_bounded_bytes_sections_options_names_and_values(self):
        cases = [b"#" * (cfg.MAX_CONFIGURATION_BYTES + 1),
                 b"\n".join(f"[section{i}]".encode() for i in range(cfg.MAX_SECTIONS + 1)),
                 b"[main]\n" + b"\n".join(f"key{i}=1".encode() for i in range(cfg.MAX_OPTIONS + 1)),
                 b"[main]\n" + b"a" * (cfg.MAX_NAME_LENGTH + 1) + b"=1",
                 b"[" + b"a" * (cfg.MAX_NAME_LENGTH + 1) + b"]",
                 b"[main]\nx=" + b"a" * (cfg.MAX_VALUE_LENGTH + 1)]
        for data in cases:
            with self.subTest(length=len(data)), self.assertRaises(cfg.ConfigurationError):
                parse(data)
        self.assertEqual(parse(b"#" * cfg.MAX_CONFIGURATION_BYTES).activation_time, 1.0)

    def test_construction_and_replace_cannot_bypass_trusted_validation(self):
        for kwargs in ({"schema_version": 2}, {"schema_version": True}, {"enabled_touchpad_pointer": True},
                       {"enabled_touchpad_pointer": 2}, {"idle_enabled": "1"}, {"activation_time": float("nan")},
                       {"activation_time": True}, {"idle_time": 1.5}, {"model_backlight_levels": []},
                       {"model_backlight_levels": ("0x100",)}, {"unsupported_names": ["x"]},
                       {"ignored_metadata_names": ("main.fake",)}, {"unsupported_names": ("main.idle_time",)},
                       {"unsupported_names": ("main.x", "main.x")}, {"last_backlight_level": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(cfg.ConfigurationError):
                cfg.DriverConfiguration(**kwargs)
        with self.assertRaises(cfg.ConfigurationError):
            replace(parse(), idle_brightness=101)
        cfg.validate_configuration(parse())
        class Forged:
            def validate(self):
                raise AssertionError("untrusted validation executed")
        with self.assertRaises(cfg.ConfigurationError):
            cfg.validate_configuration(Forged())

    def test_direct_snapshots_bound_reported_option_and_section_counts(self):
        for names in (tuple(sorted(f"main.future{i}" for i in range(cfg.MAX_OPTIONS + 1))),
                      tuple(sorted(f"section{i}.key" for i in range(cfg.MAX_SECTIONS + 1))),
                      tuple(sorted(f"[section{i}]" for i in range(cfg.MAX_SECTIONS + 1))),
                      ("[future]", "future.key")):
            with self.subTest(names=names), self.assertRaises(cfg.ConfigurationError):
                cfg.DriverConfiguration(unsupported_names=names)

    def test_untrusted_subclass_cannot_supply_its_own_validation(self):
        class Untrusted(cfg.DriverConfiguration):
            def __post_init__(self):
                pass
            def validate(self):
                raise AssertionError("untrusted validation executed")
        value = Untrusted(idle_enabled="not a bool")
        with self.assertRaises(cfg.ConfigurationError):
            cfg.validate_configuration(value)
        with self.assertRaises(cfg.ConfigurationError):
            cfg.DriverConfiguration.source_namespace(value)

    def test_input_types_and_model_table_do_not_invoke_user_objects(self):
        class Trap:
            def __iter__(self):
                raise AssertionError("iteration executed")
            def __str__(self):
                raise AssertionError("conversion executed")
            def __float__(self):
                raise AssertionError("conversion executed")
        for data in ("[main]", bytearray(b"[main]"), Trap()):
            with self.subTest(type=type(data)), self.assertRaises(cfg.ConfigurationError):
                parse(data)
        for levels in ([], Trap(), (Trap(),), ("0x01",) * 257, ("0x01", "0x01")):
            with self.subTest(type=type(levels)), self.assertRaises(cfg.ConfigurationError):
                parse(levels=levels)
        with self.assertRaises(cfg.ConfigurationError):
            cfg.DriverConfiguration(activation_time=Trap())

    def test_import_parser_constructor_mapping_do_not_open_files_or_execute(self):
        with mock.patch("builtins.open", side_effect=AssertionError("open")), \
             mock.patch("os.open", side_effect=AssertionError("os.open")), \
             mock.patch("pathlib.Path.open", side_effect=AssertionError("Path.open")), \
             mock.patch("subprocess.run", side_effect=AssertionError("execution")), \
             mock.patch("os.system", side_effect=AssertionError("execution")):
            # Reloading the shared module would invalidate exact-type checks in
            # consumers already imported by unittest discovery. Exercise a fresh
            # import under a private module name instead.
            name = "numberpad_configuration_import_test"
            spec = importlib.util.spec_from_file_location(name, cfg.__file__)
            isolated = importlib.util.module_from_spec(spec)
            with mock.patch.dict(sys.modules, {name: isolated}):
                spec.loader.exec_module(isolated)
                value = isolated.parse_configuration(LEGACY, model_backlight_levels=LEVELS)
                value.source_namespace()
                isolated.DriverConfiguration()
                isolated.validate_configuration(value)


class ReadConfigurationTests(unittest.TestCase):
    def test_explicit_readonly_path_and_no_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings"
            path.write_bytes(LEGACY)
            before = path.stat()
            value = cfg.read_configuration(path, model_backlight_levels=LEVELS)
            self.assertEqual(value, parse(LEGACY))
            self.assertEqual(path.read_bytes(), LEGACY)
            after = path.stat()
            self.assertEqual((after.st_mtime_ns, after.st_size, after.st_mode),
                             (before.st_mtime_ns, before.st_size, before.st_mode))

    def test_reader_requires_path_and_rejects_missing_directory_symlink_fifo_oversize(self):
        with self.assertRaises(TypeError):
            cfg.read_configuration()
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            target = root / "target"
            target.write_bytes(b"[main]")
            link = root / "link"
            link.symlink_to(target)
            fifo = root / "fifo"
            os.mkfifo(fifo)
            large = root / "large"
            large.write_bytes(b"#" * (cfg.MAX_CONFIGURATION_BYTES + 1))
            for path in (root / "missing", root, link, fifo, large):
                with self.subTest(path=path.name), self.assertRaises(cfg.ConfigurationError):
                    cfg.read_configuration(path)

    def test_reader_flags_are_readonly_and_descriptors_close_on_validation_error(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings"
            path.write_bytes(b"[main]\nidle_enabled=yes")
            original_open, original_close = os.open, os.close
            with mock.patch.object(cfg.os, "open", wraps=original_open) as opened, \
                 mock.patch.object(cfg.os, "close", wraps=original_close) as closed:
                with self.assertRaises(cfg.ConfigurationError):
                    cfg.read_configuration(str(path))
            flags = opened.call_args.args[1]
            self.assertEqual(flags & os.O_ACCMODE, os.O_RDONLY)
            for flag in (os.O_NOFOLLOW, os.O_NONBLOCK, os.O_CLOEXEC):
                self.assertTrue(flags & flag)
            self.assertFalse(flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            closed.assert_called_once()
            self.assertEqual(path.read_bytes(), b"[main]\nidle_enabled=yes")

    def test_reader_accepts_exact_size_and_rejects_truncation_or_same_size_change(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings"
            path.write_bytes(b"#" * cfg.MAX_CONFIGURATION_BYTES)
            self.assertEqual(cfg.read_configuration(path), cfg.DriverConfiguration())
            original_read = os.read
            def truncate(fd, count):
                path.write_bytes(b"")
                return original_read(fd, count)
            with mock.patch.object(cfg.os, "read", side_effect=truncate):
                with self.assertRaises(cfg.ConfigurationError):
                    cfg.read_configuration(path)
            path.write_bytes(b"#initial\n")
            before = path.stat()
            def rewrite(fd, count):
                path.write_bytes(b"#changed\n")
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
                return original_read(fd, count)
            with mock.patch.object(cfg.os, "read", side_effect=rewrite):
                with self.assertRaises(cfg.ConfigurationError):
                    cfg.read_configuration(path)

    def test_reader_rejects_growth_and_invalid_data_without_writing(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings"
            path.write_bytes(b"[main]\n")
            original_read = os.read
            def grow(fd, count):
                with path.open("ab") as stream:
                    stream.write(b"#growth\n")
                return original_read(fd, count)
            with mock.patch.object(cfg.os, "read", side_effect=grow):
                with self.assertRaises(cfg.ConfigurationError):
                    cfg.read_configuration(path)
            path.write_bytes(b"\xff")
            with self.assertRaises(cfg.ConfigurationError):
                cfg.read_configuration(path)
            self.assertEqual(path.read_bytes(), b"\xff")


if __name__ == "__main__":
    unittest.main()
