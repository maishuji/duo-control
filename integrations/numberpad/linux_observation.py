"""Read-only Linux input-device identity discovery; never opens event streams."""

import fcntl
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .linux_lifetime import LinuxInputLifetimeMonitor
from .observation_policy import Reading, _finite_time
from .observation_producer import _wait_time
from .observation_reader import (
    ConflictEvidence,
    IdentityBoundObservationReader,
    IdentityLossError,
    SourceEvidence,
)
from .source_identity import DeviceIdentity
from .x11_tapping import (
    XINPUT_QUERY_TIMEOUT_MAX,
    Runner,
    X11TappingAdapter,
    XInputDeviceSnapshot,
)

_EVENT_PATH = re.compile(r"/dev/input/event(?:0|[1-9][0-9]*)")
# Linux EVIOCGLED(LED_MAX / 8 + 1): _IOC(_IOC_READ, 'E', 0x19, 2).
EVIOCGLED_REQUEST = (2 << 30) | (2 << 16) | (ord("E") << 8) | 0x19
_LED_BUFFER_SIZE = 2
_NUMLOCK_LED_BIT = 1 << 0
_KEY_MAX = 0x2FF
_KEY_BUFFER_SIZE = _KEY_MAX // 8 + 1
# Linux EVIOCGKEY(KEY_MAX / 8 + 1): _IOC(_IOC_READ, 'E', 0x18, 96).
EVIOCGKEY_REQUEST = (2 << 30) | (_KEY_BUFFER_SIZE << 16) | (ord("E") << 8) | 0x18


class InputIdentityResolver(Protocol):
    """Read-only lookup of one current event node's selected identity."""

    def resolve(self, event_path: str) -> DeviceIdentity:
        """Return a coherent live identity or fail closed."""
        ...


class InputIdentityError(IdentityLossError):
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
                 stat_sysfs: Callable = os.stat, read_text: Callable = Path.read_text):
        self._sysfs = Path(sysfs_class_input)
        self._dev = Path(dev_input)
        if not self._sysfs.is_absolute() or not self._dev.is_absolute():
            raise ValueError("absolute sysfs and input-device roots required")
        if (not callable(realpath) or not callable(stat_path) or not callable(stat_sysfs)
                or not callable(read_text)):
            raise TypeError("explicit filesystem inspection callbacks required")
        self._realpath, self._stat, self._stat_sysfs = realpath, stat_path, stat_sysfs
        self._read_text = read_text

    def _snapshot(self, event_number):
        event_dir = self._sysfs / f"event{event_number}"
        device_dir = event_dir / "device"
        sysfs_path = self._realpath(str(device_dir))
        if type(sysfs_path) is not str or not sysfs_path.startswith("/sys/devices/"):
            raise InputIdentityError("event node does not resolve under /sys/devices")
        sysfs_stat = self._stat_sysfs(sysfs_path)
        if not stat.S_ISDIR(sysfs_stat.st_mode) or type(sysfs_stat.st_ino) is not int:
            raise InputIdentityError("sysfs device parent is not a stable directory")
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
        return sysfs_path, sysfs_stat.st_ino, name, *values, major, minor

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
        sysfs_path, sysfs_inode, name, bustype, vendor, product, major, minor = after
        try:
            return DeviceIdentity(event_path, sysfs_path, name, bustype, vendor, product,
                                  sysfs_inode, major, minor)
        except (TypeError, ValueError) as error:
            raise InputIdentityError("resolved input identity is invalid") from error


