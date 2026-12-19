# ADR 0002: Display helper executable identity

- **Status:** Accepted; compile-time path policy implemented; Debian 12 read-only and writer-enabled package install/read-only invocation/removal passed; local and installed packaged-path writer each passed one narrow X11 trial; clean Debian 12 container install/upgrade/purge passed; full-VM policy and hardware matrix acceptance pending
- **Date:** 2026-10-14
- **Scope:** `kscreen-doctor` used by read-only display inventory and display control, plus `setsid` used by the experimental write path

## Desktop application update — 2026-12-19

`make build` and `make install` select `packaged-display-writes` in addition to `desktop-alpha`. They pin `/usr/bin/kscreen-doctor` and `/usr/bin/setsid` at build time. `make run` uses development lookup. These paths identify the intended helpers, not the physical panel or the current desktop session. Geometry, ownership and post-change checks remain separate requirements.

See [DA-04 and DA-08](../../prd/desktop-alpha.md#requirements-and-acceptance-criteria) and [ADR 0004](0004-desktop-ui-boundaries.md).

## Context

The current experimental display path relaunches the running `duo-control` image, but it still resolves `setsid` and `kscreen-doctor` through the inherited `PATH`. On the investigated Debian 12 host, the intended executables are:

- `/usr/bin/setsid`, owned by `util-linux` `2.38.1-5+deb12u3`;
- `/usr/bin/kscreen-doctor`, owned by `libkf5screen-bin` `4:5.27.5-2`.

An inherited search path is useful for fake-backed tests and development on different distributions. It is not a sufficient packaged identity policy for a process that can disable a display. A directory earlier in `PATH` could accidentally or deliberately substitute either executable. Pinning paths directly in all builds would avoid that substitution but would make non-Debian development and current CLI integration tests unnecessarily rigid.

This decision is a package-integrity and recovery-reliability control against executable-name substitution through `PATH`. It is not an authorization boundary against the same user, who can already invoke KScreen and may control loader or Qt plugin environment variables. A hostile launch environment would require a separate trusted-launcher and environment policy. Duo Control is not setuid and this ADR does not make it a sandbox.

Every KScreen invocation reachable in a packaged binary must use one policy: read-only `displays`, the public command's planning inventory, the watchdog parent's preflight, and the hidden worker's inventories and writes. Accepting a public CLI option, configuration key, or runtime environment variable for either helper would recreate caller-selected executable injection and is therefore out of scope.

## Options

1. **Keep inherited `PATH` resolution everywhere.** This preserves portability and existing tests but leaves executable identity controlled by process environment. It is rejected for packaged display writes.
2. **Hard-code Debian paths in every build.** This is simple but unnecessarily couples development, source builds, and fake-backed tests to one filesystem layout.
3. **Use package-time absolute paths for production and private injection for tests.** Packaging selects trusted absolute paths; production exposes no runtime override or fallback. Development can remain flexible while display writes are explicitly experimental.
4. **Bundle or replace both helpers.** Bundling KScreen tooling would duplicate desktop integration and complicate updates. Replacing `setsid` with a direct reviewed `setsid(2)` integration may be considered later, but it does not remove the need to identify `kscreen-doctor`.

## Decision

Select option 3.

Introduce a write-independent `packaged-helper-paths` Cargo feature for packaged read-only commands. It requires a build-time `kscreen-doctor` path. Introduce a separate `packaged-display-writes` feature that depends on both `packaged-helper-paths` and `experimental-display-writes` and additionally requires a build-time `setsid` path. Build tooling fails compilation when a required input is missing, empty, or non-absolute, then exposes validated values only as private compiled constants. The program never reads those build-input variable names at runtime. The default read-only Debian package can enable only `packaged-helper-paths`; a package that also enables display writes explicitly enables `packaged-display-writes`. An artifact built with only `experimental-display-writes` is a development artifact and is not eligible for packaging.

The initial Debian build inputs are:

- `setsid`: `/usr/bin/setsid`, supplied by `util-linux` `2.38.1-5+deb12u3` on the accepted image;
- `kscreen-doctor`: `/usr/bin/kscreen-doctor`, supplied by `libkf5screen-bin` `4:5.27.5-2` on the accepted image.

The private helper-policy value supplies these compiled paths to every call site. With `packaged-helper-paths`, read-only `displays` uses the compiled KScreen path without exposing display-write commands. With `packaged-display-writes`, public-command planning, parent preflight, worker preflight/readback/write/restore, and worker spawning use the same policy and compiled `setsid` path. Fake-backed integration tests confirm that both helper names shadowed earlier in runtime `PATH` do not replace the compiled paths. Production must not read helper paths from `PATH`, command-line options, configuration files, or runtime environment variables, and it must not fall back when an exact-path launch fails. A missing or non-executable helper is a runtime hard error. KScreen query/parse incompatibility must fail during read-only preflight; later command or readback incompatibility remains an operation failure handled by the watchdog protocol.

Package ownership and version are package-build or installed-image acceptance checks, not per-invocation runtime checks. The first accepted read-only Debian image is limited to the recorded `libkf5screen-bin` version; a write-enabled image is additionally limited to the recorded `util-linux` version. `dpkg-query -S` must confirm each required path's ownership and `dpkg-query -W` must record its version during acceptance. Accepting a later KScreen version requires rerunning read-only package checks and the relevant display acceptance gates; accepting a later `util-linux` version additionally requires rerunning write-path lifecycle checks. Runtime cryptographic pinning is not required because normal root-controlled package upgrades may replace the files. Duo Control must not install, replace, copy, chmod, or otherwise repair these system executables.

Source and development builds may continue resolving helpers through `PATH` only while display writes remain non-default, explicitly experimental, and excluded from release packages. Unit tests may construct the private helper-policy value with explicit fake paths. Integration tests for each packaged feature must compile a separate artifact with absolute fixture paths through the same build-time contract used by packaging; they must not rely on a test-only runtime override or a production-visible test feature.

## Consequences and release gates

- The source/development default still uses inherited-`PATH` resolution. Both packaged features implement the accepted compiled-path policy, and CI checks their build-time inputs and shadow-`PATH` behavior. The read-only Debian 12 package was installed temporarily and its help and inventory commands succeeded. A local release binary built with the packaged writer feature and absolute helper paths passed one owner-observed three-second X11 display restore trial. The writer-enabled `.deb` has been built, inspected, simulated, extracted, and unpacked in a private fake-root, then temporarily installed on the target. Installed help and read-only inventory passed; removal was confirmed. The owner-authorized installed-package worker trial disabled `DisplayPort-0` for three seconds; the owner saw it turn off and return, watchdog status was successful, and post-test readback matched baseline. This is limited to the exact X11 session. A clean Debian 12 Docker container passed install/upgrade/purge and installed helper ownership/version were verified; a full VM with policy-preservation/missing-hardware checks, broader session acceptance, and other hardware/session cases remain pending.
- Packaged read-only artifacts use `packaged-helper-paths`; write-enabled packaged artifacts use `packaged-display-writes`. Keep development and test injection structurally separate from packaged paths.
- CI proves that each packaged feature fails to build with its required path missing, empty, or relative. Packaged artifacts ignore shadow executables in runtime `PATH`; tests cover read-only `displays` and, when writes are enabled, planning, parent, worker, and `setsid`, with exact fake-backed restoration.
- CLI/help review must prove there is no helper-path option. Source review or a focused test must prove the packaged binary performs no runtime read of the build-input variable names.
- Debian packaging must enable `packaged-helper-paths` and declare `libkf5screen-bin` before shipping `displays`. A package enabling display writes must additionally enable `packaged-display-writes` and declare `util-linux`. Each package acceptance records path ownership and exact accepted versions. Other distributions need their own package-time absolute paths and acceptance evidence; this ADR does not claim cross-distribution path compatibility.
- Replacing the external `setsid` process with a reviewed direct session-creation implementation is compatible with this decision and would remove one helper identity. It is optional unless packaging or lifecycle validation shows the external helper is unsuitable.
- This policy addresses executable substitution through inherited `PATH`. It does not solve KScreen's lack of compare-and-set, hostile loader/plugin environments, authorization, desktop-session loss, helper compromise by a privileged actor, or hardware recovery after process or power failure.
