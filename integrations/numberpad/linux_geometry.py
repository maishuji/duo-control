# SPDX-License-Identifier: GPL-2.0-only
"""Read-only, identity-bound touchpad axis geometry for one pinned layout."""

import fcntl
import math
import os
import stat
import struct
from collections.abc import Callable
from dataclasses import dataclass

from .layout_profile import LayoutProfile, validate_layout_profile
from .linux_observation import InputIdentityError, InputIdentityResolver
from .observation_policy import _finite_time
from .observation_producer import _wait_time
from .source_identity import DeviceIdentity
from .x11_tapping import XINPUT_QUERY_TIMEOUT_MAX

_ABSINFO = struct.Struct("@6i")
_ABSINFO_SIZE = _ABSINFO.size
# Linux EVIOCGABS(code): _IOC(_IOC_READ, 'E', 0x40 + code, sizeof(input_absinfo)).
EVIOCGABS_X_REQUEST = (2 << 30) | (_ABSINFO_SIZE << 16) | (ord("E") << 8) | 0x40
EVIOCGABS_Y_REQUEST = (2 << 30) | (_ABSINFO_SIZE << 16) | (ord("E") << 8) | 0x41


@dataclass(frozen=True, slots=True)
class AxisRange:
    """Validated signed Linux input-axis minimum and maximum."""

    minimum: int
    maximum: int

    def __post_init__(self):
        for name in ("minimum", "maximum"):
            value = getattr(self, name)
            if type(value) is not int or not -(1 << 31) <= value < (1 << 31):
                raise ValueError(f"axis {name} must be a signed 32-bit integer")
        if self.maximum <= self.minimum:
            raise ValueError("axis maximum must be greater than its minimum")


@dataclass(frozen=True, slots=True)
class TouchpadGeometrySnapshot:
    """One selected-device geometry snapshot; no keymap or input events included."""

    instance: str
    lifetime: str
    device: DeviceIdentity
    profile: LayoutProfile
    x: AxisRange
    y: AxisRange
    min_x: int
    max_x: int
    min_y: int
    max_y: int
    rows: int
    columns: int
    cell_width: float
    cell_height: float
    captured_at: float


class LinuxTouchpadGeometryProvider:
    """Read EVIOCGABS_X/Y through one read-only fd and revalidate device identity.

    A timeout bounds admission only: Linux input ioctls are synchronous and cannot
    be forcibly cancelled. The fd is O_RDONLY|O_NONBLOCK and never reads events.
    Callers must still retire this evidence with the selected owner lifetime.
    """

    def __init__(self, identity, device: DeviceIdentity, profile: LayoutProfile, *,
                 resolver: InputIdentityResolver, clock: Callable[[], float],
                 open_device: Callable = os.open, stat_fd: Callable = os.fstat,
                 ioctl: Callable = fcntl.ioctl, close_fd: Callable = os.close):
        if (type(identity) is not tuple or len(identity) != 2
                or any(type(value) is not str or not value for value in identity)):
            raise ValueError("explicit runtime instance/lifetime required")
        if type(device) is not DeviceIdentity:
            raise TypeError("selected touchpad DeviceIdentity required")
        if type(profile) is not LayoutProfile:
            raise TypeError("exact pinned LayoutProfile required")
        validate_layout_profile(profile)
        if (device.vendor, device.product) != (profile.vendor_id, profile.product_id):
            raise InputIdentityError("selected touchpad does not match the pinned layout profile")
        if (not callable(getattr(resolver, "resolve", None)) or not callable(clock)
                or not all(callable(fn) for fn in (open_device, stat_fd, ioctl, close_fd))):
            raise TypeError("identity resolver, trusted clock and ioctl operations required")
        self._identity, self._device, self._profile = identity, device, profile
        self._resolver, self._clock = resolver, clock
        self._open, self._stat_fd, self._ioctl, self._close = (
            open_device, stat_fd, ioctl, close_fd)

    def __call__(self, *, timeout: float) -> TouchpadGeometrySnapshot:
        timeout = _wait_time(timeout, positive=True)
        if timeout > XINPUT_QUERY_TIMEOUT_MAX:
            raise ValueError("timeout exceeds the bounded input-query limit")
        before = self._resolver.resolve(self._device.event_path)
        if before != self._device:
            raise InputIdentityError("selected touchpad identity changed before axis query")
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
            x_axis = self._read_axis(fd, EVIOCGABS_X_REQUEST)
            y_axis = self._read_axis(fd, EVIOCGABS_Y_REQUEST)
            after = self._resolver.resolve(self._device.event_path)
            if after != before:
                raise InputIdentityError("selected touchpad identity changed during axis query")
            captured_at = self._clock()
            if not _finite_time(captured_at):
                raise ValueError("invalid trusted monotonic clock")
            return self._geometry(x_axis, y_axis, captured_at)
        finally:
            self._close(fd)

    def _read_axis(self, fd: int, request: int) -> AxisRange:
        buffer = bytearray(_ABSINFO_SIZE)
        result = self._ioctl(fd, request, buffer, True)
        if type(result) is not int or result != 0:
            raise OSError("EVIOCGABS returned an unexpected ioctl result")
        _, minimum, maximum, _, _, _ = _ABSINFO.unpack(buffer)
        return AxisRange(minimum, maximum)

    def _geometry(self, x_axis: AxisRange, y_axis: AxisRange,
                  captured_at: float) -> TouchpadGeometrySnapshot:
        profile = self._profile
        min_x = x_axis.minimum + profile.left_offset
        max_x = x_axis.maximum - profile.right_offset
        # gx551.py omits top_offset/bottom_offset; upstream defaults both to zero.
        min_y, max_y = y_axis.minimum, y_axis.maximum
        if min_x >= max_x or min_y >= max_y:
            raise ValueError("layout offsets leave no touchpad key-grid area")
        rows, columns = profile.row_count, profile.column_count
        cell_width = (max_x - min_x) / columns
        cell_height = (max_y - min_y) / rows
        if not math.isfinite(cell_width) or not math.isfinite(cell_height):
            raise ValueError("non-finite touchpad key-grid cell dimensions")
        return TouchpadGeometrySnapshot(
            self._identity[0], self._identity[1], self._device, profile,
            x_axis, y_axis, min_x, max_x, min_y, max_y, rows, columns,
            cell_width, cell_height, captured_at,
        )
