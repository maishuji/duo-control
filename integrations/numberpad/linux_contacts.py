# SPDX-License-Identifier: GPL-2.0-only
"""Read-only, identity-bound Linux type-B contact snapshots."""

import fcntl
import math
import os
import stat
import struct
from collections.abc import Callable
from dataclasses import dataclass

from .gesture_gate import ABS_MT_SLOT, ABS_MT_TRACKING_ID, BTN_TOUCH, MAX_SLOTS
from .linux_observation import InputIdentityError, InputIdentityResolver
from .observation_producer import _wait_time
from .source_identity import DeviceIdentity
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX

_ABSINFO = struct.Struct("@6i")
_KEY_MAX = 0x2FF
_KEY_BUFFER_SIZE = _KEY_MAX // 8 + 1
EVIOCGABS_SLOT_REQUEST = (
    (2 << 30) | (_ABSINFO.size << 16) | (ord("E") << 8) | (0x40 + ABS_MT_SLOT)
)
EVIOCGKEY_REQUEST = (
    (2 << 30) | (_KEY_BUFFER_SIZE << 16) | (ord("E") << 8) | 0x18
)


def eviocgmtslots_request(slot_count: int) -> int:
    """Return Linux ``EVIOCGMTSLOTS`` for one code plus all selected slots."""
    if type(slot_count) is not int or not 1 <= slot_count <= MAX_SLOTS:
        raise ValueError("slot_count must be real metadata in 1..256")
    size = 4 * (slot_count + 1)
    return (2 << 30) | (size << 16) | (ord("E") << 8) | 0x0A


@dataclass(frozen=True, slots=True)
class TypeBContactSnapshot:
    """One repeated-read contact snapshot tied to a selected device lifetime."""

    instance: str
    lifetime: str
    device: DeviceIdentity
    tracking_ids: tuple[int, ...]
    current_slot: int
    touch: int | None
    captured_at: float

    def __post_init__(self):
        if type(self.instance) is not str or not self.instance:
            raise ValueError("nonempty runtime instance required")
        if type(self.lifetime) is not str or not self.lifetime:
            raise ValueError("nonempty selected lifetime required")
        if type(self.device) is not DeviceIdentity:
            raise TypeError("selected touchpad identity required")
        if (type(self.tracking_ids) is not tuple or not self.tracking_ids
                or len(self.tracking_ids) > MAX_SLOTS
                or any(type(value) is not int or not -1 <= value < (1 << 31)
                       for value in self.tracking_ids)):
            raise ValueError("complete bounded tracking-ID tuple required")
        active = [value for value in self.tracking_ids if value >= 0]
        if len(set(active)) != len(active):
            raise ValueError("active tracking IDs must be unique")
        if type(self.current_slot) is not int or not 0 <= self.current_slot < len(self.tracking_ids):
            raise ValueError("current slot must belong to the captured slot range")
        if self.touch is not None and (type(self.touch) is not int or self.touch not in (0, 1)
                                       or self.touch != int(bool(active))):
            raise ValueError("BTN_TOUCH must match the captured active contacts")
        if type(self.captured_at) not in (int, float):
            raise ValueError("finite trusted capture time required")
        try:
            finite = math.isfinite(self.captured_at)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError("finite trusted capture time required")


