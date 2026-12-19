# Duo Control for ASUS Duo laptops on Linux

**Desktop alpha checkpoint (2026-12-19):** See the [product requirements](prd/desktop-alpha.md), [GUI module boundaries](architecture/decisions/0004-desktop-ui-boundaries.md) and [build profiles](../README.md#overview) for the current X11 scope. Wayland is postponed indefinitely. The earlier milestones below preserve the original sequence and evidence, not the current desktop feature list.

Status: living plan (begun 2026-10-06). The default build
remains read-only and provides fixture-backed LED, touchpad, and KScreen output
inventory. The non-default `experimental-writes` feature exposes guarded
keyboard-brightness commands through the fake-tested core and isolated-bus-tested
`asusd` adapter. The separate non-default `experimental-display-writes` feature
exposes a guarded timed output disable whose hidden detached worker runs through
the same `duo-control` executable. One approved repeated keyboard-brightness
trial and one three-second lower-display disable/restore have been owner-confirmed
on the exact GX650RX under X11. A separately authorized three-second X11 trial has now exercised the current
self-hosted worker on the exact GX650RX: the owner saw the lower panel turn off
and return, the watchdog reported successful restoration, and immediate KScreen
readback matched the pre-test layout. This remains narrow evidence, not general
model, session, or release support. The Debian 12 read-only `.deb` passed temporary install, read-only invocation, and removal on the target. An opt-in writer-enabled `.deb` has been built, inspected, simulated, unpacked and version-upgraded/removed in a private fake-root, then temporarily installed on the target; installed help and read-only inventory passed and removal was confirmed. The installed writer-enabled package has now passed one separately authorized three-second X11 disable/restore trial on the exact target. A clean Debian 12 container also passed install/upgrade/purge; full clean-VM validation, broader hardware acceptance, and release readiness remain open. An opt-in GTK4/libadwaita GUI now has a separate read-only Debian development package; native build, disposable-root lifecycle and clean-container dependency/install/purge checks passed. Installed GUI/VM acceptance and production release remain open. The former `lsblk` practice lookup has been retired.

## 1. Product direction and initial scope

The long-term goal is **one native desktop application** for ASUS Duo laptops,
with model-specific controls for keyboard backlighting, NumberPad behavior, and
Duo secondary screens; the CLI remains a separately usable companion. One GUI
must not imply one hardware backend or one privilege level. Zephyrus Duo and
Zenbook Duo are distinct hardware targets: do not infer support for one from
evidence about the other, and maintain a separate
validation record for every supported model and control surface in the
[model and hardware-surface matrix](support-matrix.md).

The default build and packaged product remain deliberately read-only:

- Inventory candidate keyboard LEDs and report their available evidence.
- Inventory touchpad-name candidates and HID metadata without input-event monitoring or NumberPad controls.
- Show status only when candidate selection is unambiguous, while marking
  identity unverified.
- Keep all writes out of the default build. Separate development features expose
  guarded keyboard and display commands; every new hardware trial requires
  explicit approval and must preserve read-only operation when compatibility
  checks fail.

Begin discovery with the owner's confirmed Zephyrus Duo GX650RX on Debian 12
amd64; see the [read-only Phase 0 inventory](hardware-inventory.md). This is not
a claim of validated write support. Zenbook Duo, other Zephyrus models, and
Debian 13 are separate validation targets.

**Outside the default read-only build:** feature-gated keyboard and display
writes, NumberPad state or controls, RGB colors/effects, per-key lighting,
boot/sleep lighting policy, automatic startup/resume reapplication, idle
timeouts, fan profiles, battery limits, and firmware changes. The experimental
keyboard and display paths remain separate prototypes; do not combine these
hardware surfaces into one assumed backend.

## 2. What this repository currently contains

- [`Cargo.toml`](../Cargo.toml): one Rust 2024 package named `duo-control`,
  with `clap` derive, `serde_json`, and `zbus` dependencies.
- [`src/main.rs`](../src/main.rs): `devices` provides read-only candidate
  inventory in text or JSON, including USB vendor/product and interface
  class/subclass/protocol when available, with an injectable sysfs root for
  fixtures. This remains observational evidence, not internal-device identity.
  The `status` command reports evidence only when exactly one candidate exists and
  marks its identity unverified; it refuses zero or multiple candidates. The
  default CLI and default library expose no keyboard writer. The non-default
  `experimental-writes` feature adds guarded `brightness set`, `off`, and `on`;
  these require `--experimental-write`,
  emit stable text/JSON outcomes and exit categories, and accept no sysfs-root
  override. `displays` performs a read-only KScreen JSON query; it does not select
  or identify the Duo panel. The separate `experimental-display-writes` feature
  adds `display-disable`, which requires explicit opt-in and internally relaunches
  the same executable as a hidden restoration worker. The `touchpads` command
  separately inventories input-class name/HID metadata without selecting a device or inferring NumberPad
  state. The former practice `--device` `lsblk` lookup and its subprocess wrapper
  have been removed.
- [`src/backlight.rs`](../src/backlight.rs): validated native brightness ranges,
  levels, and pure on/off target calculations.
- [`src/backlight/service.rs`](../src/backlight/service.rs): fake-tested
  `BacklightBackend` contract and set/on/off/status operations. Backend acceptance
  is not proof of visible illumination.
- [`src/backlight/asusd.rs`](../src/backlight/asusd.rs): a GX650RX-restricted Aura
  D-Bus adapter derives the object path from the selected LED's ASUS USB parent,
  validates contiguous advertised levels, bounds D-Bus calls, disables cached
  properties, and checks pre/post trigger and brightness observations. Fake and
  disposable-bus tests cover denial, mismatch, service loss, timeouts, and other
  failures. One separately approved CLI trial containing two level-1 decreases
  and restorations was visibly confirmed on the exact GX650RX; the owner later
  reported visible `0..=3` behavior through the experimental GUI. Readback
  details for the GUI report and lifecycle/coexistence remain unvalidated, and
  the trigger check/set sequence remains non-atomic.
- [`src/display.rs`](../src/display.rs): read-only KScreen JSON parsing and
  connected/enabled/primary output, priority, current mode ID and dimensions,
  position, scale, rotation, replication source, and preferred-mode policy
  observations. Primary status follows KScreen's enabled-plus-priority-1 rule;
  mode IDs are session-specific. Its pure disable planner refuses absent,
  ambiguous, disconnected, disabled, primary, last-active, or mode-less outputs
  and captures a restore point; it never changes output configuration or infers
  the physical Duo panel.
- [`src/display/watchdog.rs`](../src/display/watchdog.rs): behind the separate
  `experimental-display-writes` feature, implements parent orchestration and the
  hidden same-executable restoration worker. It relaunches the running executable
  through util-linux `setsid --wait`, exchanges bounded versioned frames correlated
  by a per-operation nonce, and transfers mutation ownership only after `ARM`.
  The worker performs final preflight, disable, disabled readback, delay, restore,
  and final verification of Duo Control's parsed KScreen fields. KScreen calls and
  the post-terminal worker exit are bounded. Armed workers are preserved after
  parent-side failure and asynchronously reaped while the parent remains alive;
  abrupt parent-process death recovery is separately fake-tested. Fake tests cover
  protocol mismatch, parent termination, stale layouts, reporting failures,
  command/readback failures, bounded exit, and already-restored state. One earlier
  owner-approved GX650RX X11 trial visibly restored the lower display after
  three seconds; the current self-hosted worker has since passed separately
  authorized local-binary and installed-package three-second X11 trials on the
  same target. Wayland and other configurations remain unvalidated.
- [`src/backlight/sysfs.rs`](../src/backlight/sysfs.rs): read-only candidate-name
  enumeration and per-candidate level, trigger, and parent-driver observations.
  An inventory preserves independent failures but does not verify device
  identity or authorize writes. The CLI's read-only `status` refuses ambiguous
  candidate sets and reports identity as unverified when exactly one exists.
  Tests in [`tests/`](../tests) use fakes and fixtures, never live `/sys` writes.
- [`src/input.rs`](../src/input.rs): read-only `inputN` name/HID inventory with
  candidate-local metadata errors and explicit unreadable-name entries. Fixture
  tests cover malformed/missing metadata, multiple candidates, and privacy limits;
  CLI tests also cover deterministic text/JSON behavior and contextual root errors.
- [`README.md`](../README.md): current development quickstart and maturity
  limits. [Current CI](../.github/workflows/main.yml) runs formatting and the
  four-feature Clippy matrix on stable Rust, then the four-feature locked test
  matrix on stable and Rust 1.89. It does not validate Debian or hardware.
- [License](../LICENSE): MIT with the original template attribution. Preserve
  required notices when updating project branding.

Reuse the repository, Git history, Cargo scaffold, and CLI parsing experience.
Do not reuse the retired `lsblk` subprocess wrapper as a keyboard-control
abstraction.

Local validation uses the owner's rustup Cargo explicitly because Debian's
older system toolchain cannot parse edition 2024. Rust 1.89 is the declared and
tested minimum for the locked dependencies. Locked tests pass for default,
keyboard-write, display-write, and combined features on Rust 1.89; Rust 1.90
formatting and all-target Clippy with warnings denied pass for the same feature
matrix. These checks do not validate Debian packaging, GUI behavior, or physical
hardware; see the [development commands](../README.md#development--testing).

## 3. Recommended technical direction

| Decision | Recommendation | Reason / gate |
| --- | --- | --- |
| Language | Rust for core, CLI, GUI, and any small helper | Reuse skills and types; keep error handling explicit. |
| Structure | Start with one library and separate CLI/GUI binaries | Avoid a premature multi-crate workspace; split only for an actual boundary. |
| GUI | GTK4 + libadwaita through Rust bindings | Native, accessible Linux controls; validate bindings against target Debian libraries. |
| CLI | Keep `clap` derive | Existing dependency and a good fit for subcommands. |
| Serialization | Typed data with `serde` + existing `serde_json` | Stable machine-readable status; add `serde` explicitly when derive is needed. |
| Hardware | Linux LED-class ABI for discovery; existing compatible `asusd` as the only v0.1 write path | The installed path is hardware-validated on the target; keep kernel/vendor transport ownership in `asusd` and add no direct-sysfs fallback. |
| Keyboard permissions (v0.1) | Accept the pre-existing `asusd` system-bus policy as an explicit target-host prerequisite | Duo Control will neither broaden that policy nor install a keyboard helper for v0.1; absence or incompatibility leaves keyboard control unavailable and read-only status intact. |
| Secondary display | Keep separate from keyboard control; use KDE's `kscreen-doctor` behind its own experimental feature | Read-only inventory and the current worker protocol are fake-tested. The current worker also passed one owner-observed three-second GX650RX X11 disable/restore trial using a locally built writer-enabled release binary with pinned helper paths. Debian 12 read-only package installation/inventory passed separately. The write-enabled `.deb` was built, fake-root validated, temporarily installed for read-only help/inventory, and removed. It then passed one separately authorized three-second `DisplayPort-0` X11 trial: the owner saw the lower panel turn off and return, the watchdog reported success, and post-test readback matched baseline. A clean Debian 12 container passed package install/upgrade/purge; a full clean-VM test, Wayland, other layouts/models, and release enablement remain open. |
| Packaging | Debian CLI package plus an optional GUI package; read-only `.deb` validation exists, release packaging remains gated | Headless use must not pull the desktop stack, and packaging must not modify `asusd` or system authorization policy. Read-only package installation and invocation passed on the target host; the writer-enabled artifact passed temporary target install/remove using read-only commands, while a full clean-VM test, broader hardware acceptance, and production acceptance remain open; the Debian 12 container passed install/upgrade/purge. |
| Multi-model GUI | One unprivileged capability-driven desktop, with an exact-model and per-surface adapter | Reuse the GUI and typed state while keeping keyboard, KScreen, ScreenPad and NumberPad ownership distinct. Add other models only after their own validation. See [desktop capability decision](architecture/decisions/0003-duo-desktop-capabilities.md) and Phase 5A. |
| Future privilege | Existing authorized interfaces first; Polkit only if a separately validated capability needs a narrow privileged service | Polkit authorizes a request; it does not implement the hardware writer or its recovery. No generic root daemon, root GUI, default helper, or policy installation is selected. |

GTK4/libadwaita is the selected direction for the native Rust desktop GUI.
The target Debian 12 installation has GTK 4.8.3 and libadwaita 1.2.2
headers/runtimes; the optional Rust libadwaita 0.5.3 dependency builds with
Rust 1.89 against those libraries. The recorded KDE/X11 session has a narrow
build/launch and single-window reactivation check; Wayland and detailed
accessibility remain separate validations. No webview, browser UI, or root-run
GUI is used.

The `gui` feature and `required-features`-gated `duo-control-gui` binary isolate
the desktop dependencies from the default CLI and tests. A separate read-only
GUI development package is implemented; installed desktop/VM acceptance remains
a release gate. The unchanged CLI-only Debian artifact must continue to build
without GTK development or runtime libraries.

### Secondary-display control recommendation

Keep the display path separate from the keyboard `asusd` writer. For a KDE prototype, prefer the documented `kscreen-doctor` front end over calling `xrandr` directly: on the target, package `kscreen` is version `4:5.27.5-2`; its help exposes read-only JSON/output queries and says a multi-output configuration is applied atomically. Its runtime lists both XRandR and KWayland backend plugins. Separate owner-observed X11 XRandR and KScreen CLI tests confirmed that `DisplayPort-0` is the lower Duo panel and that each tested three-second off/restore returned the prior X11 layout. The KScreen trial used a discovered output/mode identifier, restored the original mode and position, and was verified by KScreen and XRandR readbacks. Those manual operations established the mapping but did not validate the Duo Control writer. A later separately authorized Duo Control trial narrowly validated the corrected timed disable/restore path on the same X11 session; plugin presence is still not Wayland validation.

Keep this as a KDE-specific candidate, not a generic Linux display API. Start with read-only display inventory. Never hard-code KScreen's numeric output or mode IDs; rediscover the layout on every operation and fail closed if the requested connector is absent or ambiguous. The feature-gated `display-disable` prototype snapshots mode and position, refuses primary or last-active outputs, and requires an explicit opt-in. Keep display writes separate from keyboard brightness and out of the default build. Do not call the KScreen D-Bus `setConfig` method directly until its configuration contract is independently reviewed.

A timed disable spans two separate KScreen configuration changes; `kscreen-doctor` provides no automatic rollback if its caller exits after disabling the output. The parent now performs an initial preflight, relaunches the running `duo-control` executable as a detached `setsid --wait` worker, and validates a bounded versioned `READY` frame with a per-operation nonce. `ARM` transfers responsibility: after accepting it, the worker performs the final preflight, emits `ARMED`, disables the target, verifies the disabled readback, emits `DISABLED`, waits the requested delay, restores, verifies the parsed KScreen fields, and emits `RESTORED` or a typed `ERROR`. Reporting-channel failure after mutation does not cancel recovery. Parent-side phase waits and post-terminal worker exit are bounded; a preserved armed worker is reaped without being killed prematurely.

The worker restores only when the connector is still connected and disabled, the parsed fields for all other outputs match the pre-disable snapshot, and the target's scale, rotation, replication source, and preferred-mode policy have not drifted. If an external actor already re-enabled the target, success requires all parsed fields to match the original snapshot; otherwise the worker reports external intervention and does not overwrite it. KScreen may clear the disabled target's mode and reset its position, so restoration reapplies the saved mode and position. The comparison includes connection/enabled/primary state, priority, current mode, position, scale, rotation, replication source, and preferred-mode policy. It still does not cover unmodeled properties such as clones, preferred-mode lists, output IDs/type, physical size, overscan, variable-refresh policy, RGB range, or screen-level metadata. Fake-backed tests cover restore success/failure, stale state, protocol mismatch, malformed or oversized frames, reporting failure, already-restored state, parsed-field mismatch, parent termination, and worker hangs. These tests do not validate a real KScreen write, session behavior, or physical panel recovery.

### KScreen transaction-boundary investigation

A read-only review of the exact Debian Bookworm `libkscreen` source package `4:5.27.5-2` and the live backend interface found no caller-visible generation, revision, timestamp, lease, ownership token, or compare-and-set field in the serialized configuration or backend API. The D-Bus backend exposes only `getConfig()`, `setConfig(a{sv})`, `configChanged(a{sv})`, and `getEdid(i)`. [`SetConfigOperation`](https://sources.debian.org/src/libkscreen/4%3A5.27.5-2/src/setconfigoperation.cpp/) serializes the caller's configuration and submits it through D-Bus; the [backend D-Bus wrapper](https://sources.debian.org/src/libkscreen/4%3A5.27.5-2/src/backendlauncher/backenddbuswrapper.cpp/) uses the [configuration serializer](https://sources.debian.org/src/libkscreen/4%3A5.27.5-2/src/configserializer.cpp/) to deserialize that map and calls the backend without comparing a caller-observed generation. Backend-internal XRandR timestamps are not serialized or accepted as a `setConfig` precondition.

`connectedOutputsHash()` in [`Config`](https://sources.debian.org/src/libkscreen/4%3A5.27.5-2/src/config.cpp/) identifies the connected-output topology; it is not a revision of modes, positions, scale, rotation, replication, policy, or other layout state. One `kscreen-doctor` invocation groups its requested settings into one configuration submission, but the reviewed backend does not provide transactional rollback if part of its sequential application fails. The single submission also cannot combine the earlier disable and later restore into one transaction. Consequently, parsed-field drift detection narrows unsafe restores but cannot close the time-of-check/time-of-use window. This is a confirmed client-API limitation and remains a release blocker rather than an implementation task with a hidden KScreen primitive.

### Display-control status

Duo Control includes a non-default `experimental-display-writes` build feature with an explicit `display-disable` command and no public worker-path option. The same `duo-control` executable exposes a hidden internal worker mode; the command form and prerequisites are in the README. Each real display trial requires separate, explicit approval for its target and duration. In one earlier owner-approved trial on the GX650RX X11 session, the owner saw the lower `DisplayPort-0` display return after three seconds; final KScreen readback confirmed mode `103` and position `0,2400`, with `eDP` still primary. The first attempt exposed that KScreen clears a disabled output's current mode and position; the watchdog was corrected to restore from its saved snapshot and refuse if other parsed output fields change, then the single successful trial confirmed that predecessor implementation. The same-executable launcher and worker-owned transaction were introduced afterward, then exercised in one separately authorized three-second X11 trial using a locally built release binary with `packaged-display-writes` and absolute Debian helper paths. The owner saw the lower panel turn off and return; the watchdog reported success and immediate KScreen readback matched the original mode, position, and primary output. This validates only that operation on this GX650RX session. The Debian 12 read-only `.deb` was separately installed temporarily and passed installed help/inventory checks; it does not include display writes. The writer-enabled `.deb` passed archive checks, simulation, private fake-root unpack, and temporary target install/remove. Installed help and inventory were read-only; a separate, explicitly authorized installed-package operation disabled `DisplayPort-0` for three seconds, which the owner saw return, and post-test readback matched baseline. A clean Debian 12 container passed package installation, upgrade from `0.1.0` to `0.1.1`, and purge. This single exact-host result does not close full clean-VM validation, TOCTOU, Wayland, other layouts, or lifecycle failure modes.

Removing the caller-selected worker path closes the arbitrary recovery-executable problem, but does not make KScreen transactional. Separate preflight and write operations still have a TOCTOU window with no compare-and-set, generation, or ownership lock. Source/development builds resolve `setsid` and `kscreen-doctor` through inherited `PATH`; packaged builds use the compiled absolute paths described below. Layout equality covers only parsed KScreen fields. The accepted [display helper identity decision](architecture/decisions/0002-display-helper-identity.md) is implemented in code: `packaged-helper-paths` pins read-only inventory to an absolute compile-time KScreen path, and `packaged-display-writes` additionally pins `setsid` and applies the same KScreen path to planning, parent preflight, worker operations, and spawn. Fake-backed packaged artifacts test shadowed-`PATH` resistance. The owner temporarily installed both Debian 12 artifacts. The read-only package and writer-enabled package each passed installed `--help` and `displays`; both were removed and follow-up checks confirmed the package and `/usr/bin/duo-control` were absent. The installed writer-enabled package also passed one owner-observed three-second X11 display trial with successful watchdog status and matching post-test readback. A clean Debian 12 container passed install/upgrade/purge (0.1.0 to 0.1.1); it is not a full VM test. The hardware result remains limited to the exact GX650RX session. Full clean-VM behavior, Wayland, and other layouts remain unvalidated. KScreen TOCTOU, suspend/resume, session loss, and unmodeled properties remain release risks. Continue testing layout changes, process termination, reporting failures, and restore failures with fakes or a disposable session.

## 4. Hardware facts and assumptions to verify

The Linux LED ABI exposes devices under `/sys/class/leds/`. A keyboard candidate
may be named `asus::kbd_backlight`, but discovery must inspect function and
parent/driver metadata rather than blindly writing one hard-coded path.

- Read `brightness` and `max_brightness`; `0` is off. Never assume the range is
  `0..255`, or even `0..3`. Some devices expose only off/on.
- In Linux 6.12, both `asus-wmi` and `hid-asus` can expose ASUS keyboard LEDs.
  The sysfs interface does not prove which transport is active. Let the kernel
  choose the driver; do not implement vendor packets as an automatic fallback.
- An optional `trigger` can own illumination. In the inspected kernel, an
  accepted brightness-`0` write removes the selected trigger. The MVP should
  refuse writes while a non-`none` trigger is active and explain why; trigger
  takeover is a separate, consented feature.
- Optional `brightness_hw_changed` may support notifications, but is not a
  universally present or definitive current-state property. Fall back to bounded
  refresh/polling where needed.
- A successful write or readback does not prove the keys visibly changed.
  Hardware acceptance requires an owner's observation.
- Hotkeys, firmware, and another daemon may change brightness. Refresh observed
  state rather than continuously forcing an application preference.
- `/sys/class/backlight` is for displays, not the keyboard. Do not touch it.

`asusctl` is a CLI around `asusd`, with additional controls beyond this project.
The installed CLI reports v6.1.12, whose pinned upstream source documents
`xyz.ljones.Aura.Brightness`; the newer `dd9fb7c` research snapshot is v6.5.0,
not the installed version. Treat D-Bus paths and APIs as version-specific. The
v6.1.12 source routes its setter through the daemon's keyboard LED sysfs
controller, and upstream labels Debian unsupported. Neither source nor local
D-Bus introspection establishes Debian support, narrow authorization, or visible
hardware behavior on the owner's model; see the
[dated hardware evidence](hardware-inventory.md#asus-daemon-d-bus-inspection).

**Backend decision for v0.1:** retain the kernel LED ABI for read-only discovery
and select the already-installed compatible `asusd` D-Bus interface as the sole
possible write path on the validated GX650RX. Do not shell out to `asusctl`, write
sysfs directly, add a privileged helper, or fall back to another writer after any
D-Bus failure or denial. Duo Control must not install, start, restart, reconfigure,
or broaden access to `asusd`. If the daemon, API, device identity, or safety checks
do not match, write commands fail closed while read-only inventory remains usable.

This decision accepts the target machine's existing broad `asusd` system-bus
policy as an environmental prerequisite; Duo Control's adapter exposes only
brightness operations and does not pretend its narrow Rust trait narrows D-Bus
permissions. A helper is explicitly deferred, not a fallback: reconsider it only
if `asusd` is abandoned as owner and a separate design can also restrict direct
sysfs writes. Supporting two production writers is out of scope for v0.1.

The inspected `asusd` setter does not check triggers. An adapter must recheck
trigger state immediately before calling it and document that server-side
limitation. Do not accept configurations where concurrent trigger changes make
the MVP refusal policy unenforceable; backend compatibility includes this safety
assessment, not just the presence of a brightness property.

## 5. Architecture and observable behavior

The following diagram is specifically the **keyboard writer** decision. It does
not route KScreen, ScreenPad backlight, or NumberPad through the keyboard backend;
see the [GUI capability architecture decision](architecture/decisions/0003-duo-desktop-capabilities.md)
for the wider desktop product.

```mermaid
flowchart TB
    cli[CLI]
    gui[GTK4 and libadwaita GUI]
    core[Shared backlight service and typed errors]
    contract[Backend interface]
    fake[Fake backend for tests]
    service[Selected authorized system service]
    existing[Compatible existing asusd]
    helper[Narrow D-Bus and polkit helper]
    led[Linux keyboard LED ABI]
    driver[Kernel ASUS driver]
    keyboard[Internal keyboard]

    cli --> core
    gui --> core
    core --> contract
    contract --> fake
    contract --> service
    service --> existing
    service --> helper
    existing --> led
    helper --> led
    led --> driver
    driver --> keyboard
```

The diagram shows the long-term alternatives considered. The v0.1 decision
selects only the existing compatible `asusd` route; the helper branch is rejected
for this release and is not a fallback. Use a read-only sysfs adapter for discovery/
status and a fake adapter for normal development tests. Frontends must not write
sysfs directly.

The current module boundaries separate the fake-tested brightness core, the
exact-target Aura adapter, read-only sysfs discovery, and KScreen display
inventory. The display writer is a separate, feature-gated prototype with one
narrow GX650RX X11 validation; broader acceptance remains open:

- `backlight/types`: device IDs, capabilities, state, bounded brightness.
- `backlight/backend`: discovery, read, and authorized write contract.
- `backlight/service`: fake-tested set/on/off/status operations over a small
  backend trait validate ranges and observed readback. The exact-target adapter
  supplies device selection; remaining hardware acceptance is tracked in Phase 3.
- `backlight/sysfs`: fixture-tested read-only inventory retains each plausible
  LED name, native level, trigger, and resolved parent-driver result independently.
  Full device identity, selection, trigger-coexistence policy, and production
  access remain future work.
- `backlight/fake`: deterministic scenarios without a real laptop.
- `backlight/asusd`: the selected exact-GX650RX Aura adapter; compatibility,
  pre/post trigger checks, readback, and bounded D-Bus calls are implemented and
  covered by fakes/disposable-bus tests. One trial containing two level-1
  decreases and restorations was owner-confirmed on hardware; broader acceptance remains gated by Phase 3.
- `display`: read-only KScreen inventory plus a separate, feature-gated timed-disable prototype; the current worker is fake-tested and has narrow owner-confirmed local-binary and installed-package X11 trials. Other session types remain unvalidated.

Keep domain logic independent of GTK, CLI parsing, concrete D-Bus proxies, and
absolute sysfs paths. Use a controlled fixture root for sysfs tests, not the
host's `/sys`. Represent unsupported hardware, ambiguous devices, bad levels,
active triggers, permission denial, device removal, and service failure as
explicit errors. Do not hide failures behind `{}`, empty strings, or panics.

### CLI contract proposal

```text
duo-control devices --json
duo-control status --json
duo-control touchpads --json
duo-control displays --json
duo-control brightness set 2 --experimental-write # experimental-writes feature only
duo-control display-disable --output <connector> --after-seconds 3 --experimental-display-write # experimental-display-writes only
```

`devices` and `status` are read-only keyboard LED inventory commands. They accept
`--sysfs-root <path>` for fixture testing, defaulting to `/sys/class/leds`; status
refuses zero or multiple candidates and explicitly leaves identity unverified.
`touchpads` reads input-class names and HID metadata under `/sys/class/input`,
without selecting a device or inferring NumberPad state.

`displays` invokes only `kscreen-doctor --json` and reports connector names,
connection/enabled/primary observations, current modes with session-specific
mode IDs, and layout positions. It selects
no output and makes no physical-panel identity claim. It requires a working KDE
KScreen session; missing helpers or malformed/failed output are errors. The
owner-confirmed `DisplayPort-0` mapping applies only to the recorded GX650RX X11
session. `brightness set`, `off`, and `on` exist only in the non-default
`experimental-writes` build and require `--experimental-write`; hardware writes
remain narrowly validated and are not release-ready. `display-disable` exists
only in the non-default `experimental-display-writes` build, requires the
explicit `--experimental-display-write` flag, and limits the temporary disable
to 1–60 seconds. It relaunches the same executable in a hidden worker mode and
accepts no caller-selected recovery program. The current architecture has
fake-backed coverage and narrow owner-confirmed current-worker GX650RX X11
trials from both a local binary and a temporary installed package. Never use
it on hardware without approval for that specific trial.

Use native integer levels and report the range. Do not pretend a four-level
keyboard has continuous 0–100% control.

For the MVP, define `off` as level `0`; define `on` as leaving an existing
nonzero level unchanged, or choosing the device maximum when currently off.
This is a simple, documented default, not a promise to restore a historical
level. Remembering the last level across invocations can be a later feature
with validated, atomic user-local state and a migration policy. The pure `BrightnessRange` target calculation and fake-backed service implement
these on/off defaults and read-only status. The feature-gated CLI calls them
through `AsusdBackend`; only level-1 decrease/restoration has been hardware-tested,
while `off` and `on` remain unvalidated on hardware.

The `devices --json` inventory distinguishes successful, missing, and failed
driver/level/trigger observations; root-level read errors go to `stderr` with a
failure exit. `status --json` returns the sole candidate's evidence with
`identity: unverified`, and fails with a `stderr` diagnostic for no candidates,
ambiguity, or root errors. Keyboard control has stable text/JSON outcomes and exit categories. The display
prototype currently reports text diagnostics and process status; define any
machine-readable display-control contract before treating it as a stable public
interface.

### GUI contract proposal (read-only first)

The first window is an observation dashboard, not a hardware controller. Show
keyboard LED candidates and their independent evidence, the sole-candidate
status only when unambiguous (identity remains unverified), touchpad-name/HID
observations (NumberPad state unverified), and KDE display outputs (no automatic
physical Duo-panel selection). Provide a manual Refresh action and separate
loading, empty, ambiguous, unavailable, and actionable error states for each
surface. A missing KScreen session must not blank otherwise available data.
Do not imply that touchpad metadata enables or toggles NumberPad.

Call reusable typed read-only library APIs shared with the CLI; extract any
CLI-owned formatting/orchestration into library-side queries as needed. Do not
shell out to `duo-control`, duplicate discovery parsers in widgets, or turn a
failed status query into a guessed device. Run sysfs and KScreen I/O off the GTK
main thread; marshal results back to it, distinguish concurrent surfaces, and
ignore superseded refresh results (e.g. generation tokens). Only live readback
counts as observed state. No background polling is required for the MVP:
refresh after activation and on demand; reconsider polling only if tested for
external changes, cancellation, lifecycle, and resource use.

Use accessible labels/status messages, keyboard navigation and focus, adequate
contrast, and legible dense output on the target KDE/X11 desktop. The first
**read-only MVP** has no write controls. After its own safety gates, the next
X11-specific GUI milestone should offer a lower-display on/off control and,
only if a separate backend is verified, a lower-display brightness slider.
These are distinct from keyboard brightness and NumberPad; neither is
implemented today. GUI write controls must report requested versus observed
state, remain unavailable when identity/capability is uncertain, and pass their
own security, error, lifecycle, and exact-hardware acceptance gates. Merely
hiding an experimental command behind a button is insufficient.

## 6. Security and authorization gate

LED brightness is normally readable but not writable by an ordinary user. On the
recorded host, however, the brightness attribute is already world-writable; Duo
Control must not reproduce, widen, or rely on that condition as its write path.
Do not use `sudo` for the GUI, a setuid application, broad hidraw/USB permissions,
or an arbitrary-path privileged writer.

For any future **keyboard-specific** custom-helper proposal after v0.1
(ADR 0001 currently rejects this path):

- Expose only discover/read/set-level operations on validated keyboard IDs.
- Check authorization against the actual D-Bus sender for every write; define
  local-session, remote-session, and headless CLI policy explicitly.
- Resolve IDs to allowlisted devices internally. Accept no filesystem paths,
  shell commands, RGB packets, or display operations from clients.
- Enforce bounds and device identity inside the privileged boundary, not only
  in the UI. Re-read trigger state immediately before each write and reject
  active triggers; a direct helper caller must not bypass that policy. Account
  for legitimate sysfs symlinks, removal, and path races. A separate trigger
  read and brightness write are not atomic against other processes; assess
  concurrent trigger owners before accepting a configuration.
- Review D-Bus policy, polkit actions, service installation, timeout handling,
  and denial/cancellation behavior before any hardware-write trial.
- Preserve administrator configuration and coexist with other installed tools.

A generic udev `MODE`/`GROUP` rule changes device-node permissions; it is not an
automatic solution for sysfs attribute permissions. Do not ship an unreviewed
chmod/chown workaround as the default installation path.

For the broader GUI, do not generalize this keyboard policy to all surfaces.
The GUI stays unprivileged. KScreen operates in the desktop session; keyboard
writes continue through the selected `asusd` route. Polkit may later authorize
one **ScreenPad-specific** privileged service if normal-user interfaces cannot
meet that control's requirements. It is not itself a writer or rollback owner.
The separate [desktop capability decision](architecture/decisions/0003-duo-desktop-capabilities.md)
compares alternatives and requires a new authorization/security decision before
shipping any privileged service or system policy.

### Selected v0.1 keyboard-brightness write policy

The following choices are fixed for the first keyboard write-capable milestone;
secondary-display controls have separate gates:

1. `asusd` is the only keyboard-brightness writer. The CLI and future GUI
   call the typed D-Bus adapter; they never invoke `asusctl`, accept a
   caller-supplied object/sysfs path, or fall
   back to direct sysfs.
2. Writes are available only for the exact allowlisted target configuration:
   GX650RX DMI identity, one `asus::kbd_backlight` candidate, ASUS USB
   `0b05:19b6`, expected HID/driver ancestry, compatible Aura object/properties,
   contiguous native levels, and trigger `none`. Dynamic USB numbers and paths
   may be used to locate the matching Aura object but are not stable identity.
3. The existing system D-Bus policy is the authorization boundary. Duo Control
   neither widens it nor claims brightness-only isolation. An explicit CLI write
   command is sufficient intent; no bypassable TTY prompt is added. Authorized
   local and remote/headless invocations have the same semantics.
4. Every write is fail-closed: pre-read level and trigger, validate the target,
   issue one bounded D-Bus setter call, then read back level and trigger. Success
   requires the requested level to be observed and trigger to remain `none`.
   Never change a trigger to make a write succeed.
5. The trigger check/set sequence cannot be atomic because enforcement is outside
   `asusd`. For v0.1, accept this residual low-impact race only on the validated
   configuration where no trigger owner has been observed. Any active trigger,
   post-write trigger change, competing writer, or restoration conflict disables
   writes and is a release stop condition.
6. Unknown daemon/API versions, zero or multiple candidates, identity drift,
   malformed levels, authorization denial, timeout, service restart/removal, or
   readback mismatch are errors. They never trigger retries through another
   backend. Automatic retries of a setter are forbidden because completion may
   be unknown after a timeout.
7. Write support is introduced behind development/test gating and is not enabled
   in a packaged release until fake/disposable-bus tests and a separately approved
   exact-host acceptance run pass. Read-only commands stay available independently.

## 7. Milestones and exit gates

### Phase 0 — Confirm the environment and collect read-only evidence

1. Confirm exact SKU/DMI product and board, BIOS version, Debian release,
   kernel package, desktop/session, and presence/version of ASUS daemons. The
   Zed terminal environment reports KDE Plasma on X11; reconfirm the session for
   any future GUI acceptance testing.
2. Align development and CI toolchains with Rust 2024; Rust 1.89 is now the
   declared and locally tested minimum for the locked dependency set. Debian
   packaging expectations remain to be verified. Do not downgrade the edition
   just to hide an environment blocker.
3. Capture read-only evidence for the relevant surfaces: keyboard LED names,
   parent drivers, ranges, and triggers; input devices; and display connectors,
   modes, and status. Avoid collecting serials or raw EDID; if display identity
   is required, extract only non-serial fields. No privileged hardware writes
   are needed.
4. Record sanitized fixtures and a support matrix row marked **unverified**.
5. Agree project naming, whether to retire `lsblk`, and first-release scope.

Exit: a reproducible environment, exact target configuration, baseline result,
and evidence that a plausible keyboard interface exists. If it does not, pause
for kernel/upstream investigation rather than inventing a vendor protocol.

### Phase 1 — Write the contract and testable core

Specify device selection, brightness bounds, on/off behavior, JSON, and error
categories. Use TDD to implement types and service logic against a fake backend.
Choose a small trait/API; do not introduce a plugin framework or long-running
application daemon without an actual requirement.

Exit: deterministic tests for normal behavior and failure paths, runnable with
no ASUS hardware, desktop libraries, or root privileges.

### Phase 2 — Ship read-only discovery and status

- [x] Fixture-backed LED name, level, trigger, parent-driver, and available USB-interface evidence.
- [x] Read-only `touchpads` name/HID inventory in text/JSON with fixture-root
  injection, per-candidate HID errors, and explicit unreadable-name entries.
  It reports neither NumberPad state nor control capability and does not manage
  the existing external driver.
- [x] Read-only `devices` CLI in text and JSON, with fixture-root override and
  per-candidate errors; it does not select a device.
- [x] Define conservative read-only selection: report the only candidate;
  refuse zero/multiple candidates and mark identity unverified.
- [x] Establish exact-unit internal-keyboard identity for the observed
  brightness path before considering a production writer. Read-only snapshots
  record ASUS USB ID
  `0b05:19b6`, product string `N-KEY Device`, Linux input name `Asus Keyboard`,
  HID boot-keyboard interface, and the `asus` HID driver. Upstream Linux v6.14
  classifies this product ID as an ASUS ROG N-Key keyboard and enables HID
  backlight handling; that mapping is not GX650RX-specific. A separate Logitech
  USB receiver is also visible. The matching ASUS USB port reports
  `removable=fixed` and ACPI `connect_type=hardwired`, with raw firmware
  location `0x80000003`; these strengthen the built-in-device hypothesis but
  classify the port/connection, not the attached device's chassis identity. The
  ASUS descriptors and port topology alone do not prove the device is built
  into the chassis. The owner confirms no external keyboard is connected (only
  a USB-C headset and wireless mouse); together with the hardwired-port metadata,
  this makes the internal keyboard the strong working identification for a
  separately approved, bounded hardware test. In two specifically approved
  `asusctl -k low` / `asusctl -k med` trials, the owner confirmed dimming on the
  laptop keyboard and the restored kernel state read level 2 with trigger
  `[none]`. This confirms the candidate path controls the built-in keyboard on
  this exact unit, but is not a production writer-safe allowlist. See the
  [hardware inventory](hardware-inventory.md#keyboard-led-observations).
- [x] Retire the practice `lsblk` feature and update CLI help and documentation.

Exit: useful status on the target laptop and harmless, understandable behavior
in containers, VMs, and unsupported machines. Phase 2 itself introduced no
hardware writes; later feature-gated keyboard and display prototypes are tracked
separately below. The separate NumberPad recovery used an explicitly authorized start of the
already-installed external driver; the owner confirmed long-touch activation
and usability. This limited NumberPad observation does not itself satisfy keyboard-writer
security gates or establish suspend/resume, every-key mapping, or
family-wide support. See the [recovery record](hardware-inventory.md#owner-confirmed-numberpad-recovery).

### Phase 3 — Validate the selected `asusd` write path

The architectural choice is fixed for v0.1: use the existing compatible
`asusd` Aura D-Bus property as the only writer; add no helper, direct-sysfs path,
`asusctl` subprocess, or fallback backend. The [authorization ADR](architecture/decisions/0001-keyboard-write-authorization.md)
records why. Owner-approved `asusctl` trials showed dimming and restoration, but
Duo Control has now completed one separately approved exact-host trial containing
two level-1 decreases, each followed by restoration to level 2, with
owner-confirmed visible dimming. This is
narrow hardware evidence, not release validation. The experimental CLI is behind
the non-default `experimental-writes` Cargo feature and requires
`--experimental-write`; it is not production-enabled.

Complete Phase 3 in this order:

1. **Compatibility contract — implemented and read-only checked.** The code
   requires exact DMI/board, one `asus::kbd_backlight`, ASUS USB `0b05:19b6`, the
   expected HID `asus` driver and boot-keyboard interface, Aura brightness
   properties, contiguous levels, and trigger `none`. Dynamic USB numbers locate
   the Aura object only. A read-only target check on 2026-10-11 observed Debian 12,
   kernel 6.14.0, BIOS `GX650RX.319`, one candidate at `2/3`, interface `03/01/01`,
   trigger `[none]`, and active `asusd`; Aura introspection exposed the expected
   `Brightness` and `SupportedBrightness` properties. The preflight itself was
   read-only; the subsequent approved trial is recorded in the hardware inventory.
2. **Observable writes — implemented and narrowly hardware-tested.** A write
   validates requested and pre-write levels, checks trigger `none`, makes one
   bounded D-Bus setter call, verifies level readback, and rechecks the trigger.
   The D-Bus proxy disables property caching so timeout behavior cannot be bypassed
   by stale cached values. No retry follows uncertain completion. The approved repeated-transition trial produced matching readbacks, visible
   dimming, and restoration to level 2 after each transition; no other level or lifecycle behavior is implied.
3. **Isolated negative tests — substantially covered; remaining cases tracked.**
   Fakes and a disposable bus cover invalid/duplicate levels, wrong/missing Aura
   objects, zero/multiple LEDs, hostile USB path components, wrong HID ancestry,
   missing/active/malformed triggers, denial, bounded delayed setter, service loss
   and restart, device removal, stale readback, repeated operations, and no alternate
   writer. The disposable bus test runs with
   `dbus-run-session -- cargo test --locked --lib system_aura_transport_round_trips_a_brightness_write_on_a_disposable_bus -- --ignored`.
   The blocking CLI has no cancellation operation. After a timeout or process
   interruption, setter completion may be uncertain; inspect read-only status and
   decide manually rather than automatically retrying. Signal-interruption behavior
   is not separately tested. The bounded timeout regression verifies that uncertain
   setters are not retried.
4. **Residual concurrency — read-only review completed, no active trigger observed.**
   The target reports trigger `[none]` and `asusd` is the active Aura service. This
   is not proof that no other process can write the world-writable sysfs attribute.
   The non-atomic trigger-check/set race remains accepted only for this one target;
   any observed competing writer or trigger owner is a hard stop.
5. **Experimental CLI — implemented behind `experimental-writes`.** The feature is
   absent from the default build; enabled builds still require `--experimental-write`.
   `brightness set`, `off`, and `on` go through the shared service, have stable
   text/JSON results and exit categories, and do not accept `--sysfs-root`. The
   approved `2 -> 1 -> 2` trial, repeated once after the owner's request, used the
   explicit writer; no broader command set was tested.
6. **Adapter acceptance — partially completed.** The owner observed lower keyboard
   brightness and the starting level was restored; final readback was `2` and the
   trigger stayed `[none]`. The owner corrected a mistaken impression that
   NumberPad appeared active; no NumberPad-specific command was issued, and its
   state was not tested in this trial. On closer inspection, the owner noticed no
   visible Duo-screen change during the brightness trial and said a future test
   should produce a more clearly visible effect than a small brightness adjustment.
   Separate X11 XRandR and manual KScreen tests confirmed that `DisplayPort-0`
   drives the lower Duo screen. A later feature-gated Duo Control trial also
   disabled it for three seconds and restored its original mode and position;
   the owner confirmed the visible return and final KScreen readback matched.
   This validates only that bounded X11 operation. RGB effects are unreported.
   Signal-interruption behavior and the broader
   acceptance matrix remain open. No further hardware writes are authorized by this
   trial.
7. **Evidence and decision status — incomplete.** Record the narrow GX650RX result,
   but keep the default build and packaged release read-only until remaining
   acceptance checks pass. Do not infer Phase 4 readiness or model-wide support.

Hard stops for Phase 3 are: rejection of the existing broad D-Bus trust boundary;
identity or API ambiguity; any need for direct-sysfs fallback; active triggers;
unresolved competing ownership/restoration; non-deterministic timeout behavior;
or failure to restore and visibly confirm the exact-host test. A privileged helper
is not an escape hatch under the current world-writable sysfs policy.

Exit remains pending complete isolated negative coverage, reviewed residual
race/authorization assumptions, stable CLI semantics, owner confirmation of
unaffected RGB/NumberPad/displays, and the broader acceptance matrix. The narrow Duo Control trial containing two level-1 decreases/restorations was
visibly validated on this exact GX650RX only. No package modifies system policy or manages `asusd`.

### Phase 4 — Complete CLI acceptance on real hardware

The command implementations exist; Phase 4 is an acceptance and stabilization
phase, not a request to add another writer.

1. **Keyboard matrix — partial owner-observed GUI validation.** The owner
   approved a bounded attended `2 → 1 → 2` GUI trial after visual review of
   the redesigned window. The owner subsequently reported that the experimental
   keyboard GUI works and visibly applies native levels `0..=3`: `0` turns the
   light off, `3` is brightest, and `1 < 2 < 3`. This validates the reported
   GUI brightness ordering and off state on the recorded GX650RX, not a
   particular transition sequence or final restoration: the report did not
   include readback logs, final level/trigger, or side-effect observations.
   Do not infer that other actions were approved by the earlier bounded trial.
   Keep the write feature experimental; stop on refusal, timeout, trigger
   change, or uncertainty rather than retrying. Separately gated work still
   includes keyboard hotkeys before/after writes, external `asusctl` changes
   reflected by status, daemon restart, suspend/resume, and AC/battery transitions.
2. **Keyboard side effects — pending.** Confirm no trigger takeover, stuck state,
   RGB/effect change, NumberPad change, or display change. Test rather than promise
   firmware persistence. Signal-interruption behavior also remains open.
3. **Display X11 — narrow current-worker hardware acceptance passed.** On the
   GX650RX X11 session, an explicitly authorized local release binary built with
   `packaged-display-writes` disabled `DisplayPort-0` for three seconds. The owner
   saw the lower panel turn off and return; the watchdog reported successful
   restoration and immediate KScreen readback matched the original mode and
   position with `eDP` still primary. A separately authorized trial from the
   temporarily installed writer-enabled `.deb` also reported successful restore,
   with owner-observed return and matching readback. Neither validates Wayland,
   other layouts/models, or recovery from host/session failure. Keep the command
   experimental until broader failure/race review and public CLI semantics are
   accepted.
4. **Display Wayland — deferred by owner until a Wayland login.** X11 remains
   the current session; the KWayland plugin is not validation. Once the owner
   chooses to log in to Wayland, re-run read-only discovery and separately
   approve any bounded write trial. Wayland is not a prerequisite for an
   explicitly X11-only prototype.
5. **Host failure behavior — pending.** Repeat safe service-loss and identity-drift
   checks without corrupting policy or disconnecting internal hardware. Keep unsafe
   or destructive fault injection fixture/disposable-bus only.
6. **Independent review — pending.** Review implementation, evidence, authorization
   assumptions, and stable CLI contracts before enabling any write in a package.
7. **NumberPad scope — decision pending.** Recommended v0.1 choice: retain the
   existing external driver as owner-managed and keep Duo Control NumberPad state
   and control out of scope until a separately designed backend exists.

Exit: one documented exact configuration with every advertised operation visibly
validated, observed-state reporting after every write, hotkey/daemon lifecycle
coexistence evidence, safe restoration, and no unintended RGB, NumberPad, or
display changes. X11 display evidence does not satisfy Wayland acceptance. All
other configurations remain read-only until separately validated.

### Phase 5 — Deliver a native read-only GUI in parallel with Phase 4

Phase 4 hardware-write acceptance does **not** block a read-only GUI prototype.
Build the first useful desktop app without requesting root or touching hardware
state. Work in small passing slices, with focused commits and tests:

1. **Compatibility probe — build, timed launch, and initial owner feedback.**
   Debian 12 has GTK4 4.8.3 and libadwaita 1.2.2 headers/runtimes. Opt-in
   `libadwaita = 0.5.3` resolves to GTK Rust bindings 0.7.3 and builds on Rust
   1.89. The normal-user KDE/X11 binary remained running until a four-second
   test timeout (exit 124); this proves startup only. The owner later replied
   "c'est ok" after the GUI checklist, which supports initial usability on the
   active X11 session but does not itemize screen-reader, navigation, or every
   output state. GTK warned about an unrelated `gtk-modules` setting in the
   user's GTK4 configuration. Do not infer support from newer upstream APIs or
   add a mandatory CLI GUI dependency.
2. **Frontend boundary — initial implementation.** The opt-in
   `duo-control-gui` binary uses existing public typed read-only inventory
   functions from the library, with no CLI subprocess bridge, duplicated parser,
   or hardware writes. The default CLI test suite still passes without GTK
   features. Extract any additional shared read-only queries only when a real
   need arises; keep existing fixture tests and CLI behavior intact.
3. **Usable observation window — prototype only.** Three inventory sections,
   manual Refresh, loading messages, candidate ambiguity, per-section errors,
   and explicit identity/NumberPad/panel uncertainty are implemented. Candidate
   levels, attribute errors, and display modes now have readable summaries rather
   than Rust debug structs. All parsed KScreen fields used by the CLI are shown,
   without claiming a physical Duo-panel mapping. LED fixtures, a touchpad-local
   error, a sample display output, and missing/single-candidate cases cover the
   basic presenter contract. The owner reported the GUI "ok" on X11; this is
   not detailed visual, screen-reader, or complete-state acceptance.
4. **Responsiveness and quality — in progress.** Sysfs and KScreen queries run
   in independent background workers; each section updates as its result arrives.
   A refresh stays disabled until all three reply, preventing overlapping
   KScreen queries; a tested generation/surface tracker rejects stale or
   duplicate results. Re-activating the application presents its existing window
   rather than starting another inventory: on this KDE/X11 login, two bounded
   normal-user launches produced the same single visible X11 window ID, the
   second process exited successfully, and no window remained after cleanup.
   This is narrow local lifecycle evidence, not Wayland validation. Headings
   have semantic roles and the close button has an accessible label. A separate
   Ubuntu CI job is configured to install GTK development libraries and
   build/test the GUI on Rust 1.89, then lint on
   stable. The owner reports CI is OK; the GUI run and logs have not been
   independently reviewed here. Ubuntu CI is not a Debian 12 validation.
   Remaining for the read-only MVP: more fixture states and itemized KDE/X11
   keyboard navigation, focus, and contrast checks. The owner elects to defer
   Orca/screen-reader acceptance until the app has more functionality; preserve
   accessible roles/labels now, but do not claim screen-reader validation. No
   privileged or live display-write tests belong in GUI CI.

   **Target-session acceptance (initial owner feedback; itemized checks open):**
   run `make gui` from the repository root in the normal KDE/X11 login (no
   `sudo`). Confirm
   the keyboard, touchpad, and display sections show observations or specific
   errors rather than implying NumberPad/Duo identity; click Refresh and confirm
   sections update independently and the button re-enables. Use Tab/Shift+Tab
   to reach Refresh and the header-bar Close button and activate them with the
   keyboard. Full Orca/screen-reader review is deferred, not passed. Report
   missing controls, clipped text, poor contrast, freezes, or any
   unexpected change to keyboard lighting or display layout. Closing the window
   must end the process without leaving a background GUI running. This is a
   read-only desktop check, not hardware-write acceptance.
5. **Separate future gates.** X11 lower-display controls need the gated work
   below; keyboard writes and NumberPad control retain their own acceptance
   tracks. Validate Wayland only after an actual Wayland login. GUI `.deb`,
   desktop entry, icon, dependencies, install/upgrade/remove, and release
   inclusion belong to Phase 6, not the first window.

**Read-only MVP exit:** an opt-in native GUI launches as a normal user on Debian
12 KDE/X11, shows accurate shared-library observations for all three surfaces,
refreshes without freezing or stale overwrites, makes uncertainty/errors clear,
passes fixture-driven state tests and manual keyboard-navigation/focus checks,
and leaves `cargo test --locked`/the default CLI independent of GTK. Full
screen-reader acceptance is postponed, not silently treated as passed.
No brightness/display/NumberPad write action, Wayland claim, or release package
is implied by this exit.

### Phase 5A — Build a capability-driven Duo desktop foundation

**Decision (2026-10-17):** make the Rust/GTK GUI the single user-facing center
for ASUS Duo functions, but keep capability selection and authorization
**per exact model, hardware surface, and session**. An independent review of
existing code, the [support matrix](support-matrix.md), and the accepted keyboard
[authorization decision](architecture/decisions/0001-keyboard-write-authorization.md)
found that a universal privileged daemon would duplicate `asusd`, put KDE
session control in the wrong trust domain, and add a premature NumberPad writer.
Running GTK as root or invoking `pkexec` on every slider movement is also a poor
security/UX default. The [desktop capability ADR](architecture/decisions/0003-duo-desktop-capabilities.md)
records the alternatives and the conditional Polkit decision. This phase is
architecture preparation, **not** a claim that multiple Duo models or any new
GUI setter already work; it does not retroactively change the existing
experimental three-second X11 action in Phase 5B.

Implement in small, passing, separately reviewable steps:

1. **Typed capability contract (in progress).** A pure, read-only library snapshot
   now distinguishes four surfaces, candidate evidence, missing/ambiguous/failed
   discovery, exact recorded vendor/product/board versus other models, and
   unavailable write actions. Read-only adapters now map the existing LED,
   input, KScreen, and ScreenPad inventories into candidate snapshots; DMI is
   read off the GUI thread for presentation only and never authorizes a write.
   Fake fixtures exercise partial errors and requested/actual values. The GTK
   window now shows per-surface availability beside its existing observations,
   using the same off-thread refresh and stale-response guard. Ordinary
   touchpad/output metadata cannot establish NumberPad or lower-panel identity.
   A candidate is not a validated physical identity or working setter. Next, enrich each model/surface/session result
   with a selected backend and authorization (only when validated), typed
   observed state, and precise unavailable/error reasons. Distinguish
   owner-confirmed physical behavior from a release-ready application writer.
   An unrecognized model must not acquire GX650RX controls from matching names
   or IDs alone. Fake-test GX650RX known/unknown surfaces, a different or absent
   SKU, two candidate devices, missing KDE/`asusd`, denial, and changed
   device/session identity.
   Do not introduce a plugin system or workspace split without a second real
   backend needing it; reuse the existing library and CLI types where possible.
2. **Presenter and usability (in progress).** Owner feedback showed the old
   single scrolling window overwhelmed the keyboard controls with full KScreen
   inventory. It also came from the read-only build, which has no keyboard
   checkbox. The window now opens on a compact Keyboard tab with a prominent
   build-mode banner; separate Lower screen and NumberPad tabs keep raw LED,
   touchpad, and KScreen evidence collapsed by default. The default GUI still
   renders candidate availability and reasons without enabling writes. The
   owner reports the redesigned keyboard GUI works well on the recorded host;
   itemized keyboard-focus and accessibility acceptance remain open on KDE/X11.
   The Lower screen tab shows a short refreshed connector summary;
   timed display confirmation stays disabled until the current X11 KScreen
   layout matches the guarded trial shape. Connector names alone never establish
   physical panel mapping, which still requires owner confirmation. Keep
   keyboard, display, ScreenPad and NumberPad sections useful even when another
   surface fails. Maintain off-main-thread discovery, stale-refresh rejection,
   keyboard focus, labels, and the ordinary window close behavior. Keep the
   default build read-only and the CLI free of GTK. Continue with richer typed state, precise
   unavailable reasons and last observed requested/actual values. For the exact
   recorded GX650RX DMI, the keyboard section distinguishes the historical
   owner-confirmed `2 → 1 → 2` `asusd` trial on one unit from today's
   unverified LED-to-built-in mapping. Matching DMI does not prove the same
   physical unit; neither observation is a release-writer approval. Test
   fixture-driven states and owner-review the normal KDE/X11 window. No
   NumberPad command is implied by its separately owner-confirmed existing
   user-service behavior. The NumberPad tab now independently refreshes loaded
   external user-service states via session-bus `ListUnitsByPatterns`, alongside
   the existing touchpad inventory. It distinguishes absence, query failure,
   running/stopped/failed/transitional states and multiple instances without
   selecting an owner or inferring activation/key output. The method timeout is
   two seconds; connection setup is not covered by an overall deadline. Its
   independent request tracker coalesces pending queries and rejects stale or
   duplicate responses; a stalled connection does not block other refreshes or
   accumulate new workers. No service start/stop/restart, input capture, or pad
   toggle is added. Fake and private-bus tests cover filtering, state
   presentation, denial, and method timeout. The same read-only `ListUnitsByPatterns` request via `busctl --user`
   on 2026-10-20 returned one loaded active/running external driver instance;
   this verifies host method availability, not the GUI rendering. GUI CI
   explicitly installs `dbus-daemon` for private-bus tests. The owner supplied
   a screenshot showing the new status rendered. The optional
   [X11/AT-SPI runtime smoke test](gui-smoke-tests.md) now exercises real GTK
   Refresh transitions, pending-query coalescing, named evidence expansion and
   normal Close with fake service/display helpers. It checks advertised
   focusability, not proven Tab order or screen-reader speech; those remain
   separate. Explicit accessible labels fix generic expander names.
   A [source review of the installed NumberPad control interface](numberpad-control-interface.md)
   found a watched `enabled` configuration request path, but no verified
   per-request acknowledgment, transport-failure propagation or external-write
   serialization. Do not expose a NumberPad toggle by editing that file or
   restarting the service; the existing driver remains its sole owner. The
   [unwired controller prototype](numberpad-controller-prototype.md) now tests
   explicit desired-state requests, generation conflicts, nonblocking snapshots,
   conservative uncertainty and revision-token tapping restoration. The owner
   selected existing mode-3 behavior: tap-to-click OFF before NumberPad enable,
   ON after disable, without a new exclusive pointer grab. `DRIVER_MODE3` and
   its strict setting/readback adapter now implement that workflow with fakes;
   it does not require the separate `MANAGED` saved-preference revision contract.
   `PRESERVE` remains an alternative, not this host's target. A shared
   one-worker dispatcher and strict in-driver hook adapter are implemented and
   fake-tested, including no-mutation refusal versus existing uncertainty.
   The [integration workbench](numberpad-driver-integration.md) verifies exact
   GPL source provenance and privately prepares/tests a three-function transport
   candidate without running the driver. The [selected source-adoption slice](numberpad-source-adoption.md)
   now also rewrites real input/reset/listener definitions to use acknowledged
   owned-key accounting and captured all-up gesture intents. Exact-source fake
   regressions cover per-slot releases, contact loss and interrupted/bounded
   close. Selected idle/wake/brightness helpers now use acknowledged runtime-only
   state under the same lock; idle waits for all-up and resolved owned keys,
   and failed wake cannot clear state or inject numeric input. Scheduling,
   persistence and other source owners remain unadopted, so public readiness
   remains deliberately refused. Whole-driver adoption
   remains gated:
   mode-3 pointer behavior must be retained, gestures currently occur
   while contacts are down, and config/input-lifetime/shutdown paths must join
   the same ownership boundary. See the [precise compatibility gate](numberpad-driver-integration.md#compatibility-gate-found-before-whole-driver-adoption).
   Private-bus tests use the real bounded dispatcher with fake backend data;
   there is no live endpoint, installed driver change or GUI toggle.
3. **Individually gated controls (separate work).** An opt-in
   `gui,experimental-writes` build now exposes a per-attempt-confirmed native
   keyboard level control. It is unavailable in the default GUI, and its worker
   rechecks the exact GX650RX/LED/USB/trigger evidence before using the same
   `asusd` adapter as the CLI. The owner has now confirmed visible `0..=3` GUI
   brightness behavior on the recorded GX650RX, including off at `0`;
   readback details and the remaining Phase 3/4 matrix are required before
   release. Do not add a competing root writer.
   Keep KScreen in the user session and offer only the honestly named timed
   action until extended Off recovery is proven. ScreenPad
   physical brightness needs a separately validated authorization, safe range,
   readback, and independent recovery before a slider; its existing fake-only
   `92 -> 160 -> 92` model is not a worker. If a narrow privileged ScreenPad
   service is necessary, define its sender-bound API/Polkit policy, worker
   lifecycle and Debian package in a **new, reviewed decision** before enabling
   it. Never fall back automatically to another writer after an uncertain result
   or run the GUI as root. Apply slider changes on release rather than sending
   every pointer motion; a permitted value must be observed, not inferred.
4. **Expand by exact model (later).** For each new Zephyrus or Zenbook Duo SKU,
   inventory its surfaces and session backend independently, add fake fixtures,
   update the [matrix](support-matrix.md), and request separate bounded owner
   acceptance before activating a writer. Unknown is not equivalent to
   unsupported; do not import GX650RX geometry or connector names as defaults.
5. **Distribution and accessibility gates.** The separate
   [read-only GUI development package](gui-debian-package.md) now includes a
   desktop entry/icon, computed runtime dependencies and a compiler-enforced
   writer/trial exclusion marker. Native amd64 build, disposable-root
   unpack/metadata-only upgrade/remove/purge, and clean Debian 12 container
   install/remove/reinstall/purge passed. It does not require the CLI or change
   host service/policy settings; production packaging remains gated. Installed
   read-only GUI Refresh/evidence/Close and Gio desktop-entry launch now pass in
   disposable Debian/Xvfb with private service/display fixtures. This is not a
   full KDE desktop or VM. Still test full installed desktop/session behavior,
   missing hardware/service, a newer binary upgrade and administrator-policy
   preservation in a clean VM.
   Include an operation-specific privileged package only after
   its own security and install/remove approval. Wayland and Orca acceptance
   remain deferred as already decided; keyboard/focus/contrast still need
   ordinary GUI checks now.

**Phase 5A exit:** a capability-driven, read-only GUI explains known and unknown
surfaces accurately for the recorded GX650RX and fake alternative/ambiguous
models without regressing CLI, existing GTK lifecycle, or default write
isolation. No second-model support, persistent display Off, ScreenPad slider,
NumberPad writer, or Polkit service is implied by this foundation.

### Phase 5B — X11 lower-display controls (one owner-observed GUI trial)

The next desired desktop features are **an on/off button for the lower screen**
and **a slider for that screen's brightness**. Implement and accept these as
two independent capabilities on the recorded GX650RX KDE/X11 session. Neither
is provided as a persistent toggle or active brightness slider by the default
read-only GUI. An opt-in GUI build includes a separately gated timed-off action.
One authorized three-second GUI trial on 2026-10-17 was owner-observed on this
GX650RX KDE/X11 session: the lower screen went dark and returned after about
three seconds, and the full parsed KScreen inventory after the trial matched
the pre-trial snapshot. The GUI emitted no watchdog success/error message to
the launch terminal, so the final readback and owner observation do not by
themselves prove every internal worker event. `DisplayPort-0` was owner-mapped
to the lower screen on that session, not established as a permanent model-wide
identity. Never infer the target from output order, name alone, or touchpad/
keyboard evidence; re-inventory and require an unambiguous, owner-confirmed
mapping before enabling either control. Keep `eDP` primary and available.

1. **Discover brightness before selecting a writer (read-only).** On the
   recorded 2026-10-16 GX650RX session, `/sys/class/backlight/asus_screenpad`
   is a `raw` backlight exposed below `asus-nb-wmi`, readable at requested and
   actual value 92 of native maximum 235; its `brightness` attribute is
   writable only by its `root` owner (`-rw-r--r--`). The separate
   `amdgpu_bl0` sits beneath the main `card0-eDP-1` connector (12/255 at
   observation time). On 2026-10-17,
   read-only KDE PowerDevil `BrightnessControl` calls returned `brightness=12`,
   `brightnessMax=255`; its introspection exposes no per-panel argument. Those
   values match `amdgpu_bl0`, not `asus_screenpad` (still 92/235). Do not reuse
   this global KDE setter for the lower panel. XRandR reports only
   `Brightness: 1.0` for both X11 outputs; that is software dimming, not
   physical backlight evidence. A separately approved, one-shot root-only
   `asus_screenpad` trial on 2026-10-17 changed requested/actual level
   `92/92 -> 160/160 -> 92/92` with a detached restoration worker. The owner
   saw the **lower panel brighten temporarily**, and the main panel remained
   at `12/12` in post-trial readback. This validates only that native
   increase/restoration on this exact GX650RX, not all levels or safe GUI
   authorization. Read-only, fixture-backed candidate inventory is implemented;
   the GUI slider still cannot write. systemd 252's active X11 logind session
   also advertises `SetBrightness(ssu)`. The installed systemd 252
   `org.freedesktop.login1(5)` manual defines the arguments as kernel
   subsystem (`"backlight"` or `"leds"`), device name under that subsystem,
   and native `u32` level bounded by that driver's `max_brightness`.
   [Upstream systemd v252's session handler](https://github.com/systemd/systemd/blob/v252/src/login/logind-session-dbus.c)
   permits the session owner (or root) only when the session is foreground
   on a seat and the device's `ID_SEAT`, if set, matches that seat. It does
   not require becoming the session's device controller or invoke polkit in
   that handler. This is a **candidate** normal-user route to
   `SetBrightness("backlight", "asus_screenpad", level)`, not evidence that
   this Debian-patched systemd build accepts this user's call or controls
   this panel. The [v252 writer](https://github.com/systemd/systemd/blob/v252/src/login/logind-brightness.c)
   performs asynchronous sysfs writes and coalesces overlapping requests;
   a successful D-Bus reply does not establish the observed brightness,
   panel identity, ownership against another writer, or automatic rollback.
   Verify fresh session/device identity and requested/actual readback, reject
   drift and ambiguous results, and avoid rapid slider writes. Do not call
   the live setter, change policy or enable the GUI slider under the already
   consumed root-trial approval. Evaluate this backend with fake/disposable
   tests before proposing a new privileged helper; any live setter call needs
   its own specific approval.
   Keep physical backlight control distinct from X11 gamma/software dimming,
   which changes the rendered image rather than panel backlight. If native
   control cannot be safely authorized, propose a clearly labelled **Dimming**
   alternative for owner approval; do not mislabel it **Brightness**.
   Do not reuse the keyboard LED or `asusd` brightness writer, add a privileged
   helper, or change system policy during discovery. An unavailable or
   ambiguous capability leaves the slider disabled with a reason.
2. **Design an actual on/off lifecycle.** The existing feature-gated
   `display-disable` is a **timed** 1–60-second transaction that restores the
   screen automatically; it is not a persistent toggle. Define what Off means,
   including on-click restoration, normal GUI exit, crash/session loss, external
   KDE changes, and a recovery path from the still-visible primary panel.
   Recommend a separate, reviewed recovery owner outside the GUI process before
   permitting an extended Off state; never offer an indefinite off switch that
   depends solely on the GUI staying alive. Until this safety gate can be met,
   the `gui,experimental-display-writes` build offers only a clearly named
   **Temporarily turn off lower screen (3 s)** action with automatic watchdog
   restoration and an unchecked-per-operation session-mapping confirmation;
   the normal `make gui` build leaves that button disabled. The candidate
   X11 layout is checked afresh at click time (one active primary `eDP` at
   3840×2400; owner-confirmed `DisplayPort-0` at 3840×1100, position 0,2400).
   For that connector, the watchdog now also rejects any preflight or final
   preflight where primary `eDP` or lower geometry drifts, including when
   another screen remains active. This narrows the experimental CLI behavior
   for `DisplayPort-0` on other layouts. KScreen has no atomic mutation, so
   TOCTOU remains; one owner-authorized GUI trial passed visual and final
   KScreen checks, not failure/lifecycle or repeated-operation acceptance.
3. **Share the display transaction safely.** The GUI must use the same guarded
   library/service path as the CLI, with explicit X11 opt-in, fresh KScreen
   selection, preflight, snapshots, bounded calls, observed readback, drift
   refusal, and distinct unavailable/uncertain/recovery-failed states. The
   watchdog restarts `/proc/self/exe` in a hidden worker mode. Both CLI and GUI
   now dispatch the same shared worker arguments and library restoration path
   before GTK starts; invalid requests have been subprocess-tested on both
   executables without changing the display. This closes the missing-GUI-worker
   entry-point issue, **not** the need for a full GUI lifecycle/recovery
   policy, its fake-backed tests, or broader exact-host acceptance. One authorized
   GUI trial passed only the three-second visible effect and final readback;
   no GUI watchdog event was captured in the launch log. The GUI action calls the
   library watchdog off the GTK main thread, refuses concurrent clicks, and
   reports restoration/uncertainty separately from read-only observations.
   Do not shell
   out to the CLI or duplicate restoration logic in widgets. Only advertise
   On/Off based on observed state, not the requested action.
4. **Define slider semantics after backend evidence.** The reported native
   range is `0..235`, but only `92 -> 160 -> 92` has owner-observed evidence.
   Establish a safe non-black minimum and a tested restore/readback policy
   before enabling the slider. Prefer fake-tested logind `SetBrightness` only
   if the exact session/device permission and physical effect pass a separately
   approved reversible trial; otherwise design/review a narrow helper, never
   broaden sysfs permissions or run the GUI as root. Debounce or apply on release
   rather than writing at every pointer movement, show pending versus observed
   values, reflect external changes, and never retry blindly after an uncertain
   result. Test denial, missing output, hotplug, competing changes, and backend
   failure with fakes before any live trial. The first adapter iteration must
   remain outside the default CLI/GUI and not offer a callable hardware command.
   A feature-gated, pure `screenpad_trial` proposal now refuses changed
   supplied host/session/device identities and native baselines and produces
   only the previously observed 92-to-160, three-second *proposal*. Its fake
   inputs can be fabricated: it does not authorize an operation, send a
   D-Bus request, time a write, or restore anything. An additional read-only
   sysfs inventory now checks DMI name, canonical backlight directories
   and both driver readbacks under a **caller-supplied root** in fake-root
   tests; no live-host acceptance is implied. The supplied root and its
   attribute files are not authenticated or confined against symlinks.
   Fixture paths cannot satisfy the proposal's literal `/sys` path check;
   the two layers are not yet a trusted end-to-end adapter. It does **not**
   acquire or authenticate the caller's logind session, provide an atomic
   snapshot, or establish that brightness still has those values at write
   time. Recheck independent fresh evidence at the eventual write boundary.
   Define a small transport contract for an active session, an exact named
   backlight and separate readbacks for `asus_screenpad` and `amdgpu_bl0`.
   Fake-test refusal for wrong model/device/seat/session, changed maximum or
   baseline, zero/out-of-bounds/untested values, permission denial, lost D-Bus
   reply, concurrent writer, unexpected actual level and main-panel changes.
   A successful transport reply is a **pending request**, not confirmed
   brightness; require fresh requested *and* actual reads before reporting
   an observed result. Never silently retry or overwrite external drift.
   Keep any live trial's independent rollback outside the GUI and its D-Bus
   connection; determine how it can restore the fresh baseline if logind
   denies the restore or the session loses foreground status before asking
   the owner to run it. Neither the old one-off script nor logind alone is a
   production restoration service. **Rollback decision before a logind
   trial:** a system-owned, pre-armed rescue timer could restore only the
   fixed baseline through a tightly scoped privileged path when logind loses
   foreground permission. But systemd v252 may coalesce/delay requests: a
   late 160 write could run *after* the rescue's 92 write. A timer alone is
   therefore not a proven guarantee. A matching readback does **not** prove
   queued requests have drained. Prefer a single reviewed transaction owner
   for both change and restoration unless a cancellation/drain-and-ordering
   mechanism for logind is demonstrated. Its rescue must detect competing
   changes rather than blindly overwrite them and report uncertain recovery.
   Do not install a service, grant permissions or call logind while this
   design is open. Test-only Rust code under the experimental feature models
   one fixed `92 -> 160 -> 92` sequence against injected fake I/O. Tests cover
   stale identity/baseline, applied-but-failed writes, failed readback/wait,
   matching competing changes, unsettled actual readback, and main-panel
   changes. It is **not an independent worker**: there is no real backend,
   process isolation, I/O deadline, lock/compare-and-set, or recovery if the
   process is killed. Passing these tests establishes model logic only, not
   safe execution or a three-second hardware guarantee.
5. **Gate each exact-host trial separately.** Request explicit owner approval
   for the target, X11 session, action, value/duration, baseline, visible effect,
   and rollback before changing either panel property. Verify the lower display
   alone changed, `eDP` remains primary, keyboard/NumberPad are unaffected, and
   restoration/readback match the recorded baseline. The past three-second
   installed-package trial validates only the timed CLI path, not a persistent
   GUI toggle or brightness slider. Wayland is deferred until the owner logs
   into a Wayland session; do not block X11 investigation on that switch.

**Separate exits:** the X11 on/off control needs verified independent recovery
and observed on/off/readback across GUI closure and relevant failures; otherwise
ship only the honestly labelled timed action. The brightness slider needs a
proven lower-panel-specific backend, range, readback, and safe failure behavior;
otherwise leave it unavailable. Neither exit makes the other control, Wayland,
other models, GUI packaging, or production display writes release-ready.

### Phase 6 — Package and release a narrow, honest v0.1

Produce Debian packages with correct runtime dependencies, optional GUI
installation, desktop entry/icon, help/man documentation, and uninstall behavior.
The read-only package was installed and removed temporarily on the target Debian 12
host; installed help and display inventory worked, and follow-up checks confirmed
removal. A clean Debian 12 Docker container passed writer-package install,
upgrade from `0.1.0` to `0.1.1`, and purge. Still test install, upgrade, remove,
and purge in a full clean Debian VM, including policy files, missing hardware,
and preservation of administrator settings. Do not silently install or enable
a new privileged GUI service: if a future surface-specific backend requires one,
package its executable and authorization policy separately with reviewed
install/upgrade/remove behavior and explicit owner approval. The writer-enabled
package also passed private fake-root unpack/upgrade/removal and a temporary target
install/help/inventory/removal. Its installed binary passed one owner-observed
three-second X11 disable/restore trial on the exact GX650RX. Full clean-VM and
policy-file/missing-hardware acceptance remain open. The separate read-only
GUI package's build, strict artifact checks, disposable-root lifecycle and
clean-container dependency/install/remove/purge checks are recorded in the
[GUI package guide](gui-debian-package.md). It adds no default CLI GTK dependency
and no privileged component. Installed GUI runtime and Gio desktop-entry launch
also pass in disposable Debian/Xvfb with private fixtures; full desktop/VM and
newer-binary upgrade acceptance remain open.

Exit: Debian CI/package evidence, license notices, security review, hardware
matrix, and a documented recovery path. A VM validates packaging, not physical
keyboard behavior. Add another model only after its own hardware gate.

## 8. Validation strategy: TDD plus independent verification

Use **red → green → refactor** for each behavior. Commit the passing behavior and
its regression tests together; do not leave failing intermediate commits just
to demonstrate the red phase.

| Layer | Required coverage |
| --- | --- |
| Pure core | Bounds, binary/four-level ranges, on/off defaults, selection, error mapping, repeated actions. |
| Sysfs fixtures | Missing/multiple/collision-named LEDs, malformed values, symlinks, triggers, permission errors, removal, incomplete attributes. |
| CLI integration | Parsing/help, stdout/stderr, JSON schema, exit categories, invalid levels, unavailable hardware/service. |
| `asusd` D-Bus | Compatibility/identity allowlist, denial/cancellation, hostile IDs/paths, bounds, trigger refusal and pre/post recheck, accepted concurrency limitation, timeout/restart/uncertain completion, readback mismatch, and proof of no subprocess/sysfs fallback or display/RGB operations. |
| GUI | Presenter/state tests, asynchronous updates, stale responses, accessible controls, manual desktop smoke tests. |
| Debian | CLI-only build, GUI build, install/upgrade/remove/purge, policy/dependency compatibility in clean images. |
| Real hardware | Visible levels/off/on, hotkeys, coexistence, resume, power-source changes, both displays/effects untouched. |

The Ubuntu pull-request workflow gates changes on project-wide formatting,
Clippy with warnings denied, a locked build, and tests on stable Rust; a separate
job runs locked tests on the declared Rust 1.89 minimum. A new separate Ubuntu
GUI job installs GTK development libraries, builds/tests the opt-in GUI on
Rust 1.89, and lints it on stable without changing the CLI-only jobs. This is
not a Debian 12 job or desktop smoke test. Local checks passed; the owner
reports CI is OK, but the GitHub run and logs have not been reviewed here.
Default tests must never write the developer's actual `/sys` or require root.

## 9. Small targeted commits and agent handoffs

Illustrative subjects, not an obligation to use exactly this sequence:

1. `docs(product): define the keyboard backlight scope`
2. `chore(toolchain): align development and CI with Rust 2024`
3. `docs(hardware): record the initial laptop configuration`
4. `feat(core): model brightness and device capabilities`
5. `feat(core): implement validated backlight operations`
6. `feat(linux): discover keyboard LEDs without modifying hardware`
7. `feat(cli): expose device discovery and status`
8. `docs(security): select the authorized hardware backend`
9. `feat(service): authorize scoped keyboard brightness changes`
10. `feat(cli): add keyboard brightness and on-off commands`
11. `build(gui): probe Debian 12 GTK compatibility behind an opt-in binary`
12. `refactor(core): share typed read-only queries with frontends`
13. `feat(gui): show read-only device and display observations`
14. `test(gui): cover refresh and unavailable states`
15. `chore(debian): package the validated CLI and optional GUI`

Split or combine according to logical independence, not file count. Each
behavioral commit includes its tests and directly related docs. Nontrivial
messages explain why, important behavior, and actual validation. Use verified
repository-local author/committer name and email, no `Co-authored-by` or
`Assisted-by` credits, and no automatic sign-off. Commit only when explicitly
authorized; never push as an implicit follow-up.

Use the recommended [agent team](agent-team.md) for evidence, decisions, test
contracts, scoped implementation, and independent review. The owner supplies
hardware observations and approves privileged/external actions.

## 10. Decisions fixed now and evidence deferred

The following decisions are fixed so implementation does not repeatedly reopen
architecture questions:

- Product/binary name: `duo-control`; the practice `lsblk` command stays retired.
- First write-capable target: only the recorded GX650RX configuration. Other Duo
  models and hardware surfaces require separate evidence and acceptance gates.
- Keyboard-brightness writer: compatible pre-existing `asusd` D-Bus only. No `asusctl` subprocess,
  direct sysfs writer, helper, automatic daemon installation/management, or
  backend fallback in v0.1.
- Authorization: accept the host's existing `asusd` system-bus policy as a stated
  prerequisite; Duo Control does not widen or replace it. Headless and remote CLI
  calls have the same semantics as local calls when D-Bus already authorizes the
  account. Do not add a bypassable confirmation prompt as a security mechanism.
- Safety: exact-host allowlist, exactly one candidate, trigger `none`, native
  bounds, bounded calls, pre/post checks, mandatory readback, no automatic setter
  retry after uncertain completion, and fail-closed behavior on every mismatch.
- CLI semantics: native integer levels; `off` means `0`; `on` preserves an
  observed nonzero level or selects maximum when off; no remembered-level state
  in v0.1. Write commands never accept a custom sysfs root.
- Delivery: one native, unprivileged GTK4/libadwaita GUI is the long-term ASUS
  Duo control center, with exact-model/per-surface capabilities and explicit
  unavailable states; the CLI remains independently usable. The current
  opt-in GUI is still largely read-only. Each write control has its own
  safety/acceptance gate, not a shared privilege shortcut. Start with the
  recorded GX650RX; new model adapters require separate evidence. Package
  initially for the owner's Debian system; do not describe it as official
  Debian support or archive inclusion.
- Privilege boundary: reuse compatible existing services for their own
  surfaces (`asusd` for the selected GX650RX keyboard path), and keep KDE
  display operations in the desktop session. Polkit is conditional for a
  separately reviewed surface-specific privileged service, not a universal
  backend, default dependency or authorization for all GUI controls. Do not
  run the GUI as root or install new policies from read-only discovery.
- Next GUI capability targets: an X11-only lower-display on/off control and a
  separately evidenced brightness slider. Neither is implemented or authorized
  by the read-only GUI MVP. A timed 3-second off/restore is not a persistent
  toggle; a screen-dimming gamma control is not physical panel brightness.
  Defer Orca acceptance until the GUI is more complete and Wayland discovery/
  acceptance until the owner logs in to Wayland. Neither blocks X11 planning.
- NumberPad and secondary-screen control remain separate tracks. Their observed
  behavior does not authorize or broaden keyboard-backlight writes. The KScreen
  display prototype remains disabled by default; exact selection and restoration
  are fake-tested, with narrow owner-confirmed GX650RX X11 trials of the
  current self-hosted worker from a local build and a temporarily installed
  writer-enabled package. Debian 12 read-only installed-package acceptance has
  also passed; keep broader hardware acceptance, Wayland, other layouts/models,
  and write-enabled package release gated separately. The installed KWayland
  plugin alone does not validate Wayland support.

The following are evidence tasks, not open architecture choices: exact daemon API
compatibility detection; disposable-bus negative-test results; trigger/lifecycle
coexistence on the target; broader keyboard and display acceptance beyond the
narrow operations already observed; every native level, hotkey, restart,
suspend/resume, and power-source behavior; compatible GTK crate/runtime versions;
and full clean-VM Debian package install/upgrade/removal, policy-file and
missing-hardware checks. Both read-only and writer-enabled packages passed
temporary target install/help/inventory/removal; the writer-enabled installed
package also passed one separately authorized X11 three-second disable/restore
trial. A clean Debian 12 Docker container passed install/upgrade/purge, but is not
a full VM or policy-preservation test.
If any required evidence fails, the predetermined fallback is read-only operation,
not a second writer or weakened guardrail.

## References and evidence limits

Source references for this plan; versioned links describe that version, not
guaranteed behavior on an uninspected laptop:

- [Linux LED-class documentation](https://docs.kernel.org/leds/leds-class.html)
- [Linux 6.12 sysfs LED ABI](https://github.com/torvalds/linux/blob/v6.12/Documentation/ABI/testing/sysfs-class-led)
- [Linux 6.12 asus-wmi](https://github.com/torvalds/linux/blob/v6.12/drivers/platform/x86/asus-wmi.c)
- [Linux 6.12 hid-asus](https://github.com/torvalds/linux/blob/v6.12/drivers/hid/hid-asus.c)
- [ASUS Linux asusctl manual](https://asus-linux.org/manual/asusctl-manual/) (check against the installed version)
- [asusctl upstream research snapshot](https://github.com/OpenGamingCollective/asusctl/tree/dd9fb7cb00752a84a07933ee8a587c0b20160f08)
- [Debian 13 release notes](https://www.debian.org/releases/trixie/release-notes/whats-new.en.html)
- [Debian udev manual](https://manpages.debian.org/trixie/udev/udev.7.en.html)
- [Debian polkit manual](https://manpages.debian.org/trixie/polkitd/polkit.8.en.html)
- [Debian Policy](https://www.debian.org/doc/debian-policy/)
- [Rust 2024 toolchain requirement](https://doc.rust-lang.org/edition-guide/rust-2024/index.html)

Only the recorded GX650RX repeated brightness decrease/restoration trial and the
bounded GX650RX X11 lower-display restore were hardware-validated here. No
GX550, GX551, other GX650 configuration, or other Duo variant was validated. Presence of an interface, an upstream model entry, or
successful readback is not sufficient evidence to advertise model-wide support.
