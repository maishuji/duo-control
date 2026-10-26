#!/usr/bin/env python3
"""Optional, unprivileged artifact lifecycle test; never installs on the host.

Run explicitly: python3 tests/gui_deb_package_smoke.py PATH/duo-control-gui.deb
Requires installed Debian dpkg tools, not Cargo, GTK, root, or a desktop session.
Exit 77 means the local tools/configuration cannot safely run this isolated test.
No configure step is performed. The upgrade changes Version only, not the binary.
"""

import argparse
import configparser
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET


PACKAGE = "duo-control-gui"
APP_ID = "io.github.duo_control.DuoControl"
BINARY = "usr/bin/duo-control-gui"
DESKTOP = f"usr/share/applications/{APP_ID}.desktop"
ICON = f"usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg"
README = f"usr/share/doc/{PACKAGE}/README.md"
LICENSE = f"usr/share/doc/{PACKAGE}/LICENSE"
FILES = {BINARY: 0o755, DESKTOP: 0o644, ICON: 0o644, README: 0o644, LICENSE: 0o644}
DIRECTORIES = {"."} | {str(parent) for name in FILES for parent in PurePosixPath(name).parents}
CONTROL_FIELDS = {"package", "version", "section", "priority", "maintainer",
                  "architecture", "depends", "description"}
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
TIMEOUT = 30
MAX_TAR_BYTES = 64 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024


class Failure(Exception):
    """An artifact or lifecycle assertion failed."""


class UnsafeEnvironment(Exception):
    """Stop rather than weaken isolation or request privilege."""


