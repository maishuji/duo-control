"""Identity-bound KWin tap-to-click access for an owning driver.

The adapter does not discover input devices, own a worker, or change settings at
construction/import time. The selected owner must bind one ``DeviceIdentity``
and serialize calls with the same lock used by its Mode3DriverAdapter hooks.
Every operation checks the live Linux identity and KWin's event name/vendor/
product/touchpad/enabled properties. Setter success is only D-Bus acknowledgment;
the driver must call ``read_tapping_enabled`` separately before transport.
"""

from __future__ import annotations

import ast
import math
import re
import subprocess
from dataclasses import dataclass, field
from typing import Protocol

from .source_identity import DeviceIdentity
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX

_GDBUS = "/usr/bin/gdbus"
_KWIN = "org.kde.KWin"
_INTERFACE = "org.kde.KWin.InputDevice"
_PROPERTIES = "org.freedesktop.DBus.Properties"
_MAX_OUTPUT_BYTES = 65536
_GVARIANT_BOOL = re.compile(rb"^\(<(true|false)>,\)\n?$")
_GVARIANT_UINT = re.compile(rb"^\(<uint32 ([0-9]+)>,\)\n?$")


class KWinTappingError(RuntimeError):
    """KWin returned malformed, failed, or mismatched device evidence."""


class IdentityResolver(Protocol):
    def resolve(self, event_path: str) -> DeviceIdentity:
        """Resolve a current input event node without consuming its event stream."""
        ...


class Runner(Protocol):
    def __call__(self, argv: tuple[str, ...], *, timeout: float,
                 max_output_bytes: int) -> subprocess.CompletedProcess[bytes]:
        """Run exactly one bounded gdbus call without a shell."""
        ...


def _run_gdbus(argv: tuple[str, ...], *, timeout: float,
               max_output_bytes: int) -> subprocess.CompletedProcess[bytes]:
    """Invoke the fixed local gdbus binary once with a timeout and output cap."""
    if not argv or argv[0] != _GDBUS:
        raise KWinTappingError("Only /usr/bin/gdbus may be invoked")
    result = subprocess.run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, shell=False,
        timeout=timeout, check=False,
    )
    if len(result.stdout) + len(result.stderr) > max_output_bytes:
        raise KWinTappingError("KWin D-Bus reply exceeds the output limit")
    return result