class LinuxPhysicalKeyboardInventory:
    """Discover a stable set of physical EV_KEY devices; virtual nodes fail closed from selection.

    The caller supplies the selected keyboard, which must be present. Discovery
    is read-only and bounded to 128 event nodes. Any disappearing/malformed node
    aborts the whole inventory rather than silently dropping a possible conflict.
    """

    def __init__(self, *, resolver: InputIdentityResolver,
                 sysfs_class_input: str | os.PathLike[str] = "/sys/class/input",
                 list_events: Callable | None = None, read_text: Callable = Path.read_text,
                 realpath: Callable = os.path.realpath):
        if not callable(getattr(resolver, "resolve", None)) or not callable(read_text) or not callable(realpath):
            raise TypeError("resolver and filesystem readers required")
        self._resolver = resolver
        self._sysfs = Path(sysfs_class_input)
        self._list = list_events or (lambda: tuple(self._sysfs.glob("event[0-9]*")))
        self._read_text, self._realpath = read_text, realpath

    @staticmethod
    def _has_keys(bitmap):
        words = bitmap.split()
        if not words or len(words) > 24 or any(re.fullmatch(r"[0-9a-fA-F]{1,8}", w) is None for w in words):
            raise InputIdentityError("malformed EV_KEY capability bitmap")
        return any(int(word, 16) for word in words)

    def discover(self, selected_keyboard: DeviceIdentity) -> tuple[DeviceIdentity, ...]:
        if type(selected_keyboard) is not DeviceIdentity:
            raise TypeError("selected keyboard identity required")
        try:
            entries = tuple(self._list())
        except (OSError, TypeError) as error:
            raise InputIdentityError("could not enumerate input devices") from error
        if not entries or len(entries) > 128:
            raise InputIdentityError("input inventory is empty or exceeds its bound")
        identities = []
        seen = set()
        for entry in entries:
            path = Path(entry)
            name = path.name
            if re.fullmatch(r"event(?:0|[1-9][0-9]*)", name) is None or name in seen:
                raise InputIdentityError("malformed or duplicate event inventory entry")
            seen.add(name)
            try:
                device_dir = path / "device"
                sysfs_device = self._realpath(str(device_dir))
                if type(sysfs_device) is not str or not sysfs_device.startswith("/sys/devices/"):
                    raise InputIdentityError("input entry is outside /sys/devices")
                capabilities = self._read_text(device_dir / "capabilities" / "key").strip()
                has_keys = self._has_keys(capabilities)
                if not has_keys:
                    continue
                # uinput/virtual and NumberPad nodes are output devices, not physical
                # keyboards. The selected keyboard is never permitted to be filtered.
                virtual = "/virtual/" in sysfs_device or "numberpad" in sysfs_device.lower()
                if virtual:
                    continue
                identity = self._resolver.resolve(f"/dev/input/{name}")
                identities.append(identity)
            except InputIdentityError:
                raise
            except (OSError, TypeError, ValueError) as error:
                raise InputIdentityError("incomplete or disappearing keyboard inventory") from error
        result = tuple(sorted(
                    identities,
                    key=lambda item: int(item.event_path.removeprefix("/dev/input/event")),
                ))
        if selected_keyboard not in result:
            raise InputIdentityError("selected keyboard missing from physical EV_KEY inventory")
        if len(set(result)) != len(result):
            raise InputIdentityError("duplicate physical keyboard identity")
        return result


