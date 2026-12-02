#!/usr/bin/env python3
"""Create and verify an explicit, non-restoring rollback manifest.

This tool only snapshots and verifies caller-selected regular files below an
explicit root. It never installs, restores, deletes, changes permissions, or
starts a service. A later authorized trial may use the verified records to
choose its own recovery operation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


_FORMAT = 1
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class RollbackManifestError(ValueError):
    """Raised when a rollback snapshot is incomplete or no longer matches."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_file(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise RollbackManifestError(f"rollback path must be relative and confined: {relative!r}")
    resolved = (root / path).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise RollbackManifestError(f"rollback path escapes root: {relative!r}") from error
    if not resolved.is_file() or resolved.is_symlink():
        raise RollbackManifestError(f"rollback path must be a regular non-symlink file: {relative!r}")
    return resolved


def create_manifest(
    paths: list[str], *, root: Path, source_revision: str, package_version: str,
) -> dict[str, object]:
    """Snapshot exact file identities without changing any selected resource."""
    if not source_revision or not package_version:
        raise RollbackManifestError("source revision and package version are required")
    root = root.resolve()
    records = []
    for relative in sorted(set(paths)):
        path = _relative_file(root, relative)
        stat = path.stat()
        records.append({
            "mode": stat.st_mode & 0o777,
            "path": relative,
            "sha256": _sha256(path),
            "size_bytes": stat.st_size,
        })
    if not records:
        raise RollbackManifestError("at least one rollback file is required")
    return {
        "manifest_format": _FORMAT,
        "candidate": {
            "package_version": package_version,
            "source_revision": source_revision,
        },
        "files": records,
        "rollback": {
            "automatic_restore": False,
            "requires_owner_authorization": True,
            "verification": "exact path, mode, size and SHA-256 match",
        },
    }


def verify_manifest(
    manifest: dict[str, object], *, root: Path, source_revision: str, package_version: str,
) -> None:
    """Refuse verification on any candidate, version, path or content drift."""
    if manifest.get("manifest_format") != _FORMAT:
        raise RollbackManifestError("unsupported rollback manifest format")
    candidate = manifest.get("candidate")
    if (not isinstance(candidate, dict)
            or candidate.get("source_revision") != source_revision
            or candidate.get("package_version") != package_version):
        raise RollbackManifestError("rollback manifest candidate identity drifted")
    rollback = manifest.get("rollback")
    if not isinstance(rollback, dict) or rollback.get("automatic_restore") is not False:
        raise RollbackManifestError("rollback manifest is not non-restoring")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise RollbackManifestError("rollback manifest has no file records")
    root = root.resolve()
    seen = set()
    for record in files:
        if not isinstance(record, dict):
            raise RollbackManifestError("malformed rollback file record")
        relative = record.get("path")
        digest = record.get("sha256")
        size = record.get("size_bytes")
        mode = record.get("mode")
        if (not isinstance(relative, str) or relative in seen
                or not isinstance(digest, str) or not _HEX_SHA256.fullmatch(digest)
                or type(size) is not int or size < 0
                or type(mode) is not int or mode < 0 or mode > 0o777):
            raise RollbackManifestError("malformed or duplicate rollback file record")
        seen.add(relative)
        path = _relative_file(root, relative)
        current = path.stat()
        if (current.st_size != size or current.st_mode & 0o777 != mode
                or _sha256(path) != digest):
            raise RollbackManifestError(f"rollback file drifted: {relative}")


def write_manifest(manifest: dict[str, object], destination: Path) -> None:
    """Write stable sorted JSON through a same-directory temporary file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    temporary.replace(destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    create = subparsers.add_parser("create")
    create.add_argument("destination", type=Path)
    create.add_argument("--root", type=Path, required=True)
    create.add_argument("--source-revision", required=True)
    create.add_argument("--package-version", required=True)
    create.add_argument("paths", nargs="+")
    verify = subparsers.add_parser("verify")
    verify.add_argument("manifest", type=Path)
    verify.add_argument("--root", type=Path, required=True)
    verify.add_argument("--source-revision", required=True)
    verify.add_argument("--package-version", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            write_manifest(
                create_manifest(
                    args.paths, root=args.root, source_revision=args.source_revision,
                    package_version=args.package_version,
                ),
                args.destination,
            )
        else:
            verify_manifest(
                json.loads(args.manifest.read_text(encoding="utf-8")), root=args.root,
                source_revision=args.source_revision, package_version=args.package_version,
            )
    except (OSError, json.JSONDecodeError, RollbackManifestError) as error:
        print(f"rollback manifest failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
