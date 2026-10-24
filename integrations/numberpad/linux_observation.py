"""Read-only Linux input-device identity discovery; never opens event streams."""

import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from .observation_policy import Reading, _finite_time
from .observation_producer import _wait_time
from .observation_reader import SourceEvidence
from .source_identity import DeviceIdentity
from .x11_tapping import (
    XINPUT_QUERY_TIMEOUT_MAX,
    Runner,
    X11TappingAdapter,
    XInputDeviceSnapshot,
)

_EVENT_PATH = re.compile(r"/dev/input/event(?:0|[1-9][0-9]*)")


class InputIdentityError(RuntimeError):
    """An event node cannot be tied to a stable, coherent sysfs identity."""


class LinuxInputIdentityResolver:
    """Resolve an evdev node to kernel/sysfs identity without reading events.

    The resolver stats the character node and reads its sysfs metadata twice to
    detect event-number replacement during discovery. Callers must still retire
    the owner lifetime on udev removal/addition; identical hardware may reappear
    with identical metadata after a hotplug cycle.
    """

    def __init__(self, *, sysfs_class_input: str | os.PathLike[str] = "/sys/class/input",
                 dev_input: str | os.PathLike[str] = "/dev/input",
                 realpath: Callable = os.path.realpath, stat_path: Callable = os.stat,
                 read_text: Callable = Path.read_text):
        self._sysfs = Path(sysfs_class_input)
        self._dev = Path(dev_input)
        if not self._sysfs.is_absolute() or not self._dev.is_absolute():
            raise ValueError("absolute sysfs and input-device roots required")
        if not callable(realpath) or not callable(stat_path) or not callable(read_text):
            raise TypeError("explicit filesystem inspection callbacks required")
        self._realpath, self._stat, self._read_text = realpath, stat_path, read_text

    def _snapshot(self, event_number):
        event_dir = self._sysfs / f"event{event_number}"
        device_dir = event_dir / "device"
        sysfs_path = self._realpath(str(device_dir))
        if type(sysfs_path) is not str or not sysfs_path.startswith("/sys/devices/"):
            raise InputIdentityError("event node does not resolve under /sys/devices")
        name = self._read_text(device_dir / "name").strip()
        ids = device_dir / "id"
        try:
            values = tuple(int(self._read_text(ids / field).strip(), 16)
                           for field in ("bustype", "vendor", "product"))
            device_number = self._read_text(event_dir / "dev").strip()
            major, minor = (int(part, 10) for part in device_number.split(":"))
        except (TypeError, ValueError) as error:
            raise InputIdentityError("malformed sysfs identity metadata") from error
        if (not name or any(ord(char) < 32 for char in name)
                or not 0 <= major <= 0xFFFFFFFF or not 0 <= minor <= 0xFFFFFFFF):
            raise InputIdentityError("invalid sysfs name or device number")
        return sysfs_path, name, *values, major, minor

    def resolve(self, event_path: str) -> DeviceIdentity:
        """Return a coherent identity or raise without opening the event node."""
        if type(event_path) is not str or _EVENT_PATH.fullmatch(event_path) is None:
            raise InputIdentityError("canonical /dev/input/eventN path required")
        event_number = event_path.removeprefix("/dev/input/event")
        node = self._dev / f"event{event_number}"
        try:
            before = self._snapshot(event_number)
            node_stat = self._stat(str(node))
            if not stat.S_ISCHR(node_stat.st_mode):
                raise InputIdentityError("event path is not a character device")
            actual_dev = (os.major(node_stat.st_rdev), os.minor(node_stat.st_rdev))
            if actual_dev != before[-2:]:
                raise InputIdentityError("event node and sysfs dev_t do not match")
            after = self._snapshot(event_number)
        except InputIdentityError:
            raise
        except (OSError, AttributeError, TypeError, ValueError) as error:
            raise InputIdentityError("could not resolve live input-device identity") from error
        if before != after:
            raise InputIdentityError("input identity changed during discovery")
        sysfs_path, name, bustype, vendor, product, major, minor = after
        try:
            return DeviceIdentity(event_path, sysfs_path, name, bustype, vendor, product,
                                  major, minor)
        except (TypeError, ValueError) as error:
            raise InputIdentityError("resolved input identity is invalid") from error


class XInputTouchpadStatusProvider:
    """Read the selected touchpad's Device Enabled property, failing closed.

    The XInput adapter uses a pinned, bounded, argument-vector-only query. The
    sysfs resolver is checked before and after it to detect event-node replacement
    during the query. No fallback to QDBus/GSettings or to an arbitrary XInput name
    is attempted.
    """

    def __init__(self, identity, device: DeviceIdentity, *, xinput_id: int,
                 xinput_name: str, resolver: LinuxInputIdentityResolver,
                 clock: Callable[[], float], runner: Runner | None = None):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if type(device) is not DeviceIdentity:
            raise TypeError("selected touchpad DeviceIdentity required")
        if not callable(getattr(resolver, "resolve", None)) or not callable(clock):
            raise TypeError("identity resolver and trusted clock required")
        self._identity, self._device, self._resolver, self._clock = identity, device, resolver, clock
        runner_option = {} if runner is None else {"runner": runner}
        self._adapter = X11TappingAdapter(xinput_id, device_name=xinput_name,
            lifetime_id=identity[1], **runner_option)

    def __call__(self, *, timeout):
        timeout = _wait_time(timeout, positive=True)
        if timeout > XINPUT_QUERY_TIMEOUT_MAX:
            raise ValueError("timeout exceeds the bounded XInput query limit")
        before = self._resolver.resolve(self._device.event_path)
        if before != self._device:
            raise InputIdentityError("selected touchpad identity changed before XInput query")
        snapshot = self._adapter.read_device_snapshot(timeout=timeout)
        if (type(snapshot) is not XInputDeviceSnapshot
                or snapshot.event_path != self._device.event_path
                or snapshot.vendor != self._device.vendor
                or snapshot.product != self._device.product):
            raise InputIdentityError("XInput node/product does not match selected touchpad")
        after = self._resolver.resolve(self._device.event_path)
        if after != before:
            raise InputIdentityError("selected touchpad identity changed during XInput query")
        captured_at = self._clock()
        if not _finite_time(captured_at):
            raise ValueError("invalid trusted monotonic clock")
        return SourceEvidence(self._identity[0], self._identity[1], self._device,
                              Reading.ON if snapshot.enabled else Reading.OFF, captured_at)
