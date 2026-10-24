# SPDX-License-Identifier: GPL-2.0-only
"""Pure, versioned preferences for the selected MODE3 source owner.

Keys/defaults and table selection were statically reviewed against GPLv2 upstream
asus-numberpad-driver commit 0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2, numberpad.py
SHA-256 c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f
(CONFIG_* and load_all_config_values). No upstream module/layout is imported.

This is a deliberately stricter parser, not the legacy loader/writer. Booleans
are exactly 0/1; enabled_touchpad_pointer is exactly 3. Slide-disable selectors
retain 0..3. Conservative *application policy* bounds (not hardware inference):
activation delays 0..60 seconds, inactivity/idle 0..86400 seconds, coordinate
radii/distances 0..65535 units, idle brightness 0..100 percent, hexadecimal byte
levels 0x00..0xff, at most 256 distinct model levels. No geometry adjustments,
layout discovery, persistence, state observation, polling or runtime application.

The legacy default 0x01 selects a saved brightness, or the final effective table
entry if absent/stale. An explicit other default is a requested byte; its index
is None unless it belongs to the supplied effective table. Empty tables never
invent an index. These are preferences, NOT physical brightness readback. The
source namespace's brightness is only an owner-installable *requested* index;
installing/reloading it requires the runtime owner's separate admission rules.
Saved enabled/idled are validated but discarded, never requests or observations.
Unknown options/sections are reported as sorted immutable qualified names; an
empty unknown section is represented as [section]. They are never applied.
"""

import configparser
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PosixPath

SCHEMA_VERSION = 1
MAX_CONFIGURATION_BYTES = 16 * 1024
MAX_SECTIONS = 8
MAX_OPTIONS = 128
MAX_NAME_LENGTH = 64
MAX_VALUE_LENGTH = 256
MAX_BACKLIGHT_LEVELS = 256

_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_-]{0,63}\Z")
_BYTE = re.compile(r"0x[0-9a-fA-F]{2}\Z")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_INTEGER = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_BOOLEAN_NAMES = (
    "numpad_disables_sys_numlock", "touchpad_disables_numpad", "key_repetitions",
    "multitouch", "one_touch_key_rotation", "sys_numlock_enables_numpad",
    "top_left_icon_slide_func_activates_numpad", "press_key_when_is_done_untouch",
    "top_left_icon_brightness_func_max_min_only", "top_left_icon_brightness_func_disabled",
    "idle_enabled",
)
_FLOAT_BOUNDS = {
    "disable_due_inactivity_time": 86400,
    "activation_time": 60,
    "top_left_icon_activation_time": 60,
    "top_left_icon_slide_func_activation_radius": 65535,
    "top_right_icon_slide_func_activation_radius": 65535,
    "distance_to_move_only_pointer": 65535,
    "idle_brightness": 100,
}
_INTEGER_BOUNDS = {"idle_time": 86400, "top_left_icon_slide_func_disabled": 3}
_METADATA_NAMES = ("main.enabled", "main.idled")
_SOURCE_NAMES = (_BOOLEAN_NAMES + tuple(_FLOAT_BOUNDS) + tuple(_INTEGER_BOUNDS)
                 + ("enabled_touchpad_pointer", "default_backlight_level"))
_KNOWN_OPTIONS = frozenset(_SOURCE_NAMES + ("enabled", "idled", "brightness"))


class ConfigurationError(ValueError):
    """Invalid, unsupported-version, oversized or unsafe configuration input."""


def _validate_byte(value, name):
    if type(value) is not str or not _BYTE.fullmatch(value):
        raise ConfigurationError(f"{name} must be a 0x-prefixed two-digit hexadecimal byte")


def _validate_levels(levels):
    if type(levels) is not tuple or len(levels) > MAX_BACKLIGHT_LEVELS:
        raise ConfigurationError("model_backlight_levels must be an explicit bounded tuple")
    seen = set()
    for value in levels:
        _validate_byte(value, "model_backlight_levels entry")
        number = int(value, 16)
        if number in seen:
            raise ConfigurationError("model_backlight_levels must contain distinct bytes")
        seen.add(number)