class BorrowedContactReader:
    """Decode kernel buffers on a borrowed handle; never open or close it."""

    def __init__(self, slot_count, ioctl):
        eviocgmtslots_request(slot_count)
        self._slot_count = slot_count
        self._ioctl = ioctl

    def read_slots(self, fd: int) -> tuple[int, ...]:
        layout = struct.Struct(f"@{self._slot_count + 1}i")
        buffer = bytearray(layout.size)
        struct.pack_into("@i", buffer, 0, ABS_MT_TRACKING_ID)
        result = self._ioctl(fd, eviocgmtslots_request(self._slot_count), buffer, True)
        if type(result) is not int or result != 0:
            raise OSError("EVIOCGMTSLOTS returned an unexpected ioctl result")
        code, *values = layout.unpack(buffer)
        if code != ABS_MT_TRACKING_ID:
            raise OSError("EVIOCGMTSLOTS returned the wrong multitouch code")
        return tuple(values)

    def read_current_slot(self, fd: int) -> int:
        buffer = bytearray(_ABSINFO.size)
        result = self._ioctl(fd, EVIOCGABS_SLOT_REQUEST, buffer, True)
        if type(result) is not int or result != 0:
            raise OSError("EVIOCGABS(ABS_MT_SLOT) returned an unexpected ioctl result")
        value, minimum, maximum, _, _, _ = _ABSINFO.unpack(buffer)
        if (minimum, maximum) != (0, self._slot_count - 1):
            raise ValueError("ABS_MT_SLOT range differs from selected slot metadata")
        return value

    def read_keys(self, fd) -> bytes:
        buffer = bytearray(_KEY_BUFFER_SIZE)
        result = self._ioctl(fd, EVIOCGKEY_REQUEST, buffer, True)
        # Unlike the two axis queries, success is the number of bytes copied.
        if type(result) is not int or result != _KEY_BUFFER_SIZE:
            raise OSError("EVIOCGKEY returned an unexpected byte count")
        return bytes(buffer)

    def read_touch(self, fd: int) -> int:
        buffer = self.read_keys(fd)
        return int(bool(buffer[BTN_TOUCH // 8] & (1 << (BTN_TOUCH % 8))))


class LinuxTypeBContactProvider:
    """Capture repeated slot state plus current slot and optional BTN_TOUCH.

    Linux input ioctls are synchronous, so timeout bounds admission rather than
    cancellation. Repeating ``EVIOCGMTSLOTS`` rejects observed concurrent contact
    changes but cannot make the separate kernel requests atomic.
    """

    def __init__(self, identity, device: DeviceIdentity, *, slot_count: int,
                 reports_touch: bool, resolver: InputIdentityResolver,
                 clock: Callable[[], float], open_device: Callable = os.open,
                 stat_fd: Callable = os.fstat, ioctl: Callable = fcntl.ioctl,
                 close_fd: Callable = os.close):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if type(device) is not DeviceIdentity:
            raise TypeError("selected touchpad DeviceIdentity required")
        eviocgmtslots_request(slot_count)
        if type(reports_touch) is not bool:
            raise TypeError("actual BTN_TOUCH capability required")
        if (not callable(getattr(resolver, "resolve", None)) or not callable(clock)
                or not all(callable(fn) for fn in (open_device, stat_fd, ioctl, close_fd))):
            raise TypeError("identity resolver, trusted clock and ioctl operations required")
        self._identity, self._device = identity, device
        self._slot_count, self._reports_touch = slot_count, reports_touch
        self._resolver, self._clock = resolver, clock
        self._open, self._stat_fd, self._ioctl, self._close = (
            open_device, stat_fd, ioctl, close_fd)

    def __call__(self, *, timeout: float) -> TypeBContactSnapshot:
        timeout = _wait_time(timeout, positive=True)
        if timeout > XINPUT_QUERY_TIMEOUT_MAX:
            raise ValueError("timeout exceeds the bounded input-query limit")
        before = self._resolver.resolve(self._device.event_path)
        if before != self._device:
            raise InputIdentityError("selected touchpad identity changed before contact snapshot")
        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
        fd = self._open(self._device.event_path, flags)
        try:
            opened = self._stat_fd(fd)
            if not stat.S_ISCHR(opened.st_mode):
                raise InputIdentityError("selected touchpad fd is not a character device")
            actual_dev = (os.major(opened.st_rdev), os.minor(opened.st_rdev))
            expected_dev = (self._device.device_major, self._device.device_minor)
            if actual_dev != expected_dev:
                raise InputIdentityError("opened touchpad dev_t differs from selected identity")
            reader = BorrowedContactReader(self._slot_count, self._ioctl)
            first = reader.read_slots(fd)
            current_slot = reader.read_current_slot(fd)
            touch = reader.read_touch(fd) if self._reports_touch else None
            second = reader.read_slots(fd)
            if first != second:
                raise InputIdentityError("tracking IDs changed during contact snapshot")
            after = self._resolver.resolve(self._device.event_path)
            if after != before:
                raise InputIdentityError("selected touchpad identity changed during contact snapshot")
            captured_at = self._clock()
            return TypeBContactSnapshot(
                self._identity[0], self._identity[1], self._device,
                first, current_slot, touch, captured_at,
            )
        finally:
            self._close(fd)
