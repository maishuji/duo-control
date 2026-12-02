import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from integrations.numberpad.linux_observation import (
    InputIdentityError,
    LinuxInputIdentityResolver,
)


class LinuxInputIdentityResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sysfs = self.root / "sys/class/input"
        self.dev = self.root / "dev/input"
        event = self.sysfs / "event8"
        (event / "device/id").mkdir(parents=True)
        (event / "name").write_text("ASUE touchpad\n")
        (event / "device/name").write_text("ASUE touchpad\n")
        (event / "device/id/bustype").write_text("0018\n")
        (event / "device/id/vendor").write_text("04f3\n")
        (event / "device/id/product").write_text("31f7\n")
        (event / "dev").write_text("13:72\n")
        self.node = self.dev / "event8"
        self.node.parent.mkdir(parents=True)
        self.node.write_text("not opened by the resolver")
        self.target = "/sys/devices/platform/i2c/input/input20"
        self.device_stat = SimpleNamespace(
            st_mode=stat.S_IFCHR | 0o600,
            st_rdev=os.makedev(13, 72),
        )

    def resolver(self, *, realpath=None, device_stat=None, sysfs_stats=None):
        sysfs_stats = list(sysfs_stats or [SimpleNamespace(st_mode=stat.S_IFDIR, st_ino=42)])
        def stat_sysfs(path):
            return sysfs_stats.pop(0) if len(sysfs_stats) > 1 else sysfs_stats[0]
        return LinuxInputIdentityResolver(
            sysfs_class_input=self.sysfs,
            dev_input=self.dev,
            realpath=realpath or (lambda path: self.target),
            stat_path=lambda path: device_stat or self.device_stat,
            stat_sysfs=stat_sysfs,
        )

    def test_resolves_verified_event_sysfs_and_device_number(self):
        identity = self.resolver().resolve("/dev/input/event8")
        self.assertEqual(identity.event_path, "/dev/input/event8")
        self.assertEqual(identity.sysfs_path, self.target)
        self.assertEqual(identity.sysfs_inode, 42)
        self.assertEqual(identity.name, "ASUE touchpad")
        self.assertEqual((identity.bustype, identity.vendor, identity.product), (0x18, 0x04F3, 0x31F7))
        self.assertEqual((identity.device_major, identity.device_minor), (13, 72))

    def test_rejects_non_character_device(self):
        bad_stat = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_rdev=0)
        with self.assertRaises(InputIdentityError):
            self.resolver(device_stat=bad_stat).resolve("/dev/input/event8")

    def test_rejects_event_node_device_number_disagreement(self):
        bad_stat = SimpleNamespace(st_mode=stat.S_IFCHR | 0o600, st_rdev=os.makedev(13, 73))
        with self.assertRaises(InputIdentityError):
            self.resolver(device_stat=bad_stat).resolve("/dev/input/event8")

    def test_rejects_sysfs_kobject_replacement_during_snapshot(self):
        stats = (SimpleNamespace(st_mode=stat.S_IFDIR, st_ino=42),
                 SimpleNamespace(st_mode=stat.S_IFDIR, st_ino=99))
        with self.assertRaises(InputIdentityError):
            self.resolver(sysfs_stats=stats).resolve("/dev/input/event8")

    def test_rejects_sysfs_replacement_during_snapshot(self):
        paths = iter((self.target, "/sys/devices/replacement/input/input20"))
        with self.assertRaises(InputIdentityError):
            self.resolver(realpath=lambda _path: next(paths)).resolve("/dev/input/event8")

    def test_rejects_malformed_event_path_and_sysfs_metadata(self):
        resolver = self.resolver()
        for path in ("/dev/input/event08", "event8", "/dev/input/event8/../event9"):
            with self.subTest(path=path), self.assertRaises(InputIdentityError):
                resolver.resolve(path)
        (self.sysfs / "event8/device/id/vendor").write_text("not-hex\n")
        with self.assertRaises(InputIdentityError):
            self.resolver().resolve("/dev/input/event8")


if __name__ == "__main__":
    unittest.main()
