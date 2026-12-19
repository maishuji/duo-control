# GTK development package for Debian

`duo-control-gui` is separate from the CLI and the [desktop alpha](../README.md#desktop-alpha). Neither Debian package depends on the other.

The inspection GUI reads NumberPad mode from an already running D-Bus service. The mode-change handler and the X11 Num Lock fallback are excluded from this build.

The package does not install a privileged helper, service unit, policy change, autostart entry or maintainer script.

## Build and inspect

Build on **Debian 12 amd64** with the project-supported Rust toolchain, Python 3,
GTK/libadwaita development libraries, and Debian packaging tools (`dpkg-dev`,
`dpkg`, and `binutils`). `desktop-file-validate` from `desktop-file-utils` is
useful for validating the desktop entry.

Cargo sources must already be cached: this builder runs offline, does not fetch
crates or install tools, and uses a fresh temporary target directory. Populate
the cache through normal development setup before building. `GUI_CARGO` selects
the rustup Cargo path as for the other GUI Make targets.

```sh
make gui-deb
dpkg-deb --info .private/debian-validation/duo-control-gui.deb
dpkg-deb --contents .private/debian-validation/duo-control-gui.deb
desktop-file-validate packaging/io.github.duo_control.DuoControl.desktop
```

The direct builder is `python3 packaging/build-gui-deb.py`; it accepts an optional
output-directory argument and honors `CARGO_BIN` and
`DUO_CONTROL_PACKAGE_VERSION` (default `0.1.0`). Build/staging require no root
privileges. Only a successful artifact replaces an existing output package;
failed builds clean up their temporary work without replacing the old artifact.

The compiler feature `packaged-gui-read-only` includes `gui` and
`packaged-helper-paths`. The builder requests exactly those three features with
no defaults, selects the exact Cargo JSON executable artifact, and validates
its complete native ELF header. Unsupported host architectures and non-native
binaries fail before dependency scanning/publication. The compile-time guard rejects the desktop alpha and individual writer features, including compiler-injected flags. The [GUI smoke test](gui-smoke-tests.md) checks both NumberPad states against a private D-Bus endpoint.

## Payload and dependencies

The package owns only:

- `/usr/bin/duo-control-gui`
- `/usr/share/applications/io.github.duo_control.DuoControl.desktop`
- `/usr/share/icons/hicolor/scalable/apps/io.github.duo_control.DuoControl.svg`
- Its README and license under `/usr/share/doc/duo-control-gui/`

The desktop entry is explicitly labeled **Read-only** and uses the existing GTK
application ID. The original SVG depicts two screens and contains no external
resources. Archive ownership is root/root with normal executable/data modes;
creating the archive does not require running the builder as root.

`dpkg-shlibdeps` computes the linked GTK, libadwaita, GLib and other runtime
library dependencies on the build system. The package additionally depends on
`libkf5screen-bin (>= 4:5.27.5-2)` because packaged display inventory pins
`/usr/bin/kscreen-doctor`, with no runtime `PATH` fallback. Neither the CLI nor an
external NumberPad driver is a mandatory package dependency. An absent user
service remains a status/availability condition, not a reason to install or
start a driver automatically.

## Automated checks

Pure tests cover artifact/feature selection, version/dependency metadata,
architecture mismatches, payload/asset rules, failure cleanup and bounded
artifact inspection. They do not invoke Cargo or install packages:

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

The optional real-artifact check requires installed Debian dpkg tools and runs
only when explicitly invoked:

```sh
python3 tests/gui_deb_package_smoke.py .private/debian-validation/duo-control-gui.deb
```

It strictly validates the control/payload archives before any lifecycle action,
then uses a fresh temporary dpkg root/database/log for unpack, a metadata-only
version upgrade, remove and purge. It never configures or installs on the host,
runs the GUI, or executes package scripts. Unexpected paths, links, scripts,
host dpkg hooks and oversized decompression output are rejected. Subprocesses
and collected output are bounded. Exit `77` means safe isolation was unavailable,
not success. An unrelated configuration sentinel and the original artifact must
remain unchanged.

### Installed runtime in disposable Debian/Xvfb

With Docker already available to an ordinary host user and the package built at
`.private/debian-validation/duo-control-gui.deb`, run:

```sh
make gui-installed-smoke
```

This opt-in test downloads a pinned official Debian image and Debian packages
inside a disposable container. It never installs host tools or mounts host
hardware, display/session sockets, the home directory, or the Docker socket.
Only the validated package snapshot and three test scripts are mounted read-only.
It uses resource limits, `no-new-privileges`, a reduced capability set, and a
`policy-rc.d` refusal before installation to prevent package-started services.
The test changes the container's KScreen helper to a fail-closed fixture wrapper;
the host helper and the package binary are not replaced.

The installed GUI runs as UID 1000 under authenticated Xvfb with private
session/accessibility buses and fake service/display data. It reuses the
[Refresh/evidence/Close checks](gui-smoke-tests.md), then discovers the actual
installed desktop entry with Gio, launches its installed executable and closes
that owned process through its accessible Close action. Installed payload hashes
must match the preflight archive. An immutable package snapshot prevents an
artifact replacement between inspection and installation.

The supervisor bounds runtime and output and cleans up only its exact,
label-verified container. A newly pulled image is removed only if untagged,
previously absent and unreferenced; preexisting images are preserved. No broad
prune or forced image deletion is used. Exit `77` means infrastructure unavailable
or an inconclusive timing check, not a pass. Docker must be trusted: container
isolation is not a virtual machine or a defense against a compromised daemon.

The GUI CI job runs the pure Python tests (including supervisor regressions) and
checks the read-only packaging feature with Rust 1.89. It does not invoke Docker,
publish a GUI artifact or install the package. The source-build
[GUI runtime smoke test](gui-smoke-tests.md) remains separately available.

## Acceptance recorded on 2026-10-21

The `0.1.0` native amd64 artifact passed unprivileged build, strict archive
inspection, extraction, native ELF/desktop/icon checks, and disposable-root
unpack, metadata-only upgrade, remove and purge. The upgrade reused the same
binary; it is not a newer-code upgrade test.

A fresh official Debian 12 container also passed actual dependency installation
and configuration, package removal, reinstall and purge. All five payload hashes
matched the acceptance artifact; no CLI package was pulled in, `ldd -r` found no
missing libraries or undefined symbols, and `dpkg --audit` was empty. Remove and
purge left the payload and package record absent. A no-service-start policy and
unrelated configuration sentinel were preserved inside the container.

The container received only a read-only package-file mount: no host devices,
D-Bus/display sockets, home directory, or Docker socket. It was non-privileged,
used `no-new-privileges`, and had memory/CPU/PID limits. The previously absent
image was acquired from the official repository at digest:

```text
debian@sha256:2c037a04925515fdd6ea85ea14a682d0e79931f5e9f5d07b6dbfc6ba12f9e858
```

The owned container and newly acquired image/tag were removed after testing;
no package was installed on the host. Network was used for the official image
and Debian repository downloads. This proves container dependency/configuration
and removal behavior, not a full VM, a newer-binary upgrade, hardware behavior
or production release readiness.

The installed-runtime harness subsequently passed against that same artifact
(SHA-256 `d55aeecbc61159e93bd588b7eb84f575b4c51e6f09dde8e7677ede27b76598a7`)
and binary (SHA-256
`81ad61e7c829c778c1754e6edd147dbb4b934c1700ca7883a9b22653ad9c590c`).
Refresh transitions, pending-query coalescing, evidence expansion/collapse and
normal Close passed under Xvfb. Gio discovered the installed desktop entry,
launched `/usr/bin/duo-control-gui`, and accessible Close exited that owned PID
normally. The repeated acceptance verified all five installed payload hashes;
cleanup removed only the owned container and newly pulled unreferenced image.

An earlier rerun failed with GTK `cannot open display`; a diagnostic run exposed
a missing root-owned `/tmp/.X11-unix` prerequisite. The harness now provisions
that directory before dropping privileges, checks authenticated X11 readiness,
and retains Xvfb stderr and non-secret connection diagnostics. The exact cause
of the earlier intermittent failure was not established; readiness failures
remain failures, never automatic GUI retries. The final run passed with empty
Xvfb stderr. D-Bus reported inotify resource warnings and AT-SPI reported a cache
warning, but all assertions completed. No host resource limit or setting was
changed. This is installed **container/Xvfb** evidence, not KDE session/menu,
full VM, Wayland, Orca, or physical-device acceptance.

Remaining distribution gates are full clean-VM desktop/session integration,
missing hardware/service behavior after installation, administrator-policy
preservation, and a real newer-binary upgrade. No QEMU/libvirt tools were
available in the inspected environment. Wayland and Orca remain separately
deferred. See the [roadmap](zephyrus-duo-plan.md#phase-6--package-and-release-a-narrow-honest-v01)
and [desktop ownership decision](architecture/decisions/0003-duo-desktop-capabilities.md).