def require(condition, message):
    if not condition:
        raise Failure(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def parse_fields(data):
    """Read one Debian control/status stanza, rejecting duplicates and ambiguity."""
    text = data.decode("utf-8")
    require("\x00" not in text and "\r" not in text, "invalid control characters")
    fields = {}
    current = None
    for line in text.strip("\n").splitlines():
        require(bool(line), "multiple or empty control stanzas")
        if line[0] in " \t":
            require(current is not None, "orphan control continuation")
            fields[current] += "\n" + line
            continue
        key, separator, value = line.partition(":")
        key = key.lower()
        require(separator and re.fullmatch(r"[a-z][a-z0-9-]*", key), "invalid control field")
        require(key not in fields, f"duplicate control field: {key}")
        fields[key] = value.strip()
        current = key
    return fields


def inspect_tar(data, files, directories):
    """Allow only exact regular files and canonical parent directories; never extract."""
    require(len(data) <= MAX_TAR_BYTES, "archive exceeds smoke-test size limit")
    payload = {}
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive:
            require(member.name and not member.name.startswith("/"),
                    f"absolute or empty archive path: {member.name!r}")
            name = member.name
            if name.startswith("./"):
                name = name[2:]
            if member.isdir():
                name = name.removesuffix("/")
            name = name or "."
            require(not name.startswith("/") and str(PurePosixPath(name)) == name,
                    f"noncanonical archive path: {member.name!r}")
            require(name == "." or all(part not in ("", ".", "..") for part in name.split("/")),
                    f"unsafe archive path: {member.name!r}")
            require(name not in seen, f"duplicate archive member: {name}")
            seen.add(name)
            require(member.uid == 0 and member.gid == 0, f"non-root archive ownership: {name}")
            require(not member.pax_headers and member.sparse is None,
                    f"unsupported extended/sparse archive member: {name}")
            if member.isdir():
                require(name in directories and member.mode == 0o755,
                        f"unexpected directory or mode: {name}")
            else:
                require(member.isreg() and name in files, f"unexpected or nonregular file: {name}")
                require(member.mode == files[name], f"incorrect file mode: {name}")
                require(0 < member.size <= MAX_TAR_BYTES, f"invalid file size: {name}")
                payload[name] = archive.extractfile(member).read()
    require(seen == set(files) | set(directories), "missing or unexpected archive members")
    return payload


def verify_content(fields, files):
    require(set(fields) == CONTROL_FIELDS, "unexpected package control fields")
    require(fields["package"] == PACKAGE, "unexpected package name")
    require(fields["architecture"] == "amd64", "only the recorded amd64 artifact is supported")
    require(fields["section"] == "utils" and fields["priority"] == "optional", "unexpected package metadata")
    require(re.fullmatch(r"[0-9][0-9A-Za-z.+:~\-]*", fields["version"]), "invalid package version")
    require("read-only" in fields["description"].lower(), "package is not labeled read-only")
    dependencies = fields["depends"].split(", ")
    require(all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(?: \(>= [0-9A-Za-z.+:~\-]+\))?", item)
                for item in dependencies), "unexpected dependency syntax")
    names = {item.split(" ", 1)[0] for item in dependencies}
    require({"libgtk-4-1", "libadwaita-1-0", "libkf5screen-bin"} <= names and "duo-control" not in names,
            "missing GUI/helper dependencies or mandatory CLI dependency")
    require("libkf5screen-bin (>= 4:5.27.5-2)" in dependencies, "missing pinned-helper dependency")

    binary = files[BINARY]
    require(len(binary) >= 64 and binary[:7] == b"\x7fELF\x02\x01\x01" and binary[7] in (0, 3),
            "binary is not native little-endian ELF64 System V/Linux")
    elf_type, machine, version = struct.unpack_from("<HHI", binary, 16)
    require(elf_type in (2, 3) and machine == 62 and version == 1
            and struct.unpack_from("<H", binary, 52)[0] == 64, "invalid amd64 ELF executable header")
    require(b"/usr/bin/kscreen-doctor" in binary, "binary lacks the packaged helper path")

    desktop = configparser.ConfigParser(interpolation=None, strict=True)
    desktop.optionxform = str
    desktop.read_string(files[DESKTOP].decode("utf-8"))
    require(desktop.sections() == ["Desktop Entry"] and not desktop.defaults(), "unexpected desktop sections")
    entry = desktop["Desktop Entry"]
    expected = {"Type": "Application", "Exec": "/usr/bin/duo-control-gui", "Icon": APP_ID,
                "Terminal": "false", "Categories": "System;Monitor;", "StartupNotify": "true"}
    require(set(entry) == set(expected) | {"Name", "Comment", "Keywords"}, "unexpected desktop keys")
    require(all(entry[key] == value for key, value in expected.items()), "incorrect desktop identity/behavior")
    require(all("read-only" in entry[key].lower() for key in ("Name", "Comment")), "desktop is not read-only")

    svg = files[ICON].decode("utf-8")
    require("<!" not in svg and "<?" not in svg, "SVG declarations/entities are forbidden")
    icon = ET.fromstring(svg)
    namespace = "{http://www.w3.org/2000/svg}"
    require(icon.tag == namespace + "svg" and icon.get("viewBox") == "0 0 128 128", "incorrect SVG root")
    allowed = {"svg": {"width", "height", "viewBox"}, "title": set(), "desc": set(),
               "rect": {"x", "y", "width", "height", "rx", "fill"}, "path": {"d", "fill"}}
    for element in icon.iter():
        tag = element.tag.removeprefix(namespace)
        require(element.tag == namespace + tag and tag in allowed and set(element.attrib) <= allowed[tag],
                "SVG contains unexpected elements or active/external attributes")
        require("fill" not in element.attrib or re.fullmatch(r"#[0-9a-fA-F]{6}", element.attrib["fill"]),
                "SVG fill must be a literal color")
    require(len(icon.findall(namespace + "rect")) >= 4, "SVG does not depict two screens")
    for name in (README, LICENSE):
        require(bool(files[name].decode("utf-8").strip()), f"empty documentation: {name}")


@dataclass
class Artifact:
    control: bytes
    fields: dict
    files: dict


