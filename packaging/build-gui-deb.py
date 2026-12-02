#!/usr/bin/env python3
"""Build a separate read-only GUI .deb without installing or launching anything.

Usage: python3 packaging/build-gui-deb.py [OUTPUT_DIRECTORY]
Like build-deb.sh, honors CARGO_BIN and DUO_CONTROL_PACKAGE_VERSION (default
0.1.0). Cargo runs offline with a fresh target directory. All intermediate
files are temporary; only a successful duo-control-gui.deb is retained.
Currently supports native Debian amd64 packaging only.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile


APP_ID = "io.github.duo_control.DuoControl"
PACKAGE = "duo-control-gui"
FEATURES = ["gui", "packaged-gui-read-only", "packaged-helper-paths"]
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MAINTAINER = "Quentin Cartier <daoliangshumaishuji@gmail.com>"
HELPER_DEPENDENCY = "libkf5screen-bin (>= 4:5.27.5-2)"


def validate_version(version):
    """Reject malformed Debian versions and control-field injection before work."""
    if not re.fullmatch(r"[0-9A-Za-z.+:~\-]+", version):
        raise ValueError("invalid Debian package version")
    upstream = version
    if ":" in upstream:
        epoch, upstream = upstream.split(":", 1)
        if not re.fullmatch(r"[0-9]+", epoch):
            raise ValueError("invalid Debian package version epoch")
    if "-" in upstream:
        upstream, revision = upstream.rsplit("-", 1)
        if not re.fullmatch(r"[0-9A-Za-z+.~]+", revision):
            raise ValueError("invalid Debian package version revision")
    if not re.fullmatch(r"[0-9][0-9A-Za-z.+:~\-]*", upstream):
        raise ValueError("invalid Debian package version upstream component")


def cargo_executable(output, project_root):
    """Select exactly one non-test GUI artifact with the read-only feature marker."""
    artifacts = []
    for line in output.splitlines():
        try:
            message = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError("invalid Cargo JSON output") from error
        if not isinstance(message, dict):
            raise ValueError("invalid Cargo JSON message")
        if message.get("reason") == "build-finished" and not message.get("success"):
            raise ValueError("Cargo reported an unsuccessful build")
        if message.get("reason") != "compiler-artifact":
            continue
        target = message.get("target", {})
        if (target.get("name") != PACKAGE or target.get("kind") != ["bin"]
                or message.get("profile", {}).get("test") is not False
                or message.get("manifest_path") != str(project_root / "Cargo.toml")):
            continue
        features = message.get("features")
        if (not isinstance(features, list)
                or not all(isinstance(feature, str) for feature in features)
                or sorted(features) != FEATURES):
            raise ValueError("GUI artifact features must be exactly " + ",".join(FEATURES))
        artifacts.append(message.get("executable"))
    if len(artifacts) != 1 or not isinstance(artifacts[0], str):
        raise ValueError("expected exactly one Cargo GUI executable artifact")
    executable = Path(artifacts[0])
    if not executable.is_absolute() or not executable.is_file():
        raise ValueError("Cargo GUI executable artifact is not an existing absolute file")
    return executable


def validate_native_elf(executable, architecture):
    """Reject unsupported hosts and non-native ELF headers before packaging."""
    if architecture != "amd64":
        raise ValueError(
            f"GUI packaging supports only native Debian amd64; host is {architecture!r}"
        )
    with executable.open("rb") as binary:
        header = binary.read(64)
    if header[:4] != b"\x7fELF":
        raise ValueError("Cargo GUI executable artifact is not ELF")
    if len(header) != 64:
        raise ValueError("truncated ELF header: expected 64 bytes for Debian amd64")
    if header[4:7] != b"\x02\x01\x01":
        raise ValueError("GUI artifact must be ELF64 little-endian with ELF version 1")
    if header[7] not in (0, 3):
        raise ValueError("GUI ELF OSABI must be System V or Linux")
    elf_type, machine, version = struct.unpack_from("<HHI", header, 16)
    header_size = struct.unpack_from("<H", header, 52)[0]
    if machine != 62:
        raise ValueError("GUI ELF machine must be x86-64 (62) for Debian amd64")
    if elf_type not in (2, 3) or version != 1 or header_size != 64:
        raise ValueError("invalid ELF64 executable header for Debian amd64")


def shared_dependencies(output):
    """Require one nonempty dependency substitution from dpkg-shlibdeps."""
    lines = output.splitlines()
    if len(lines) != 1 or not lines[0].startswith("shlibs:Depends="):
        raise ValueError("missing or malformed shared-library dependencies")
    dependencies = lines[0].removeprefix("shlibs:Depends=")
    if not dependencies.strip() or any(ord(char) < 32 for char in dependencies):
        raise ValueError("missing or malformed shared-library dependencies")
    return dependencies


def copy_file(source, destination, mode=0o644):
    """Stage only explicitly owned files, with predictable package permissions."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(mode)


