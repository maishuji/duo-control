#!/usr/bin/env python3
"""Build a deterministic read-only candidate bundle from verified Debian artifacts."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile


PACKAGE_NAMES = ("duo-control.deb", "duo-control-gui.deb")
_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+:~\-]*$")


class BundleError(ValueError):
    """Raised when candidate artifacts cannot form one safe bundle."""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(package: Path) -> dict[str, object]:
    manifest_path = package.with_name(package.name.removesuffix(".deb") + ".manifest.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BundleError(f"missing or invalid sidecar: {manifest_path}") from error
    if manifest.get("manifest_format") != 1:
        raise BundleError(f"unsupported manifest format: {manifest_path}")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or len(artifacts) != 1:
        raise BundleError(f"sidecar must identify exactly one artifact: {manifest_path}")
    record = artifacts[0]
    if (record.get("filename") != package.name
            or record.get("size_bytes") != package.stat().st_size
            or record.get("sha256") != sha256(package)):
        raise BundleError(f"sidecar does not match artifact: {package}")
    safety = manifest.get("safety")
    if not isinstance(safety, dict) or any(value is not False for value in safety.values()):
        raise BundleError(f"unsafe package policy in sidecar: {manifest_path}")
    package_info = manifest.get("package")
    source = manifest.get("source")
    if (not isinstance(package_info, dict) or not isinstance(package_info.get("version"), str)
            or not _VERSION.fullmatch(package_info["version"])
            or not isinstance(source, dict) or not isinstance(source.get("git_revision"), str)
            or not source["git_revision"]):
        raise BundleError(f"incomplete candidate identity: {manifest_path}")
    return manifest


def create_bundle(artifact_directory: Path, destination: Path) -> dict[str, object]:
    """Verify both read-only packages and publish a fixed-metadata tar.gz bundle."""
    artifact_directory = artifact_directory.resolve()
    packages = [artifact_directory / name for name in PACKAGE_NAMES]
    if any(not package.is_file() for package in packages):
        missing = [str(package) for package in packages if not package.is_file()]
        raise BundleError("missing required read-only artifacts: " + ", ".join(missing))
    manifests = [read_manifest(package) for package in packages]
    identities = {
        (manifest["package"]["version"], manifest["source"]["git_revision"])
        for manifest in manifests
    }
    if len(identities) != 1:
        raise BundleError("candidate artifacts have divergent version or source revision")
    version, revision = next(iter(identities))
    metadata = {
        "bundle_format": 1,
        "candidate": {"package_version": version, "source_revision": revision},
        "artifacts": [
            {"filename": package.name, "sha256": sha256(package), "size_bytes": package.stat().st_size}
            for package in packages
        ],
        "safety": {
            "read_only_packages_only": True,
            "numberpad_writer_included": False,
            "driver_replacement_included": False,
        },
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    metadata_bytes = (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode()
    with temporary.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.PAX_FORMAT) as archive:
                for name, data in (
                    ("candidate-manifest.json", metadata_bytes),
                    *( (package.name, package.read_bytes()) for package in packages ),
                    *( (package.name.removesuffix(".deb") + ".manifest.json",
                        (artifact_directory / (package.name.removesuffix(".deb") + ".manifest.json")).read_bytes())
                       for package in packages ),
                ):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o644
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = 0
                    archive.addfile(info, io.BytesIO(data))
    temporary.replace(destination)
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact_directory", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        create_bundle(args.artifact_directory, args.destination)
    except (OSError, BundleError) as error:
        print(f"candidate bundle failed: {error}", file=sys.stderr)
        return 1
    print(args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
