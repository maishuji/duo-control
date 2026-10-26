#!/usr/bin/env python3
"""Write a deterministic provenance manifest for reviewed package artifacts.

The manifest contains no build timestamp or host-specific temporary path. It is
an inspection and handoff record, not an installer and not an authorization to
replace the existing NumberPad driver.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib


UPSTREAM_NUMBERPAD_COMMIT = "0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2"
UPSTREAM_NUMBERPAD_SOURCE_SHA256 = (
    "c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f"
)
UPSTREAM_NUMBERPAD_LICENSE_SHA256 = (
    "8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643"
)
FEATURES = {
    "duo-control.deb": ["packaged-helper-paths"],
    "duo-control-gui.deb": [
        "gui",
        "packaged-gui-read-only",
        "packaged-helper-paths",
    ],
}

class ManifestError(ValueError):
    """Raised when candidate inputs cannot produce a trustworthy manifest."""


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of one regular file."""
    if not path.is_file():
        raise ManifestError(f"artifact is not a regular file: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(project_root: Path, *command: str) -> str:
    try:
        result = subprocess.run(
            list(command), cwd=project_root, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise ManifestError(f"failed to obtain candidate metadata: {' '.join(command)}") from error
    return result.stdout.strip()


def _require_clean_source(project_root: Path) -> None:
    status = _run(project_root, "git", "status", "--porcelain")
    if status:
        raise ManifestError("source tree must be clean before writing a candidate manifest")


def _rustc_version(project_root: Path) -> str:
    compiler = os.environ.get("RUSTC", "rustc")
    return _run(project_root, compiler, "--version")


def _artifact_record(path: Path) -> dict[str, object]:
    name = path.name
    features = FEATURES.get(name)
    if features is None:
        raise ManifestError(f"unsupported package artifact name: {name}")
    return {
        "features": features,
        "filename": name,
        "sha256": sha256_file(path),
        "size_bytes": path.stat().st_size,
    }


def build_manifest(
    artifacts: list[Path], *, project_root: Path, require_clean: bool = True,
) -> dict[str, object]:
    """Build a stable manifest from existing, explicitly named package files."""
    project_root = project_root.resolve()
    if require_clean:
        _require_clean_source(project_root)
    if not artifacts:
        raise ManifestError("at least one package artifact is required")
    resolved = [path.resolve() for path in artifacts]
    if len({path.name for path in resolved}) != len(resolved):
        raise ManifestError("package artifact names must be unique")
    cargo = tomllib.loads((project_root / "Cargo.toml").read_text(encoding="utf-8"))
    package = cargo.get("package")
    if not isinstance(package, dict) or not isinstance(package.get("name"), str):
        raise ManifestError("Cargo.toml has no package name")
    version = package.get("version")
    if not isinstance(version, str) or not version:
        raise ManifestError("Cargo.toml has no package version")
    source_files = {
        "root_mit_license": project_root / "LICENSE",
        "numberpad_gplv2_license": project_root / "integrations/numberpad/COPYING",
    }
    licenses = {
        name: {"filename": str(path.relative_to(project_root)), "sha256": sha256_file(path)}
        for name, path in source_files.items()
    }
    return {
        "manifest_format": 1,
        "package": {"name": package["name"], "version": version},
        "source": {
            "git_revision": _run(project_root, "git", "rev-parse", "HEAD"),
            "rustc": _rustc_version(project_root),
        },
        "artifacts": sorted(
            (_artifact_record(path) for path in resolved),
            key=lambda record: str(record["filename"]),
        ),
        "provenance": {
            "numberpad_upstream_commit": UPSTREAM_NUMBERPAD_COMMIT,
            "numberpad_source_sha256": UPSTREAM_NUMBERPAD_SOURCE_SHA256,
            "numberpad_license_sha256": UPSTREAM_NUMBERPAD_LICENSE_SHA256,
            "licenses": licenses,
            "candidate_status": "isolated-software-candidate; not hardware-accepted",
        },
        "safety": {
            "numberpad_writer_package": False,
            "replaces_existing_driver": False,
            "starts_or_enables_service": False,
            "changes_host_keymap_or_numlock": False,
        },
    }


def write_manifest(manifest: dict[str, object], destination: Path) -> None:
    """Atomically write sorted JSON without timestamps or temporary metadata."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    temporary.replace(destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("artifacts", type=Path, nargs="+")
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--allow-dirty", action="store_true",
        help="permit a dirty source tree for local inspection only",
    )
    args = parser.parse_args(argv)
    try:
        manifest = build_manifest(
            args.artifacts, project_root=args.project_root,
            require_clean=not args.allow_dirty,
        )
        write_manifest(manifest, args.destination)
    except (OSError, ManifestError, tomllib.TOMLDecodeError) as error:
        print(f"candidate manifest failed: {error}", file=sys.stderr)
        return 1
    print(args.destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