@dataclass(frozen=True, slots=True)
class DriverConfiguration:
    """Validated immutable preferences; construction performs no I/O or callbacks.

    model_backlight_levels must come from an explicitly supplied reviewed layout.
    Boolean fields are real bools; numeric fields exclude bools and user objects.
    Call validate_configuration at a trust boundary, not an instance validator.
    """

    schema_version: int = SCHEMA_VERSION
    model_backlight_levels: tuple[str, ...] = ()
    numpad_disables_sys_numlock: bool = True
    disable_due_inactivity_time: float = 0.0
    touchpad_disables_numpad: bool = True
    key_repetitions: bool = False
    multitouch: bool = False
    one_touch_key_rotation: bool = False
    activation_time: float = 1.0
    sys_numlock_enables_numpad: bool = True
    top_left_icon_activation_time: float = 1.0
    top_left_icon_slide_func_activation_radius: float = 1200.0
    top_left_icon_slide_func_activates_numpad: bool = True
    top_right_icon_slide_func_activation_radius: float = 1200.0
    enabled_touchpad_pointer: int = 3
    press_key_when_is_done_untouch: bool = True
    top_left_icon_brightness_func_max_min_only: bool = False
    default_backlight_level: str = "0x01"
    last_backlight_level: str | None = None
    top_left_icon_brightness_func_disabled: bool = False
    distance_to_move_only_pointer: float = 0.0
    idle_brightness: float = 30.0
    idle_enabled: bool = False
    idle_time: int = 10
    top_left_icon_slide_func_disabled: int = 0
    ignored_metadata_names: tuple[str, ...] = ()
    unsupported_names: tuple[str, ...] = ()

    def __post_init__(self):
        validate_configuration(self)

    @property
    def backlight_levels(self):
        """Effective explicit model table after legacy max/min-only selection."""
        levels = self.model_backlight_levels
        if self.top_left_icon_brightness_func_max_min_only and len(levels) > 1:
            return (levels[0], levels[-1])
        return levels

    @property
    def requested_brightness_index(self):
        """Preferred effective-table index, not acknowledged runtime state."""
        levels = self.backlight_levels
        if not levels:
            return None
        use_saved = int(self.default_backlight_level, 16) == 1
        preferred = self.last_backlight_level if use_saved else self.default_backlight_level
        if preferred is not None:
            for index, level in enumerate(levels):
                if int(level, 16) == int(preferred, 16):
                    return index
        return len(levels) - 1 if use_saved else None

    @property
    def requested_backlight_level(self):
        """Requested byte preference; it does not establish hardware state."""
        index = self.requested_brightness_index
        return self.default_backlight_level if index is None else self.backlight_levels[index]

    def source_namespace(self):
        """Return fresh source-shaped preferences, never modify a live namespace.

        Includes brightness as a requested index (possibly None), the effective
        immutable table and the loader's 1/5 slot policy. Empty tables disable the
        brightness gesture. Icon geometry and runtime state remain owner inputs.
        Does not include enabled/idled/numlock/is_idled or unknown settings.
        """
        validate_configuration(self)
        fields = {name: getattr(self, name) for name in _SOURCE_NAMES}
        fields.update(
            press_key_when_is_done_untouch=int(self.press_key_when_is_done_untouch),
            top_left_icon_slide_func_activates_numpad=float(self.top_left_icon_slide_func_activates_numpad),
            backlight_levels=self.backlight_levels,
            brightness=self.requested_brightness_index,
            support_for_maximum_abs_mt_slots=5 if self.multitouch else 1,
            top_left_icon_brightness_func_disabled=(self.top_left_icon_brightness_func_disabled
                                                   or not self.backlight_levels),
        )
        return fields


