"""Detached Linux input-device identity supplied by the selected owner.

Values are discovery evidence, not authentication. The owner must resolve and
revalidate these paths against the live device and retire the lifetime on hotplug.
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True, slots=True)
class DeviceIdentity:
    """One input node, its canonical sysfs parent and kernel-reported identity."""

    event_path: str
    sysfs_path: str
    name: str
    bustype: int
    vendor: int
    product: int
    sysfs_inode: int
    device_major: int
    device_minor: int

    def __post_init__(self):
        if (type(self.event_path) is not str
                or re.fullmatch(r"/dev/input/event(?:0|[1-9][0-9]*)", self.event_path) is None):
            raise ValueError("canonical /dev/input/eventN path required")
        if (type(self.sysfs_path) is not str or not self.sysfs_path.startswith("/sys/devices/")
                or PurePosixPath(self.sysfs_path).as_posix() != self.sysfs_path
                or ".." in self.sysfs_path.split("/") or "\x00" in self.sysfs_path):
            raise ValueError("canonical /sys/devices path required")
        if (type(self.name) is not str or not self.name.strip()
                or any(char in self.name for char in "\x00\r\n")):
            raise ValueError("nonempty kernel device name required")
        for field in ("bustype", "vendor", "product"):
            value = getattr(self, field)
            if type(value) is not int or not 0 <= value <= 0xFFFF:
                raise ValueError(f"{field} must be a 16-bit integer")
        if type(self.sysfs_inode) is not int or self.sysfs_inode <= 0:
            raise ValueError("sysfs_inode must be a positive inode number")
        for field in ("device_major", "device_minor"):
            value = getattr(self, field)
            if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
                raise ValueError(f"{field} must be a 32-bit integer")