class LinuxKeyConflictReader:
    """Read and aggregate held keys across the exact physical keyboard inventory.

    Uses one O_RDONLY|O_NONBLOCK EVIOCGKEY ioctl per device; no event stream is
    consumed. Synchronous kernel ioctls cannot be forcibly cancelled; every fd is
    closed in a finally block, while a blocked read remains pending on stop.
    """

    def __init__(self, identity, devices: tuple[DeviceIdentity, ...], *,
                 resolver: InputIdentityResolver, clock: Callable[[], float],
                 open_device: Callable = os.open, stat_fd: Callable = os.fstat,
                 ioctl: Callable = fcntl.ioctl, close_fd: Callable = os.close):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(v) is not str or not v for v in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if (type(devices) is not tuple or not devices
                or any(type(d) is not DeviceIdentity for d in devices)
                or len(set(devices)) != len(devices)):
            raise ValueError("nonempty exact unique keyboard inventory required")
        if not all(callable(fn) for fn in (
                getattr(resolver, "resolve", None), clock, open_device, stat_fd, ioctl, close_fd)):
            raise TypeError("resolver, clock and input operations required")
        self._identity, self._devices, self._resolver, self._clock = identity, devices, resolver, clock
        self._open, self._stat_fd, self._ioctl, self._close = open_device, stat_fd, ioctl, close_fd

    def __call__(self, *, timeout):
        timeout = _wait_time(timeout, positive=True)
        if timeout > XINPUT_QUERY_TIMEOUT_MAX:
            raise ValueError("timeout exceeds the bounded input-query limit")
        total = 0
        for device in self._devices:
            if self._resolver.resolve(device.event_path) != device:
                raise InputIdentityError("keyboard changed before key-state query")
            fd = self._open(device.event_path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
            try:
                opened = self._stat_fd(fd)
                actual_dev = (os.major(opened.st_rdev), os.minor(opened.st_rdev))
                expected_dev = (device.device_major, device.device_minor)
                if not stat.S_ISCHR(opened.st_mode) or actual_dev != expected_dev:
                    raise InputIdentityError("opened keyboard differs from inventory dev_t")
                state = bytearray(_KEY_BUFFER_SIZE)
                result = self._ioctl(fd, EVIOCGKEY_REQUEST, state, True)
                if type(result) is not int or result != _KEY_BUFFER_SIZE:
                    raise OSError("EVIOCGKEY returned an unexpected byte count")
                if self._resolver.resolve(device.event_path) != device:
                    raise InputIdentityError("keyboard changed during key-state query")
                total += sum(byte.bit_count() for byte in state)
            finally:
                self._close(fd)
        captured_at = self._clock()
        if not _finite_time(captured_at):
            raise ValueError("invalid trusted monotonic clock")
        return ConflictEvidence(*self._identity, self._devices, total, captured_at)


class LinuxNumLockStatusProvider:
    """Read only EV_LED.LED_NUML from one verified keyboard event node.

    The provider opens with O_RDONLY|O_NONBLOCK, validates the opened character
    device's dev_t, performs exactly one EVIOCGLED query, and rechecks sysfs.
    It never reads or consumes the evdev event stream, emits input, or changes an
    LED. The kernel ioctl is synchronous and cannot be forcibly cancelled; a
    stalled call remains pending under the producer's existing stop contract.
    """

    def __init__(self, identity, keyboard_device: DeviceIdentity, *,
                 resolver: InputIdentityResolver, clock: Callable[[], float],
                 open_device: Callable = os.open, stat_fd: Callable = os.fstat,
                 ioctl: Callable = fcntl.ioctl, close_fd: Callable = os.close):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if type(keyboard_device) is not DeviceIdentity:
            raise TypeError("selected keyboard DeviceIdentity required")
        if (not callable(getattr(resolver, "resolve", None)) or not callable(clock)
                or not all(callable(fn) for fn in (open_device, stat_fd, ioctl, close_fd))):
            raise TypeError("identity resolver, trusted clock and ioctl operations required")
        self._identity, self._device = identity, keyboard_device
        self._resolver, self._clock = resolver, clock
        self._open, self._stat_fd, self._ioctl, self._close = (
            open_device, stat_fd, ioctl, close_fd)

    def __call__(self, *, timeout):
        timeout = _wait_time(timeout, positive=True)
        if timeout > XINPUT_QUERY_TIMEOUT_MAX:
            raise ValueError("timeout exceeds the bounded input-query limit")
        before = self._resolver.resolve(self._device.event_path)
        if before != self._device:
            raise InputIdentityError("selected keyboard identity changed before NumLock query")
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
        fd = self._open(self._device.event_path, flags)
        try:
            opened = self._stat_fd(fd)
            if not stat.S_ISCHR(opened.st_mode):
                raise InputIdentityError("selected keyboard fd is not a character device")
            actual_dev = (os.major(opened.st_rdev), os.minor(opened.st_rdev))
            expected_dev = (self._device.device_major, self._device.device_minor)
            if actual_dev != expected_dev:
                raise InputIdentityError("opened keyboard dev_t differs from selected identity")
            led_state = bytearray(_LED_BUFFER_SIZE)
            result = self._ioctl(fd, EVIOCGLED_REQUEST, led_state, True)
            if type(result) is not int or result != _LED_BUFFER_SIZE:
                raise OSError("EVIOCGLED returned an unexpected byte count")
            after = self._resolver.resolve(self._device.event_path)
            if after != before:
                raise InputIdentityError("selected keyboard identity changed during NumLock query")
            captured_at = self._clock()
            if not _finite_time(captured_at):
                raise ValueError("invalid trusted monotonic clock")
            reading = Reading.ON if led_state[0] & _NUMLOCK_LED_BIT else Reading.OFF
            return SourceEvidence(self._identity[0], self._identity[1], self._device,
                                  reading, captured_at)
        finally:
            self._close(fd)


def make_linux_observation_reader(identity, keyboard_device: DeviceIdentity,
                                  touchpad_device: DeviceIdentity, *, xinput_id: int,
                                  xinput_name: str, clock: Callable[[], float],
                                  on_identity_lost: Callable[[], None],
                                  resolver: InputIdentityResolver | None = None,
                                  runner: Runner | None = None,
                                  keyboard_inventory: LinuxPhysicalKeyboardInventory | None = None,
                                  lifetime_monitor: LinuxInputLifetimeMonitor | None = None):
    """Compose selected Linux status providers and a complete physical-key inventory.

    Discovery is read-only and happens at this explicit factory call, never at
    module import or driver construction. A caller must still own and retire the
    returned reader with the selected lifetime and must exclude legacy pollers.
    """
    if (type(identity) is not tuple or len(identity) != 2
            or any(type(value) is not str or not value for value in identity)):
        raise ValueError("explicit selected runtime identity required")
    if type(keyboard_device) is not DeviceIdentity or type(touchpad_device) is not DeviceIdentity:
        raise TypeError("selected keyboard and touchpad identities required")
    if type(xinput_id) is not int or xinput_id < 0 or type(xinput_name) is not str or not xinput_name:
        raise ValueError("selected XInput identity required")
    if not callable(clock) or not callable(on_identity_lost):
        raise TypeError("trusted monotonic clock and identity-loss callback required")
    resolver = LinuxInputIdentityResolver() if resolver is None else resolver
    if not callable(getattr(resolver, "resolve", None)):
        raise TypeError("input identity resolver required")
    inventory = keyboard_inventory or LinuxPhysicalKeyboardInventory(resolver=resolver)
    devices = inventory.discover(keyboard_device)
    numlock = LinuxNumLockStatusProvider(identity, keyboard_device, resolver=resolver, clock=clock)
    touchpad = XInputTouchpadStatusProvider(identity, touchpad_device,
        xinput_id=xinput_id, xinput_name=xinput_name, resolver=resolver,
        clock=clock, runner=runner)
    conflicts = LinuxKeyConflictReader(identity, devices, resolver=resolver, clock=clock)
    if lifetime_monitor is None:
        monitor_devices = tuple(sorted(
            (*devices, touchpad_device),
            key=lambda item: int(item.event_path.removeprefix("/dev/input/event")),
        ))
        lifetime_monitor = LinuxInputLifetimeMonitor(monitor_devices, on_identity_lost)
    elif (type(lifetime_monitor) is not LinuxInputLifetimeMonitor
          or keyboard_device not in lifetime_monitor.devices
          or touchpad_device not in lifetime_monitor.devices
          or (not lifetime_monitor.watch_all_input
              and any(device not in lifetime_monitor.devices for device in devices))):
        raise ValueError("provided lifetime monitor must cover selected devices")
    return IdentityBoundObservationReader(identity, keyboard_device, touchpad_device,
        numlock, touchpad, clock=clock, conflict_devices=devices, read_conflicts=conflicts,
        on_identity_lost=on_identity_lost, lifetime_monitor=lifetime_monitor)


class XInputTouchpadStatusProvider:
    """Read the selected touchpad's Device Enabled property, failing closed.

    The XInput adapter uses a pinned, bounded, argument-vector-only query. The
    sysfs resolver is checked before and after it to detect event-node replacement
    during the query. No fallback to QDBus/GSettings or to an arbitrary XInput name
    is attempted.
    """

    def __init__(self, identity, device: DeviceIdentity, *, xinput_id: int,
                 xinput_name: str, resolver: InputIdentityResolver,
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