@dataclass(frozen=True, slots=True)
class KWinTappingAdapter:
    """Immutable binding to one selected touchpad and runtime identity."""

    device: DeviceIdentity
    resolver: IdentityResolver = field(repr=False, compare=False)
    runner: Runner = field(default=_run_gdbus, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.device) is not DeviceIdentity:
            raise TypeError("selected DeviceIdentity required")
        if not callable(getattr(self.resolver, "resolve", None)):
            raise TypeError("read-only input identity resolver required")
        if not callable(self.runner):
            raise TypeError("bounded gdbus runner required")
        if self.device.vendor <= 0 or self.device.product <= 0:
            raise ValueError("nonzero selected input vendor/product required")

    def set_tapping_enabled(self, enabled: bool, *, timeout: float = 1.0) -> None:
        """Set the property once; caller must separately read back the result."""
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        self._validate_timeout(timeout)
        self._verify_device(timeout)
        acknowledgement = self._invoke(self._set_argv(enabled), timeout)
        if acknowledgement not in (b"()", b"()\n"):
            raise KWinTappingError("KWin setter did not return an acknowledged empty result")
        self._verify_device(timeout)

    def read_tapping_enabled(self, *, timeout: float = 1.0) -> bool:
        """Read KWin's current tap-to-click property, never a cached request."""
        self._validate_timeout(timeout)
        self._verify_device(timeout)
        value = self._property("tapToClick", timeout)
        match = _GVARIANT_BOOL.fullmatch(value)
        if match is None:
            raise KWinTappingError("KWin tapToClick must be a strict GVariant boolean")
        self._verify_device(timeout)
        return match.group(1) == b"true"

    def _verify_device(self, timeout: float) -> None:
        if self.resolver.resolve(self.device.event_path) != self.device:
            raise KWinTappingError("selected Linux input identity changed")
        event_name = self.device.event_path.removeprefix("/dev/input/")
        if self._string(self._property("sysName", timeout)) != event_name:
            raise KWinTappingError("KWin event node does not match selected Linux input identity")
        if self._string(self._property("name", timeout)) != self.device.name:
            raise KWinTappingError("KWin device name does not match selected Linux input identity")
        vendor = self._uint(self._property("vendor", timeout))
        product = self._uint(self._property("product", timeout))
        if (vendor, product) != (self.device.vendor, self.device.product):
            raise KWinTappingError("KWin vendor/product do not match selected Linux input identity")
        touchpad = self._bool(self._property("touchpad", timeout), "touchpad")
        active = self._bool(self._property("enabled", timeout), "enabled")
        if not touchpad or not active:
            raise KWinTappingError("selected KWin touchpad is not enabled")
        if self.resolver.resolve(self.device.event_path) != self.device:
            raise KWinTappingError("selected Linux input identity changed during KWin query")

    def _property(self, name: str, timeout: float) -> bytes:
        return self._invoke((
            _GDBUS, "call", "--session", "--dest", _KWIN,
            "--object-path", self._object_path(), "--method",
            f"{_PROPERTIES}.Get", _INTERFACE, name,
        ), timeout)

    def _set_argv(self, enabled: bool) -> tuple[str, ...]:
        value = "<true>" if enabled else "<false>"
        return (
            _GDBUS, "call", "--session", "--dest", _KWIN,
            "--object-path", self._object_path(), "--method",
            f"{_PROPERTIES}.Set", _INTERFACE, "tapToClick", value,
        )

    def _object_path(self) -> str:
        event_name = self.device.event_path.removeprefix("/dev/input/")
        if re.fullmatch(r"event(?:0|[1-9][0-9]*)", event_name) is None:
            raise KWinTappingError("selected event node is not canonical")
        return f"/org/kde/KWin/InputDevice/{event_name}"

    def _invoke(self, argv: tuple[str, ...], timeout: float) -> bytes:
        result = self.runner(argv, timeout=timeout, max_output_bytes=_MAX_OUTPUT_BYTES)
        if (not isinstance(result, subprocess.CompletedProcess) or result.args != argv
                or type(result.returncode) is not int or type(result.stdout) is not bytes
                or type(result.stderr) is not bytes):
            raise KWinTappingError("gdbus runner returned malformed completion evidence")
        if len(result.stdout) + len(result.stderr) > _MAX_OUTPUT_BYTES:
            raise KWinTappingError("KWin D-Bus reply exceeds the output limit")
        if result.returncode != 0:
            raise KWinTappingError("KWin D-Bus call failed")
        return result.stdout

    @staticmethod
    def _bool(value: bytes, description: str) -> bool:
        match = _GVARIANT_BOOL.fullmatch(value)
        if match is None:
            raise KWinTappingError(f"KWin {description} must be a strict GVariant boolean")
        return match.group(1) == b"true"

    @staticmethod
    def _uint(value: bytes) -> int:
        match = _GVARIANT_UINT.fullmatch(value)
        if match is None:
            raise KWinTappingError("KWin vendor/product must be uint32 values")
        return int(match.group(1))

    @staticmethod
    def _string(value: bytes) -> str:
        try:
            text = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError as error:
            raise KWinTappingError("KWin string property is not valid UTF-8 text") from error
        text = text.removesuffix("\n")
        if not text.startswith("(<") or not text.endswith(">,)") or "\n" in text:
            raise KWinTappingError("KWin string property has malformed GVariant output")
        try:
            parsed = ast.literal_eval(text[2:-3])
        except (SyntaxError, ValueError) as error:
            raise KWinTappingError("KWin string property has malformed GVariant text") from error
        if type(parsed) is not str or not parsed or not parsed.isprintable():
            raise KWinTappingError("KWin string property is invalid")
        return parsed

    @staticmethod
    def _validate_timeout(timeout: float) -> None:
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 < timeout <= XINPUT_QUERY_TIMEOUT_MAX):
            raise ValueError("bounded positive KWin D-Bus timeout required")