def build_package(output_dir, *, project_root=PROJECT_ROOT):
    """Build offline, stage unprivileged, and atomically publish the GUI package."""
    version = os.environ.get("DUO_CONTROL_PACKAGE_VERSION", "0.1.0")
    validate_version(version)
    project_root = Path(project_root).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    # Same filesystem as the final artifact, so a failed build cannot replace it.
    with tempfile.TemporaryDirectory(prefix=".duo-control-gui-", dir=output_dir) as directory:
        working = Path(directory)
        env = os.environ.copy()
        env.update({
            "DUO_KSCREEN_DOCTOR_PATH": "/usr/bin/kscreen-doctor",
            "CARGO_TARGET_DIR": str(working / "target"),
            "CARGO_NET_OFFLINE": "true",
        })
        result = subprocess.run([
            os.environ.get("CARGO_BIN", "cargo"), "build", "--locked", "--release",
            "--no-default-features", "--features", ",".join(FEATURES),
            "--bin", PACKAGE, "--message-format=json", "--manifest-path",
            str(project_root / "Cargo.toml"),
        ], cwd=project_root, env=env, check=True, text=True, stdout=subprocess.PIPE)
        executable = cargo_executable(result.stdout, project_root)
        architecture = subprocess.run(
            ["dpkg", "--print-architecture"], check=True, text=True, stdout=subprocess.PIPE,
        ).stdout.strip()
        validate_native_elf(executable, architecture)

        (working / "debian").mkdir()
        stage = working / "debian" / PACKAGE
        (stage / "DEBIAN").mkdir(parents=True)
        binary = stage / "usr/bin" / PACKAGE
        copy_file(executable, binary, 0o755)
        copy_file(project_root / "packaging" / (APP_ID + ".desktop"),
                  stage / "usr/share/applications" / (APP_ID + ".desktop"))
        copy_file(project_root / "packaging" / (APP_ID + ".svg"),
                  stage / "usr/share/icons/hicolor/scalable/apps" / (APP_ID + ".svg"))
        for name in ("README.md", "LICENSE"):
            copy_file(project_root / name, stage / "usr/share/doc" / PACKAGE / name)

        # dpkg-shlibdeps requires source-package metadata even for this standalone
        # builder. Keep it outside the install stage; it must not enter the .deb.
        (working / "debian/control").write_text(
            f"Source: {PACKAGE}\nSection: utils\nPriority: optional\n"
            f"Maintainer: {MAINTAINER}\n\nPackage: {PACKAGE}\nArchitecture: any\n"
            "Description: Read-only ASUS Duo desktop inventory\n", encoding="utf-8",
        )
        result = subprocess.run(
            ["dpkg-shlibdeps", "-O", "-e" + str(binary.relative_to(working))], cwd=working,
            check=True, text=True, stdout=subprocess.PIPE,
        )
        dependencies = shared_dependencies(result.stdout)
        control = stage / "DEBIAN/control"
        control.write_text(
            f"Package: {PACKAGE}\nVersion: {version}\nSection: utils\nPriority: optional\n"
            f"Maintainer: {MAINTAINER}\nArchitecture: {architecture}\n"
            f"Depends: {dependencies}, {HELPER_DEPENDENCY}\n"
            "Description: Read-only ASUS Duo desktop inventory\n"
            " Optional GTK desktop application for read-only hardware and KDE KScreen\n"
            " observations. No hardware-write features, services, or policy changes.\n"
            " The duo-control CLI is packaged separately and is not required.\n",
            encoding="utf-8",
        )
        control.chmod(0o644)
        stage.chmod(0o755)
        for path in stage.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
        pending = working / (PACKAGE + ".deb")
        subprocess.run(
            ["dpkg-deb", "--build", "--root-owner-group", str(stage), str(pending)],
            check=True, stdout=subprocess.PIPE,
        )
        destination = output_dir / (PACKAGE + ".deb")
        pending.replace(destination)
        manifest = output_dir / (PACKAGE + ".manifest.json")
        subprocess.run(
            [sys.executable, str(project_root / "packaging" / "candidate_manifest.py"),
             str(manifest), str(destination)],
            cwd=project_root, check=True, text=True, stdout=subprocess.PIPE,
        )
    return destination


def interrupted(signum, _frame):
    """Let context managers remove temporary files on termination signals."""
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", nargs="?", type=Path,
                        default=PROJECT_ROOT / ".private/debian-validation")
    args = parser.parse_args()
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupted)
    try:
        print(build_package(args.output_dir))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"GUI Debian package build failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