def validate_configuration(configuration):
    """Validate an exact snapshot using trusted class rules, not instance hooks.

    Owners should call this function before admitting a supplied snapshot. Exact
    types are checked before conversion, iteration, hashing or comparisons that
    could otherwise invoke a caller's Python methods.
    """
    if type(configuration) is not DriverConfiguration:
        raise ConfigurationError("an exact DriverConfiguration snapshot is required")
    c = configuration
    if type(c.schema_version) is not int or c.schema_version != SCHEMA_VERSION:
        raise ConfigurationError("unsupported configuration schema_version")
    if type(c.enabled_touchpad_pointer) is not int or c.enabled_touchpad_pointer != 3:
        raise ConfigurationError("only enabled_touchpad_pointer=3 is adopted")
    _validate_levels(c.model_backlight_levels)
    for name in _BOOLEAN_NAMES:
        if type(getattr(c, name)) is not bool:
            raise ConfigurationError(f"{name} must be a bool")
    for name, upper in _FLOAT_BOUNDS.items():
        value = getattr(c, name)
        if type(value) not in (int, float) or not 0 <= value <= upper or not math.isfinite(value):
            raise ConfigurationError(f"{name} must be finite and in 0..{upper}")
    for name, upper in _INTEGER_BOUNDS.items():
        value = getattr(c, name)
        if type(value) is not int or not 0 <= value <= upper:
            raise ConfigurationError(f"{name} must be an integer in 0..{upper}")
    _validate_byte(c.default_backlight_level, "default_backlight_level")
    if c.last_backlight_level is not None:
        _validate_byte(c.last_backlight_level, "brightness")
    for names, maximum in ((c.ignored_metadata_names, 2), (c.unsupported_names, MAX_OPTIONS + MAX_SECTIONS)):
        if (type(names) is not tuple or len(names) > maximum
                or any(type(n) is not str or len(n) > 2 * MAX_NAME_LENGTH + 1 for n in names)):
            raise ConfigurationError("reported names must be bounded immutable string tuples")
        if names != tuple(sorted(set(names))):
            raise ConfigurationError("reported names must be sorted and distinct")
    if any(name not in _METADATA_NAMES for name in c.ignored_metadata_names):
        raise ConfigurationError("only enabled/idled are ignored operational metadata")
    empty_sections = set()
    option_sections = {"main"} if c.ignored_metadata_names else set()
    option_count = len(c.ignored_metadata_names)
    for name in c.unsupported_names:
        if name.startswith("[") and name.endswith("]"):
            section = name[1:-1]
            valid = section not in ("main", "DEFAULT") and _NAME.fullmatch(section)
            empty_sections.add(section)
        else:
            section, separator, option = name.partition(".")
            valid = (separator and _NAME.fullmatch(section) and _NAME.fullmatch(option)
                     and section != "DEFAULT" and option == option.lower()
                     and (section != "main" or option not in _KNOWN_OPTIONS))
            option_sections.add(section)
            option_count += 1
        if not valid:
            raise ConfigurationError("invalid unsupported setting name")
    if (option_count > MAX_OPTIONS or len(empty_sections | option_sections) > MAX_SECTIONS
            or empty_sections & option_sections):
        raise ConfigurationError("reported names exceed section/option bounds or contradict empty sections")


def _boolean(value, name):
    if value not in ("0", "1"):
        raise ConfigurationError(f"{name} must be exactly 0 or 1")
    return value == "1"


def _ascii_option_name(optionstr: str) -> str:
    # Unicode lowercasing can turn U+212A into ASCII k; validate the raw name first.
    if type(optionstr) is not str or not _NAME.fullmatch(optionstr):
        raise ConfigurationError("invalid option name")
    return optionstr.lower()


