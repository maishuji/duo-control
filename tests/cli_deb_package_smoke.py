#!/usr/bin/env python3
"""Run a read-only CLI Debian package lifecycle in a private dpkg root.

This test never installs on the host, runs maintainer scripts, or requires root.
It verifies the generated provenance sidecar, then exercises unpack, a
metadata-only upgrade, remove and purge while preserving an unrelated file.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


PACKAGE = "duo-control"
DPKG_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
FILES = {
    "usr/bin/duo-control": 0o755,
    "usr/share/doc/duo-control/README.md": 0o644,
    "usr/share/doc/duo-control/LICENSE": 0o644,
}


class SmokeError(Exception):
    """Raised when the artifact or private lifecycle is unsafe."""


def require(condition, message):
    if not condition:
        raise SmokeError(message)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(command, **kwargs):
    command = [str(part) for part in command]
    try:
        environment = dict(os.environ)
        environment.update({"PATH": DPKG_PATH, "LC_ALL": "C", "LANG": "C",
                            "HOME": str(Path.cwd()), "DPKG_COLORS": "never"})
        environment.update(kwargs.pop("env", {}))
        return subprocess.run(
            command, check=True, text=True, env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs,
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise SmokeError(f"{command!r} failed: {detail}") from error


def verify_manifest(package):
    manifest = package.with_name(package.name.removesuffix(".deb") + ".manifest.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SmokeError(f"missing or invalid candidate manifest: {manifest}") from error
    require(data.get("manifest_format") == 1, "unsupported candidate manifest format")
    records = data.get("artifacts")
    require(isinstance(records, list) and len(records) == 1, "manifest artifact count is unsafe")
    record = records[0]
    require(record.get("filename") == package.name
            and record.get("size_bytes") == package.stat().st_size
            and record.get("sha256") == sha256(package), "manifest does not match CLI artifact")
    require(all(value is False for value in data.get("safety", {}).values()),
            "manifest contains an unsafe package policy")


def inspect(package, working):
    control = run(["dpkg-deb", "-f", package]).stdout
    fields = dict(line.split(": ", 1) for line in control.splitlines() if ": " in line)
    require(fields.get("Package") == PACKAGE and fields.get("Architecture") == "amd64",
            "unexpected CLI package identity")
    require(re.fullmatch(r"[0-9][0-9A-Za-z.+:~\-]*", fields.get("Version", "")),
            "invalid CLI package version")
    require("read-only" in fields.get("Description", "").lower(), "CLI package is not read-only")
    listing = run(["dpkg-deb", "--contents", package]).stdout.splitlines()
    names = set()
    for line in listing:
        name = line.rsplit(" ", 1)[-1].lstrip("./")
        if not name or name.endswith("/"):
            continue
        names.add(name)
    require(names == set(FILES), f"unexpected CLI package payload: {sorted(names)}")
    return fields, control.encode()


def make_upgrade(original, working, version):
    extracted = working / "upgrade"
    run(["dpkg-deb", "--raw-extract", original, extracted])
    control = extracted / "DEBIAN/control"
    text = control.read_text(encoding="utf-8")
    control.write_text(re.sub(r"^Version: .*?$", f"Version: {version}", text, count=1, flags=re.MULTILINE), encoding="utf-8")
    upgraded = working / "upgrade.deb"
    run(["dpkg-deb", "--build", "--root-owner-group", extracted, upgraded])
    return upgraded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deb", type=Path)
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        print("SKIP: ordinary-user execution is required", file=sys.stderr)
        return 77
    package = args.deb.resolve(strict=True)
    verify_manifest(package)
    original_hash = sha256(package)
    with tempfile.TemporaryDirectory(prefix="cli-deb-smoke-") as directory:
        working = Path(directory)
        original = working / "original.deb"
        shutil.copyfile(package, original)
        fields, control = inspect(original, working)
        upgraded = make_upgrade(original, working, fields["Version"] + "+smoke1")
        inspect(upgraded, working)
        root = working / "root"
        admin = root / "var/lib/dpkg"
        admin.mkdir(parents=True)
        (admin / "status").write_bytes(b"")
        for name in ("updates", "info", "triggers"):
            (admin / name).mkdir()
        sentinel = root / "etc/duo-smoke-owner.conf"
        sentinel.parent.mkdir()
        sentinel.write_bytes(b"unrelated owner configuration; preserve unchanged\n")
        sentinel_hash = sha256(sentinel)
        command = ["dpkg", f"--root={root}", f"--admindir={admin}", "--force-not-root",
                   "--no-triggers", f"--log={working / 'dpkg.log'}", "--abort-after=1"]
        run(command + ["--unpack", original])
        run(command + ["--unpack", upgraded])
        run(command + ["--remove", PACKAGE])
        require(all(not (root / name).exists() for name in FILES),
                "CLI files survived removal")
        run(command + ["--unpack", upgraded])
        run(command + ["--purge", PACKAGE])
        require(not (admin / "status").read_bytes().strip(), "CLI status survived purge")
        require(sha256(sentinel) == sentinel_hash, "unrelated configuration changed")
    require(sha256(package) == original_hash, "original CLI artifact changed")
    print(f"PASS: private CLI unpack/upgrade/remove/purge; payload {len(control)} control bytes")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, SmokeError, subprocess.CalledProcessError, ValueError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        raise SystemExit(1)
