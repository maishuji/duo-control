# Build the Debian CLI package

Use this workflow to inspect a development package without installing it. For the GTK application, see [desktop alpha installation](../README.md#desktop-alpha) or the [separate GTK package](gui-debian-package.md).

## Build and inspect

On Debian 12, use Rust 1.89 or newer, Python 3, Debian packaging tools and the KDE `kscreen-doctor` executable at `/usr/bin/kscreen-doctor`. Run from the repository root as a normal user:

```sh
packaging/build-deb.sh .private/debian-validation
dpkg-deb --info .private/debian-validation/duo-control.deb
dpkg-deb --contents .private/debian-validation/duo-control.deb
```

If `cargo` on your `PATH` is too old, set `CARGO_BIN` to the absolute path of a compatible Cargo executable. The builder writes `duo-control.deb` and `duo-control.manifest.json` into the output directory. Inspect the package metadata, dependencies and file list before considering installation. These commands do not install the package.

## Capability boundary

The default package uses `packaged-helper-paths` and pins the KScreen helper at build time. It does not include display writes. The separate `DUO_CONTROL_PACKAGE_DISPLAY_WRITES=1` development variant includes experimental timed display control and pins `/usr/bin/setsid` as well. Keep its artifacts in a different directory: both variants use the same package name. Neither is a published release.

See the [display helper decision](architecture/decisions/0002-display-helper-identity.md) for executable selection and the [hardware inventory](hardware-inventory.md) for the limits of the recorded tests.