class Runner:
    def __init__(self, working):
        self.working = working
        for name in ("home", "tmp"):
            (working / name).mkdir()
        # Do not inherit DPKG_FORCE, alternate databases, PATH tools, or user config.
        self.env = {"PATH": SYSTEM_PATH, "LC_ALL": "C", "LANG": "C", "DPKG_COLORS": "never",
                    "HOME": str(working / "home"), "TMPDIR": str(working / "tmp")}
        self.dpkg = shutil.which("dpkg", path=SYSTEM_PATH)
        self.deb = shutil.which("dpkg-deb", path=SYSTEM_PATH)
        if not self.dpkg or not self.deb:
            raise UnsafeEnvironment("installed dpkg and dpkg-deb are required; no tools will be installed")

    def run(self, command, *, check=True):
        """Collect bounded pipes under one deadline; never drain after an error."""
        command = [str(part) for part in command]
        print("COMMAND:", shlex.join(command), flush=True)
        deadline = time.monotonic() + TIMEOUT
        process = subprocess.Popen(command, cwd=self.working, env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                   bufsize=0)
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        limits = {"stdout": MAX_TAR_BYTES, "stderr": MAX_STDERR_BYTES}
        try:
            with selectors.DefaultSelector() as selector:
                for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, TIMEOUT)
                    for key, _events in selector.select(remaining):
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, TIMEOUT)
                        name = key.data
                        available = limits[name] - len(buffers[name])
                        try:
                            # One excess byte detects overflow without storing past the cap.
                            chunk = os.read(key.fd, min(64 * 1024, available + 1))
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        elif len(chunk) > available:
                            raise Failure(f"{name} output exceeds {limits[name]}-byte limit")
                        else:
                            buffers[name].extend(chunk)
                process.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            # The leader may have exited while a descendant still owns a pipe.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.stdout.close()
            process.stderr.close()
            process.wait(timeout=5)
            raise
        finally:
            process.stdout.close()
            process.stderr.close()
        stdout, stderr = bytes(buffers["stdout"]), bytes(buffers["stderr"])
        if check and process.returncode:
            raise Failure(f"command exited {process.returncode}: {stderr.decode(errors='replace')[-4000:]}")
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    def inspect(self, package):
        control = inspect_tar(self.run([self.deb, "--ctrl-tarfile", package]).stdout,
                              {"control": 0o644}, {"."})["control"]
        fields = parse_fields(control)
        files = inspect_tar(self.run([self.deb, "--fsys-tarfile", package]).stdout, FILES, DIRECTORIES)
        verify_content(fields, files)
        return Artifact(control, fields, files)


def safe_host_configuration():
    """dpkg invoke hooks are outside chroot: refuse them before any root operation."""
    paths = [Path("/etc/dpkg/dpkg.cfg"), Path.home() / ".dpkg.cfg"]
    fragments = Path("/etc/dpkg/dpkg.cfg.d")
    try:
        if fragments.exists():
            paths.extend(sorted(fragments.iterdir()))
        for path in paths:
            if not path.exists():
                continue
            if not path.is_file():
                raise UnsafeEnvironment(f"cannot safely inspect dpkg configuration: {path}")
            for line in path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                option = re.split(r"[=\s]", line, maxsplit=1)[0]
                # The log setting is overridden explicitly with a temporary path.
                if option not in {"no-debsig", "no-pager", "log"}:
                    raise UnsafeEnvironment(f"refusing host dpkg option {option!r} in {path}")
    except OSError as error:
        raise UnsafeEnvironment(f"cannot inspect host dpkg configuration: {error}") from error


def verify_root(root, artifact, sentinel, sentinel_hash, *, present):
    require(sentinel.is_file() and not sentinel.is_symlink() and sha256(sentinel) == sentinel_hash,
            "unrelated configuration sentinel changed")
    require(stat.S_IMODE(sentinel.stat().st_mode) == 0o640, "sentinel permissions changed")
    for name, mode in FILES.items():
        path = root / name
        if present:
            require(path.is_file() and not path.is_symlink(), f"missing or unsafe unpacked file: {name}")
            require(path.read_bytes() == artifact.files[name], f"unpacked content mismatch: {name}")
            require(stat.S_IMODE(path.stat().st_mode) == mode, f"unpacked mode mismatch: {name}")
        else:
            require(not path.exists() and not path.is_symlink(), f"owned file survived removal: {name}")
    # No package may introduce links or files beyond its payload and the private DB.
    for path in root.rglob("*"):
        require(not path.is_symlink(), f"unexpected fake-root symlink: {path}")
        if path.is_file():
            relative = str(path.relative_to(root))
            require(relative in FILES or path == sentinel or relative.startswith("var/lib/dpkg/"),
                    f"unexpected fake-root file: {relative}")