def parse_configuration(data, *, model_backlight_levels=()):
    """Parse bounded UTF-8 legacy INI bytes without I/O, discovery or execution.

    Empty bytes or absent [main] use source defaults. DEFAULT inheritance,
    duplicate sections/options (including case aliases), multiline values,
    interpolation syntax and NULs are rejected. At most eight sections, 128 total
    options, 64-character ASCII names and 256-character values fit in 16 KiB.
    Raw option names are validated before ASCII case normalization.
    Unknown fields remain unsupported even if they look like runtime state.
    """
    if type(data) is not bytes or len(data) > MAX_CONFIGURATION_BYTES:
        raise ConfigurationError("configuration must be bounded bytes")
    _validate_levels(model_backlight_levels)
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise ConfigurationError("configuration must be valid UTF-8") from error
    if "\x00" in text or text.startswith("\ufeff"):
        raise ConfigurationError("configuration must not contain NULs or a byte-order mark")
    # Treat DEFAULT as an ordinary section so even an empty header is observable;
    # reject it below rather than silently inheriting ConfigParser defaults.
    parser = configparser.ConfigParser(interpolation=None, strict=True, delimiters=("=",),
                                       empty_lines_in_values=False, default_section="\x00")
    parser.optionxform = _ascii_option_name
    try:
        parser.read_string(text)
    except configparser.Error as error:
        raise ConfigurationError("invalid or duplicate legacy INI setting") from error
    if len(parser.sections()) > MAX_SECTIONS:
        raise ConfigurationError("too many configuration sections")
    values = {"model_backlight_levels": model_backlight_levels}
    unsupported, ignored = [], []
    count = 0
    for section in parser.sections():
        if not _NAME.fullmatch(section) or section == "DEFAULT":
            raise ConfigurationError("invalid section name or DEFAULT inheritance")
        items = parser.items(section, raw=True)
        count += len(items)
        if count > MAX_OPTIONS:
            raise ConfigurationError("too many configuration options")
        if section != "main" and not items:
            unsupported.append(f"[{section}]")
        for name, value in items:
            if not _NAME.fullmatch(name):
                raise ConfigurationError("invalid option name")
            if len(value) > MAX_VALUE_LENGTH or "\n" in value or "\r" in value or "%" in value or "${" in value:
                raise ConfigurationError("oversized, multiline or interpolated setting")
            if section != "main" or name not in _KNOWN_OPTIONS:
                unsupported.append(f"{section}.{name}")
                continue
            if name in ("enabled", "idled"):
                _boolean(value, name)
                ignored.append(f"main.{name}")
            elif name in _BOOLEAN_NAMES:
                values[name] = _boolean(value, name)
            elif name in _FLOAT_BOUNDS:
                if not _NUMBER.fullmatch(value):
                    raise ConfigurationError(f"{name} must be a decimal number")
                values[name] = float(value)
            elif name in _INTEGER_BOUNDS or name == "enabled_touchpad_pointer":
                if not _INTEGER.fullmatch(value):
                    raise ConfigurationError(f"{name} must be a decimal integer")
                values[name] = int(value)
            else:
                values["last_backlight_level" if name == "brightness" else name] = value
    return DriverConfiguration(**values, unsupported_names=tuple(sorted(unsupported)),
                               ignored_metadata_names=tuple(sorted(ignored)))


def read_configuration(path, *, model_backlight_levels=()):
    """Explicit opt-in bounded read of a regular file; no default host path.

    Opens read-only/nonblocking with O_NOFOLLOW (no final-component symlink).
    Intermediate-directory symlinks are not prohibited. Rejects oversized files,
    short reads, observed size growth or metadata changes during the bounded read.
    This is not a filesystem transaction or a guarantee against hostile concurrent
    same-size writes hidden by filesystem timestamp granularity. No writes,
    directory creation, persistence or live reload/application are performed.
    """
    _validate_levels(model_backlight_levels)
    if type(path) not in (str, Path, PosixPath):
        raise ConfigurationError("an explicit string or pathlib path is required")
    path = str(path)
    if not path or "\x00" in path:
        raise ConfigurationError("an explicit nonempty file path is required")
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= MAX_CONFIGURATION_BYTES:
            raise ConfigurationError("configuration must be a bounded regular file")
        chunks, size = [], 0
        while size <= MAX_CONFIGURATION_BYTES:
            chunk = os.read(fd, min(4096, MAX_CONFIGURATION_BYTES + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > before.st_size:
                raise ConfigurationError("configuration grew during read")
        after = os.fstat(fd)
        if (size != before.st_size or after.st_size != before.st_size
                or after.st_mtime_ns != before.st_mtime_ns or after.st_ctime_ns != before.st_ctime_ns):
            raise ConfigurationError("configuration changed during read")
        data = b"".join(chunks)
    except OSError as error:
        raise ConfigurationError("cannot read an explicit regular configuration file") from error
    finally:
        if fd is not None:
            os.close(fd)
    return parse_configuration(data, model_backlight_levels=model_backlight_levels)
