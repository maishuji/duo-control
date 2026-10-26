"""Deterministic GUI packaging tests: no Cargo build, GTK, or host changes."""

import configparser
import importlib.util
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "packaging/build-gui-deb.py"
EXPECTED_FEATURES = ["gui", "packaged-gui-read-only", "packaged-helper-paths"]


def load_builder():
    spec = importlib.util.spec_from_file_location("build_gui_deb", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuiDebPackageTests(unittest.TestCase):
    def setUp(self):
        self.builder = load_builder()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / "project"
        (self.project / "packaging").mkdir(parents=True)
        (self.project / "Cargo.toml").write_text('[package]\nname = "duo-control"\n')
        for name in ("README.md", "LICENSE"):
            (self.project / name).write_text("fixture " + name)
        for suffix in ("desktop", "svg"):
            source = ROOT / "packaging" / (self.builder.APP_ID + "." + suffix)
            # Assets are validated separately; keep the build fixture self-contained.
            (self.project / "packaging" / source.name).write_text("fixture " + suffix)
        self.elf = self.root / "custom target/release/duo-control-gui"
        self.elf.parent.mkdir(parents=True)
        self.elf.write_bytes(self.elf_header())
        self.output = self.root / "output"
        self.calls = []
        self.stages = []
        self.contents = None
        self.fail_tool = None
        self.host_architecture = "amd64"
        self.shlibs = "shlibs:Depends=libadwaita-1-0 (>= 1.2), libc6 (>= 2.34), libgtk-4-1 (>= 4.8)\n"
        self.cargo_output = self.artifact()

    @staticmethod
    def elf_header(*, elf_class=2, byte_order=1, machine=62, osabi=0,
                   ident_version=1, version=1, header_size=64, elf_type=3):
        """An ELF64 header fixture, not an executable program or a magic-only stub."""
        ident = b"\x7fELF" + bytes([elf_class, byte_order, ident_version, osabi]) + bytes(8)
        return struct.pack("<16sHHIQQQIHHHHHH", ident, elf_type, machine, version,
                           0, 0, 0, 0, header_size, 56, 0, 64, 0, 0)

    def artifact(self, **changes):
        artifact = {
            "reason": "compiler-artifact",
            "manifest_path": str(self.project / "Cargo.toml"),
            "package_id": "path+file:///fixture#duo-control@0.1.0",
            "target": {"name": "duo-control-gui", "kind": ["bin"]},
            "profile": {"test": False},
            "features": EXPECTED_FEATURES.copy(),
            "executable": str(self.elf),
        }
        artifact.update(changes)
        return json.dumps(artifact) + "\n"

    def fake_run(self, command, **kwargs):
        command = [str(part) for part in command]
        self.calls.append((command, kwargs))
        tool = Path(command[0]).name
        if tool == self.fail_tool:
            if tool == "dpkg-deb":
                Path(command[-1]).write_bytes(b"partial failed package")
            raise subprocess.CalledProcessError(1, command, stderr="fixture failure")
        stdout = ""
        if len(command) >= 2 and Path(command[1]).name == "candidate_manifest.py":
            destination = Path(command[2])
            destination.write_text("{\"manifest_format\": 1}\n", encoding="utf-8")
        elif tool == "fixture-cargo":
            stdout = self.cargo_output
        elif tool == "dpkg":
            self.assertEqual(command[1:], ["--print-architecture"])
            stdout = self.host_architecture + "\n"
        elif tool == "dpkg-shlibdeps":
            working = Path(kwargs["cwd"])
            self.assertTrue((working / "debian/control").is_file())
            self.assertTrue((working / "debian/duo-control-gui/DEBIAN").is_dir(),
                            "dpkg-shlibdeps must recognize the prepared package root")
            self.assertEqual(command[1], "-O")
            self.assertEqual(len(command), 3)
            self.assertTrue(command[2].startswith("-e"))
            self.assertNotEqual(command[2], "-e", "dpkg-shlibdeps requires attached -eFILE")
            binary = working / command[2].removeprefix("-e")
            self.assertEqual(binary.read_bytes(), self.elf.read_bytes())
            self.stages.append(working)
            stdout = self.shlibs
        elif tool == "dpkg-deb":
            self.assertEqual(command[1:3], ["--build", "--root-owner-group"])
            stage, destination = map(Path, command[3:])
            self.stages.append(stage.parent)
            self.contents = {
                str(path.relative_to(stage)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
                for path in stage.rglob("*") if path.is_file()
            }
            destination.write_bytes(b"fixture deb")
        else:
            self.fail("unexpected external command: " + repr(command))
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    def build(self):
        with mock.patch.dict(os.environ, {
            "CARGO_BIN": "/fixture tools/fixture-cargo",
            "DUO_CONTROL_PACKAGE_VERSION": "2:0.4.0~rc1-2",
            "DUO_CONTROL_PACKAGE_DISPLAY_WRITES": "1",
            "DUO_KSCREEN_DOCTOR_PATH": "/untrusted/helper",
        }):
            with mock.patch.object(self.builder.subprocess, "run", side_effect=self.fake_run):
                return self.builder.build_package(self.output, project_root=self.project)

    def test_rejects_invalid_version_before_any_build_or_staging(self):
        for version in ("", "abc", "1.0\nDepends: evil", "1 2", "-1", "1:", "x:1.0", "1.0-", "1/2", "1.0_2", "1.0-1:2"):
            with self.subTest(version=version):
                with mock.patch.dict(os.environ, {"DUO_CONTROL_PACKAGE_VERSION": version}):
                    with mock.patch.object(self.builder.subprocess, "run") as run:
                        with self.assertRaisesRegex(ValueError, "version"):
                            self.builder.build_package(self.output, project_root=self.project)
                        run.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_accepts_debian_versions_and_default(self):
        for version in ("0.1.0", "1.0+git20261020", "2:1.0~rc1-2", "1.0-alpha-1", "1.0-1+b2"):
            with self.subTest(version=version):
                self.builder.validate_version(version)
        with mock.patch.dict(os.environ, {"CARGO_BIN": "fixture-cargo"}, clear=True):
            with mock.patch.object(self.builder.subprocess, "run", side_effect=self.fake_run):
                self.builder.build_package(self.output, project_root=self.project)
        self.assertIn(b"Version: 0.1.0\n", self.contents["DEBIAN/control"][0])

    def test_build_selects_exact_json_artifact_and_pins_read_only_features(self):
        self.cargo_output = (
            self.artifact(target={"name": "duo-control", "kind": ["bin"]}, executable="/wrong/cli")
            + self.artifact(manifest_path="/wrong/Cargo.toml", executable="/wrong/dependency")
            + json.dumps({"reason": "build-finished", "success": True}) + "\n"
            + self.artifact(features=list(reversed(EXPECTED_FEATURES)))
        )
        artifact = self.build()
        self.assertEqual(artifact, self.output / "duo-control-gui.deb")
        self.assertEqual(artifact.read_bytes(), b"fixture deb")
        self.assertTrue((self.output / "duo-control-gui.manifest.json").is_file())
        self.assertEqual(self.builder.FEATURES, EXPECTED_FEATURES)
        self.assertEqual(self.builder.FEATURES, sorted(self.builder.FEATURES))
        command, kwargs = next(call for call in self.calls if Path(call[0][0]).name == "fixture-cargo")
        self.assertEqual(command, [
            "/fixture tools/fixture-cargo", "build", "--locked", "--release",
            "--no-default-features", "--features", "gui,packaged-gui-read-only,packaged-helper-paths",
            "--bin", "duo-control-gui", "--message-format=json", "--manifest-path",
            str(self.project / "Cargo.toml"),
        ])
        self.assertEqual(kwargs["env"]["DUO_KSCREEN_DOCTOR_PATH"], "/usr/bin/kscreen-doctor")
        self.assertEqual(kwargs["env"]["CARGO_NET_OFFLINE"], "true")
        self.assertFalse(Path(kwargs["env"]["CARGO_TARGET_DIR"]).exists())
        self.assertEqual(self.contents["usr/bin/duo-control-gui"][0], self.elf.read_bytes())
        self.assertTrue(all(not path.exists() for path in self.stages))

    def test_rejects_missing_extra_and_writer_features(self):
        for features in (
            None, [], ["gui"], ["packaged-helper-paths"], ["gui", 1],
            ["gui", "packaged-helper-paths"],
            ["gui", "packaged-gui-read-only"],
            ["packaged-gui-read-only", "packaged-helper-paths"],
            EXPECTED_FEATURES + ["gui"],
            EXPECTED_FEATURES + ["default"],
            *[EXPECTED_FEATURES + [name] for name in (
                "experimental-writes", "experimental-display-writes",
                "experimental-screenpad-brightness", "packaged-display-writes", "future-writer",
            )],
        ):
            with self.subTest(features=features):
                self.calls.clear()
                self.cargo_output = self.artifact(features=features)
                with self.assertRaisesRegex(ValueError, "features"):
                    self.build()
                self.assertFalse(any(call[0][0] == "dpkg-deb" for call in self.calls))

    def test_rejects_missing_ambiguous_invalid_or_non_elf_artifact(self):
        cases = (
            ("", "artifact"),
            (self.artifact() * 2, "artifact"),
            ("not json\n", "JSON"),
            (self.artifact(executable=None), "artifact"),
            (self.artifact(executable="/missing/gui"), "artifact"),
            (self.artifact(target={"name": "duo-control-gui", "kind": ["lib"]}), "artifact"),
            (self.artifact(profile={"test": True}), "artifact"),
        )
        for output, error in cases:
            with self.subTest(output=output):
                self.cargo_output = output
                with self.assertRaisesRegex(ValueError, error):
                    self.build()
        self.cargo_output = self.artifact()
        self.elf.write_bytes(b"#!/bin/sh\nexit 0\n")
        with self.assertRaisesRegex(ValueError, "ELF"):
            self.build()

    def test_native_amd64_elf_supports_sysv_and_linux_osabi(self):
        for osabi in (0, 3):
            for elf_type in (2, 3):
                with self.subTest(osabi=osabi, elf_type=elf_type):
                    self.elf.write_bytes(self.elf_header(osabi=osabi, elf_type=elf_type))
                    self.build()
                    self.assertIn(b"Architecture: amd64\n", self.contents["DEBIAN/control"][0])

    def test_rejects_incompatible_or_truncated_elf_before_dependencies_or_archive(self):
        cases = {
            "32-bit": self.elf_header(elf_class=1),
            "big-endian": self.elf_header(byte_order=2),
            "ARM": self.elf_header(machine=40),
            "AArch64": self.elf_header(machine=183),
            "i386": self.elf_header(machine=3),
            "foreign OSABI": self.elf_header(osabi=9),
            "ident version": self.elf_header(ident_version=0),
            "ELF version": self.elf_header(version=0),
            "header size": self.elf_header(header_size=52),
            "relocatable object": self.elf_header(elf_type=1),
            "magic only": b"\x7fELF",
            "truncated header": self.elf_header()[:63],
        }
        self.output.mkdir()
        old = self.output / "duo-control-gui.deb"
        old.write_bytes(b"previous package")
        for name, header in cases.items():
            with self.subTest(name=name):
                self.calls.clear()
                self.elf.write_bytes(header)
                with self.assertRaisesRegex(ValueError, "ELF"):
                    self.build()
                tools = {Path(command[0]).name for command, _kwargs in self.calls}
                self.assertNotIn("dpkg-shlibdeps", tools)
                self.assertNotIn("dpkg-deb", tools)
                self.assertEqual(old.read_bytes(), b"previous package")
                self.assertEqual(list(self.output.iterdir()), [old])

    def test_rejects_unsupported_host_architectures_before_dependencies_or_archive(self):
        self.output.mkdir()
        old = self.output / "duo-control-gui.deb"
        old.write_bytes(b"previous package")
        for architecture in ("arm64", "armhf", "i386", "riscv64"):
            with self.subTest(architecture=architecture):
                self.calls.clear()
                self.host_architecture = architecture
                with self.assertRaisesRegex(ValueError, "supports only native Debian amd64"):
                    self.build()
                tools = {Path(command[0]).name for command, _kwargs in self.calls}
                self.assertNotIn("dpkg-shlibdeps", tools)
                self.assertNotIn("dpkg-deb", tools)
                self.assertEqual(old.read_bytes(), b"previous package")
                self.assertEqual(list(self.output.iterdir()), [old])

    def test_repeated_builds_use_fresh_target_dirs_and_preserve_cli_artifact(self):
        self.output.mkdir()
        cli = self.output / "duo-control.deb"
        cli.write_bytes(b"owner CLI package")
        self.build()
        self.build()
        targets = [Path(kwargs["env"]["CARGO_TARGET_DIR"])
                   for command, kwargs in self.calls if Path(command[0]).name == "fixture-cargo"]
        self.assertEqual(len(set(targets)), 2)
        self.assertTrue(all(not path.exists() for path in targets))
        self.assertEqual(cli.read_bytes(), b"owner CLI package")
        self.assertEqual({path.name for path in self.output.iterdir()},
                         {"duo-control.deb", "duo-control-gui.deb",
                          "duo-control-gui.manifest.json"})

    def test_dependencies_and_package_contents_are_separate_and_read_only(self):
        self.build()
        self.assertEqual(set(self.contents), {
            "DEBIAN/control", "usr/bin/duo-control-gui",
            "usr/share/applications/io.github.duo_control.DuoControl.desktop",
            "usr/share/icons/hicolor/scalable/apps/io.github.duo_control.DuoControl.svg",
            "usr/share/doc/duo-control-gui/README.md", "usr/share/doc/duo-control-gui/LICENSE",
        })
        control = self.contents["DEBIAN/control"][0].decode()
        self.assertIn("Package: duo-control-gui\n", control)
        self.assertIn("Version: 2:0.4.0~rc1-2\n", control)
        self.assertIn("Architecture: amd64\n", control)
        self.assertIn("Depends: libadwaita-1-0 (>= 1.2), libc6 (>= 2.34), libgtk-4-1 (>= 4.8), libkf5screen-bin (>= 4:5.27.5-2)\n", control)
        self.assertIn("read-only", control.lower())
        for name, (_data, mode) in self.contents.items():
            self.assertEqual(mode, 0o755 if name == "usr/bin/duo-control-gui" else 0o644)

    def test_missing_or_malformed_shared_library_dependencies_fail_closed(self):
        for output in ("", "shlibs:Depends=\n", "unrelated=value\n", "shlibs:Depends=libc6\nDepends: injected\n", "shlibs:Depends=libc6\nshlibs:Depends=libgtk-4-1\n"):
            with self.subTest(output=output):
                self.shlibs = output
                with self.assertRaisesRegex(ValueError, "dependencies"):
                    self.build()
                self.assertTrue(all(not path.exists() for path in self.stages))
                self.assertFalse((self.output / "duo-control-gui.deb").exists())

    def test_external_failures_clean_temporary_directories_and_preserve_old_artifact(self):
        self.output.mkdir()
        old = self.output / "duo-control-gui.deb"
        old.write_bytes(b"previous package")
        real_temp = tempfile.TemporaryDirectory
        for tool in ("fixture-cargo", "dpkg", "dpkg-shlibdeps", "dpkg-deb"):
            with self.subTest(tool=tool):
                self.fail_tool = tool
                directories = []

                def track_temp(*args, **kwargs):
                    temporary = real_temp(*args, **kwargs)
                    directories.append(Path(temporary.name))
                    return temporary

                with mock.patch.object(self.builder.tempfile, "TemporaryDirectory", side_effect=track_temp):
                    with self.assertRaises(subprocess.CalledProcessError):
                        self.build()
                self.assertTrue(all(not path.exists() for path in directories))
                self.assertEqual(old.read_bytes(), b"previous package")
                self.assertEqual(list(self.output.iterdir()), [old])

    def test_staging_and_interrupt_failures_also_clean_up(self):
        real_temp = tempfile.TemporaryDirectory
        for failure in (OSError("fixture copy failed"), KeyboardInterrupt()):
            directories = []

            def track_temp(*args, **kwargs):
                temporary = real_temp(*args, **kwargs)
                directories.append(Path(temporary.name))
                return temporary

            with mock.patch.object(self.builder.tempfile, "TemporaryDirectory", side_effect=track_temp):
                with mock.patch.object(self.builder.shutil, "copyfile", side_effect=failure):
                    with self.assertRaises(type(failure)):
                        self.build()
            self.assertTrue(all(not path.exists() for path in directories))
            self.assertFalse((self.output / "duo-control-gui.deb").exists())


class DesktopAssetsTests(unittest.TestCase):
    def test_desktop_entry_is_read_only_and_uses_application_identity(self):
        config = configparser.ConfigParser(interpolation=None)
        config.read(ROOT / "packaging/io.github.duo_control.DuoControl.desktop")
        entry = config["Desktop Entry"]
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(entry["Exec"], "/usr/bin/duo-control-gui")
        self.assertEqual(entry["Icon"], "io.github.duo_control.DuoControl")
        self.assertEqual(entry["Terminal"], "false")
        self.assertIn("read-only", entry["Name"].lower())
        self.assertIn("read-only", entry["Comment"].lower())
        self.assertNotIn("Actions", entry)
        self.assertNotEqual(entry.get("DBusActivatable"), "true")

    def test_icon_is_self_contained_two_screen_svg(self):
        icon = ROOT / "packaging/io.github.duo_control.DuoControl.svg"
        content = icon.read_text()
        root = ET.fromstring(content)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertEqual(root.attrib["viewBox"], "0 0 128 128")
        self.assertGreaterEqual(len(root.findall("{http://www.w3.org/2000/svg}rect")), 2)
        self.assertNotIn("href", content)
        self.assertNotIn("<script", content)
        self.assertNotIn("<!ENTITY", content)


if __name__ == "__main__":
    unittest.main()