def verify_status(admin, version=None):
    raw = (admin / "status").read_bytes().strip()
    if version is None:
        if raw:
            fields = parse_fields(raw)
            require(fields.get("package") == PACKAGE and fields.get("status") == "deinstall ok not-installed",
                    "package remained unpacked/configured after removal")
        return
    fields = parse_fields(raw)
    require(fields.get("package") == PACKAGE and fields.get("version") == version
            and fields.get("status") == "install ok unpacked" and fields.get("architecture") == "amd64",
            f"incorrect isolated dpkg state, expected {version} unpacked")
    print(f"STATUS: {PACKAGE} {version}: install ok unpacked")


def lifecycle(runner, original, artifact):
    safe_host_configuration()
    help_text = runner.run([runner.dpkg, "--help"]).stdout
    force_help = runner.run([runner.dpkg, "--force-help"]).stdout
    if (b"--root" not in help_text or b"not-root" not in force_help
            or not any(option in help_text for option in (b"--no-triggers", b"--[no-]triggers"))):
        raise UnsafeEnvironment("installed dpkg lacks required isolation options")
    architecture = runner.run([runner.dpkg, "--print-architecture"]).stdout.strip()
    if architecture != b"amd64":
        raise UnsafeEnvironment("this smoke test supports native Debian amd64 only")

    newer = artifact.fields["version"] + "+smoke1"
    runner.run([runner.dpkg, "--compare-versions", artifact.fields["version"], "lt", newer])
    stage = runner.working / "metadata-upgrade"
    (stage / "DEBIAN").mkdir(parents=True)
    for name, contents in artifact.files.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        path.chmod(FILES[name])
    upgraded_control, count = re.subn(rb"(?im)^Version:[^\n]*$", b"Version: " + newer.encode(), artifact.control)
    require(count == 1, "cannot update precisely one Version field")
    (stage / "DEBIAN/control").write_bytes(upgraded_control)
    (stage / "DEBIAN/control").chmod(0o644)
    stage.chmod(0o755)
    for path in stage.rglob("*"):
        if path.is_dir():
            path.chmod(0o755)
    upgraded = runner.working / "metadata-upgrade.deb"
    runner.run([runner.deb, "--build", "--root-owner-group", stage, upgraded])
    new_artifact = runner.inspect(upgraded)
    expected_fields = dict(artifact.fields, version=newer)
    require(new_artifact.fields == expected_fields and new_artifact.files == artifact.files,
            "metadata upgrade changed something other than Version")
    print(f"METADATA-ONLY UPGRADE: {artifact.fields['version']} -> {newer}; identical payload/binary")

    root = runner.working / "root"
    root.mkdir()
    admin = root / "var/lib/dpkg"
    admin.mkdir(parents=True)
    (admin / "status").write_bytes(b"")
    for name in ("updates", "info", "triggers"):
        (admin / name).mkdir()
    sentinel = root / "etc/duo-smoke-owner.conf"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b"unrelated owner configuration; preserve unchanged\n")
    sentinel.chmod(0o640)
    sentinel_hash = sha256(sentinel)
    command = [runner.dpkg, f"--root={root}", f"--admindir={admin}", "--force-not-root",
               "--no-triggers", f"--log={runner.working / 'dpkg.log'}", "--abort-after=1"]
    result = runner.run(command + ["--unpack", original], check=False)
    if result.returncode:
        raise UnsafeEnvironment("installed dpkg cannot unpack safely without privilege: "
                                + result.stderr.decode(errors="replace")[-4000:])
    verify_status(admin, artifact.fields["version"])
    verify_root(root, artifact, sentinel, sentinel_hash, present=True)
    runner.run(command + ["--unpack", upgraded])
    verify_status(admin, newer)
    verify_root(root, artifact, sentinel, sentinel_hash, present=True)
    runner.run(command + ["--remove", PACKAGE])
    verify_status(admin)
    verify_root(root, artifact, sentinel, sentinel_hash, present=False)
    print("REMOVE: all five owned files absent; unrelated configuration preserved")
    # Re-unpack so purge must remove real owned files rather than pass as a no-op.
    runner.run(command + ["--unpack", upgraded])
    verify_status(admin, newer)
    verify_root(root, artifact, sentinel, sentinel_hash, present=True)
    runner.run(command + ["--purge", PACKAGE])
    require(not (admin / "status").read_bytes().strip(), "purged package retained status records")
    verify_root(root, artifact, sentinel, sentinel_hash, present=False)
    print("PURGE: all five owned files and status absent; unrelated configuration preserved")


