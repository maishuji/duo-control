# NumberPad candidate release policy

This document defines the release boundary for the read-only NumberPad candidate
bundle. It is a local packaging and handoff policy, not approval to replace the
installed driver or to publish a release.

## Release unit and compatibility contract

The release unit is one aligned bundle containing the default CLI package and
the read-only GUI package. Both packages must carry the same Cargo version and
source revision. The public compatibility contract is deliberately limited to:

- read-only CLI status and inventory behavior;
- read-only GUI observation behavior;
- Debian amd64 package metadata and owned payload paths; and
- the candidate manifest and bundle manifest formats.

The experimental NumberPad writer feature is not part of this release unit.
The bundle must not install, replace, restart, enable, or configure the existing
external driver. It must not mutate the host keymap, NumLock state, input
configuration, or service policy.

## Required artifacts

A candidate directory must contain:

```text
duo-control.deb
duo-control.manifest.json
duo-control-gui.deb
duo-control-gui.manifest.json
```

Create a deterministic bundle with:

```sh
python3 packaging/build_candidate_bundle.py \
  .private/debian-validation \
  .private/debian-validation/duo-control-candidate-VERSION.tar.gz
```

The builder verifies package hashes, sidecar identity, source revision, package
version and all-false safety fields. It refuses mixed revisions, mixed versions,
missing artifacts, unsafe sidecars and writer artifacts. The resulting archive
contains only the two read-only packages, their sidecars and
`candidate-manifest.json`; archive ownership and timestamps are fixed.

## Release gates

Run all gates on the exact committed source revision used by both package
manifests:

1. `PYTHONPATH=tests python3 -m unittest discover -s tests -p 'test_*.py'`
2. Build the CLI with `packaging/build-deb.sh` using Rust 1.89 or a compatible
   edition-2024 toolchain.
3. Build the GUI with `packaging/build-gui-deb.py` using the same toolchain.
4. Run `tests/cli_deb_package_smoke.py` as an ordinary user. It uses a private
   `dpkg` root and database and exercises unpack, metadata-only upgrade, remove
   and purge.
5. Run `tests/gui_deb_package_smoke.py` as an ordinary user. It performs the
   same lifecycle and checks the GUI payload and sidecar.
6. Build the deterministic candidate bundle and inspect its member list.
7. If a recovery snapshot is needed for a separately authorized trial, create
   and verify it with `packaging/rollback_manifest.py`. Verification must pass
   before any owner-selected recovery operation; the tool itself never restores
   files.

A successful package gate proves reproducible read-only packaging and disposable
lifecycle behavior. It does not prove hardware acceptance, service coexistence
on every distribution, GUI usability on every desktop, or Wayland support.

## Version and publication policy

The current package version remains `0.1.0` until a maintainer explicitly
chooses an initial release policy. No version bump, Git tag, hosted release,
package upload or external publication is implied by this candidate gate.
Publication would require a separate reviewed release decision, exact candidate
commit, curated release notes, and rebuilt artifacts from that commit.

The candidate is therefore **release-ready as an isolated read-only software
bundle**, but **not approved for production deployment or NumberPad writer
activation**. Hardware target acceptance and any installed-driver transition
remain separate decisions.