def verify_manifest(package):
    """Require the builder's sidecar to identify exactly this immutable artifact."""
    manifest = package.with_name(package.name.removesuffix(".deb") + ".manifest.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise Failure(f"missing or invalid candidate manifest: {manifest}") from error
    require(data.get("manifest_format") == 1, "unsupported candidate manifest format")
    artifacts = data.get("artifacts")
    require(isinstance(artifacts, list) and len(artifacts) == 1,
            "candidate manifest must identify exactly one artifact")
    artifact = artifacts[0]
    require(artifact.get("filename") == package.name
            and artifact.get("size_bytes") == package.stat().st_size
            and artifact.get("sha256") == sha256(package),
            "candidate manifest does not match the package artifact")
    safety = data.get("safety")
    require(isinstance(safety, dict) and all(value is False for value in safety.values()),
            "candidate manifest contains an unsafe package policy")
    provenance = data.get("provenance")
    require(isinstance(provenance, dict) and provenance.get("numberpad_upstream_commit"),
            "candidate manifest lacks NumberPad provenance")


def smoke(package):
    if os.geteuid() == 0:
        raise UnsafeEnvironment("run as an ordinary user; root execution is intentionally refused")
    verify_manifest(package)
    original_hash = sha256(package)
    working = None
    try:
        with tempfile.TemporaryDirectory(prefix="gui-deb-smoke-") as directory:
            working = Path(directory)
            runner = Runner(working)
            snapshot = working / "original.deb"
            shutil.copyfile(package, snapshot)
            require(sha256(snapshot) == original_hash, "artifact changed while creating snapshot")
            artifact = runner.inspect(snapshot)
            print("PREFLIGHT: exact control/payload allowlists, root archive ownership/modes, ELF and assets passed")
            for name, contents in sorted({"DEBIAN/control": artifact.control, **artifact.files}.items()):
                print("SHA256:", hashlib.sha256(contents).hexdigest(), name)
            lifecycle(runner, snapshot, artifact)
    finally:
        require(sha256(package) == original_hash, "original artifact hash changed")
        require(working is None or not working.exists(), "temporary directory was not cleaned")
        print("ORIGINAL SHA256:", original_hash)
        print("CLEANUP: temporary test tree removed; original artifact unchanged")


def interrupted(signum, _frame):
    """Unwind subprocess and temporary-directory cleanup on termination signals."""
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deb", type=Path, help="existing GUI .deb; never installed on the host")
    args = parser.parse_args()
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    try:
        smoke(args.deb.resolve(strict=True))
    except UnsafeEnvironment as error:
        print(f"SKIP: {error}", file=sys.stderr)
        return 77
    except (Failure, OSError, ValueError, tarfile.TarError, ET.ParseError,
            configparser.Error, subprocess.TimeoutExpired) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    print("PASS: isolated unpack, metadata-only upgrade, remove and purge; never configured or launched")
    return 0


if __name__ == "__main__":
    sys.exit(main())
