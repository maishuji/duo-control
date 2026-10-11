# Duo Control for ASUS Duo laptops on Linux

Status: living plan (begun 2026-10-06). The library has a fake-backed core and
fixture-backed, read-only LED inventory; the `duo-control` CLI has read-only
`devices` and conservative `status` commands. The former `lsblk` practice lookup
has been retired. No production write command, GUI, or visible hardware response
has been validated.

## 1. Product direction and initial scope

The long-term goal is an independent Linux application for ASUS Duo laptops,
with controls for keyboard backlighting, numpad behavior, and Duo secondary
screens. Zephyrus Duo and Zenbook Duo are distinct hardware targets: do not
infer support for one from evidence about the other, and maintain a separate
validation record for every supported model and control surface in the
[model and hardware-surface matrix](support-matrix.md).

The current implementation step remains deliberately read-only:

- Inventory candidate keyboard LEDs and report their available evidence.
- Inventory touchpad-name candidates and HID metadata without input-event monitoring or NumberPad controls.
- Show status only when candidate selection is unambiguous, while marking
  identity unverified.
- Keep all keyboard writes, numpad controls, and Duo-screen controls disabled
  until their authorization, interface, and model-specific behavior are reviewed.

Begin discovery with the owner's confirmed Zephyrus Duo GX650RX on Debian 12
amd64; see the [read-only Phase 0 inventory](hardware-inventory.md). This is not
a claim of validated write support. Zenbook Duo, other Zephyrus models, and
Debian 13 are separate validation targets.

**Outside the current read-only increment:** keyboard writes, numpad state or
lighting controls, secondary-screen controls, RGB colors/effects, per-key
lighting, boot/sleep lighting policy, automatic startup/resume reapplication,
idle timeouts, fan profiles, battery limits, and firmware changes. Do not
combine these separate hardware surfaces into one assumed backend.

## 2. What this repository currently contains

- [`Cargo.toml`](../Cargo.toml): one Rust 2024 package named `duo-control`,
  with `clap` derive, `serde_json`, and `zbus` dependencies.
- [`src/main.rs`](../src/main.rs): `devices` provides read-only candidate
  inventory in text or JSON, including USB vendor/product and interface
  class/subclass/protocol when available, with an injectable sysfs root for
  fixtures. This remains observational evidence, not internal-device identity.
  The `status` command reports evidence only when exactly one candidate exists and
  marks its identity unverified; it refuses zero or multiple candidates. Neither
  command modifies hardware. The `touchpads` command separately inventories
  input-class name/HID metadata in text or JSON, without selecting a device or
  inferring NumberPad state. The former practice `--device` `lsblk` lookup and
  its subprocess wrapper have been removed.
- [`src/backlight.rs`](../src/backlight.rs): validated native brightness ranges,
  levels, and pure on/off target calculations.
- [`src/backlight/service.rs`](../src/backlight/service.rs): fake-tested
  `BacklightBackend` contract and on/off/status operations. Backend acceptance
  is not proof of visible illumination.
- [`src/backlight/asusd.rs`](../src/backlight/asusd.rs): an unvalidated Aura
  D-Bus backend derives the object path from the selected LED's ASUS USB parent,
  validates contiguous advertised levels, and refuses writes unless the trigger
  read says `none`. Its injected transport is fake-tested; no CLI command invokes
  it, and trigger checking is a non-atomic snapshot, not a concurrency guarantee.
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
  limits. [Current CI](../.github/workflows/main.yml) uses stable Rust for a
  locked build and test on Ubuntu PRs, not Debian or hardware validation.
- [License](../LICENSE): MIT with the original template attribution. Preserve
  required notices when updating project branding.

Reuse the repository, Git history, Cargo scaffold, and CLI parsing experience.
Do not reuse the retired `lsblk` subprocess wrapper as a keyboard-control
abstraction.

Local validation uses the owner's rustup Cargo explicitly because Debian's
older system toolchain cannot parse edition 2024. Rust 1.89 is the declared and
tested minimum for the locked dependencies. After touchpad discovery was added,
locked offline tests passed on Rust 1.89; project-wide formatting checks and
all-target Clippy with warnings denied also passed. These checks do not validate
Debian packaging, GUI behavior, or physical hardware; see the
[development commands](../README.md#development--testing).

## 3. Recommended technical direction

| Decision | Recommendation | Reason / gate |
| --- | --- | --- |
| Language | Rust for core, CLI, GUI, and any small helper | Reuse skills and types; keep error handling explicit. |
| Structure | Start with one library and separate CLI/GUI binaries | Avoid a premature multi-crate workspace; split only for an actual boundary. |
| GUI | GTK4 + libadwaita through Rust bindings | Native, accessible Linux controls; validate bindings against target Debian libraries. |
| CLI | Keep `clap` derive | Existing dependency and a good fit for subcommands. |
| Serialization | Typed data with `serde` + existing `serde_json` | Stable machine-readable status; add `serde` explicitly when derive is needed. |
| Hardware | Linux LED-class ABI; optional compatible `asusd` adapter | Let kernel drivers handle vendor transport; no raw HID/ACPI default. |
| Permissions | Compatible existing service, or a narrow D-Bus/polkit helper | Never run the whole GUI as root or grant broad write access. |
| Packaging | Debian CLI package plus optional GUI/helper packages | Headless use must not pull the entire desktop stack. |

GTK4/libadwaita is the recommendation, not a dependency change made today. It
can run outside GNOME, but verify the target desktop, accessibility, theming,
Wayland, and X11. Do a short prototype on the target Debian installation before
locking crate versions. Iced/egui are alternatives if native GNOME-style
integration is not wanted. A webview stack is unnecessary for this small UI.

Keep GUI dependencies behind a feature or in a later separate package so the
CLI and its tests build without GTK development libraries. The package and CLI
are named `duo-control`; a later GUI can use the same product name.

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

**Backend policy:** begin with read-only kernel discovery. If a compatible
`asusd` already manages the keyboard, evaluate its D-Bus API rather than creating
a competing writer. Otherwise evaluate the narrow helper over the kernel ABI.
Select and document one write path per device. Do not automatically install
`asusd`, silently fall back after authorization denial, or maintain two competing
writers. Supporting both production backends is not required for the first
validated release.

The inspected `asusd` setter does not check triggers. An adapter must recheck
trigger state immediately before calling it and document that server-side
limitation. Do not accept configurations where concurrent trigger changes make
the MVP refusal policy unenforceable; backend compatibility includes this safety
assessment, not just the presence of a brightness property.

## 5. Architecture and observable behavior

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

The two service routes are alternatives, not a requirement to build both.
Use a read-only sysfs adapter for discovery/status and a fake adapter for all
normal development tests. Frontends must not write sysfs directly.

Suggested library modules; the service has a fake-backed core implementation,
but production hardware integration remains future work:

- `backlight/types`: device IDs, capabilities, state, bounded brightness.
- `backlight/backend`: discovery, read, and authorized write contract.
- `backlight/service`: on/off and read-only native status operations over a small
  backend trait are fake-tested; device selection and production error mapping
  remain future work.
- `backlight/sysfs`: fixture-tested read-only inventory retains each plausible
  LED name, native level, trigger, and resolved parent-driver result independently.
  Full device identity, selection, trigger-coexistence policy, and production
  access remain future work.
- `backlight/fake`: deterministic scenarios without a real laptop.
- `backlight/asusd`: the prototype daemon adapter; authorization, trigger race,
  backend selection, and hardware acceptance remain open.

Keep domain logic independent of GTK, CLI parsing, concrete D-Bus proxies, and
absolute sysfs paths. Use a controlled fixture root for sysfs tests, not the
host's `/sys`. Represent unsupported hardware, ambiguous devices, bad levels,
active triggers, permission denial, device removal, and service failure as
explicit errors. Do not hide failures behind `{}`, empty strings, or panics.

### CLI contract proposal

```text
duo-control devices --json
duo-control status --json
duo-control off
duo-control on
duo-control brightness set 2
```

`devices` and `devices --json` are implemented as read-only candidate inventory
commands. `status` and `status --json` report the sole candidate only when there
is exactly one; zero candidates and ambiguous sets fail without choosing. All
accept `--sysfs-root <path>` for fixture testing, defaulting to `/sys/class/leds`.
Status explicitly reports identity as unverified; inventory names alone do not
verify the internal keyboard. The remaining commands below are proposals, not
available functionality.

`touchpads` and `touchpads --json` are also implemented. Their fixture-root
option defaults to `/sys/class/input`, not the LED class. They return all
name-based candidates without selection, preserve candidate-local HID errors
and unreadable names, and report NumberPad support/state as unverified. They
read neither evdev events nor hardware reports and invoke no external driver.

Use native integer levels and report the range. Do not pretend a four-level
keyboard has continuous 0–100% control.

For the MVP, define `off` as level `0`; define `on` as leaving an existing
nonzero level unchanged, or choosing the device maximum when currently off.
This is a simple, documented default, not a promise to restore a historical
level. Remembering the last level across invocations can be a later feature
with validated, atomic user-local state and a migration policy. The pure
`BrightnessRange` target calculation and fake-backed service implement these
on/off defaults and read-only status; no frontend or production hardware backend
calls them yet.

The `devices --json` inventory distinguishes successful, missing, and failed
driver/level/trigger observations; root-level read errors go to `stderr` with a
failure exit. `status --json` returns the sole candidate's evidence with
`identity: unverified`, and fails with a `stderr` diagnostic for no candidates,
ambiguity, or root errors. Control-command JSON and exit behavior remain to be
defined before adding hardware writes.

### GUI contract proposal

One small window: device/status, on/off switch, discrete level selector, refresh,
and actionable errors. Disable unsupported or unavailable operations. Do not
show a success state until the backend reports the outcome; distinguish a
requested level from an observed level when confirmation is incomplete.

Handle keyboard navigation, accessible labels, focus, contrast, and a disabled
state on non-ASUS machines. Keep D-Bus/I/O work off the GTK main thread and
handle cancellation, daemon restart, and stale responses. Reflect external
brightness changes without overwriting the owner's hotkey actions.

## 6. Security and authorization gate

LED brightness is normally readable but not writable by an ordinary user.
Do not use `sudo` for the GUI, a setuid application, world-writable sysfs, broad
hidraw/USB permissions, or an arbitrary-path privileged writer.

If a custom helper is necessary:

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
- [ ] Establish stronger internal-keyboard identity evidence before any
  production writer selects a device. Read-only snapshots record ASUS USB ID
  `0b05:19b6`, product string `N-KEY Device`, Linux input name `Asus Keyboard`,
  HID boot-keyboard interface, and the `asus` HID driver. Upstream Linux v6.14
  classifies this product ID as an ASUS ROG N-Key keyboard and enables HID
  backlight handling; that mapping is not GX650RX-specific. A separate Logitech
  USB receiver is also visible, but the ASUS descriptors and USB topology still
  do not prove the device is built into the chassis or establish a writer-safe
  allowlist. See the
  [hardware inventory](hardware-inventory.md#keyboard-led-observations).
- [x] Retire the practice `lsblk` feature and update CLI help and documentation.

Exit: useful status on the target laptop and harmless, understandable behavior
in containers, VMs, and unsupported machines. No hardware writes from Duo Control.
The separate NumberPad recovery used an explicitly authorized start of the
already-installed external driver; the owner confirmed long-touch activation
and usability. This limited observation does not unblock the keyboard-writer
identity/security gates or establish suspend/resume, every-key mapping, or
family-wide support. See the [recovery record](hardware-inventory.md#owner-confirmed-numberpad-recovery).

### Phase 3 — Validate one authorized write path

Time-box a compatibility/security spike: existing compatible `asusd`, or a
minimal helper. Write an architecture decision record explaining the selection,
Debian availability, permissions, coexistence, and maintenance cost. Test with
fake services and a disposable D-Bus environment first.

Read-only target inspection and pinned v6.1.12 source show that
`xyz.ljones.Aura.Brightness` delegates to the daemon's kernel LED path. The
installed D-Bus policy permits broad calls to the service for configured users
(including the current account), rather than granting only brightness access;
`asusd` also restores state during lifecycle handling. The sysfs brightness file
is mode `0666` on a read-write `/sys`, so a helper would be bypassable unless a
separate system permission-policy change restricts direct writes. This may avoid
a competing direct sysfs writer, but is not a narrow authorization boundary,
and upstream labels Debian unsupported. A library adapter now prototypes this
route with a fake transport; it is not wired to the CLI, and fake tests do not
validate D-Bus permissions or hardware behavior. Its trigger recheck is not
atomic, so the race with concurrent privileged changes remains unresolved.
The owner selected read-only operation for now. The decision record compares
the broad Aura interface, a scoped helper plus an explicitly authorized
permission-policy change, and remaining read-only. The adapter remains
disconnected and no write command will ship under this decision. Revisiting it
requires a new explicit authorization decision; this ADR does not authorize a
setter, permission change, or hardware test.
See the [write-authorization ADR](architecture/decisions/0001-keyboard-write-authorization.md)
and [hardware inventory](hardware-inventory.md#asus-daemon-d-bus-inspection).

Exit: explicit authorization policy, negative/security tests, reviewed privileged
boundary, and owner approval for a bounded hardware trial. A root-only debug
prototype is not a releasable design.

### Phase 4 — Complete the CLI and validate on real hardware

Add `off`, `on`, and `brightness set` with tests. With explicit consent, verify
every supported native level, visible off/on, hotkeys, other-daemon coexistence,
service restart, suspend/resume, and AC/battery behavior. Test rather than
promise firmware-state persistence. Restore the initial level where possible;
do not alter triggers or effects to make a test pass.

Exit: one documented, exact validated configuration; honest observed-state
reporting; no unintended changes to RGB behavior or either display.

### Phase 5 — Build the modern GUI

Prototype GTK4/libadwaita on target Debian, choose compatible versions, then
implement the small window on the shared service. Validate nonblocking updates,
error/denial states, keyboard navigation, accessibility, external changes, and
the intended Wayland/X11 sessions. No hardware logic duplicated in widgets.

Exit: the GUI matches CLI semantics and works as a normal user on the validated
configuration; CLI-only builds remain independent of GUI libraries.

### Phase 6 — Package and release a narrow, honest v0.1

Produce Debian packages with correct runtime dependencies, optional GUI/helper
installation, desktop entry/icon, help/man documentation, and uninstall behavior.
Test install, upgrade, remove, and purge in a clean Debian VM, including policy
files, missing hardware, and preservation of administrator settings.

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
| D-Bus/helper | Caller authorization, denial/cancellation, hostile IDs/paths, bounds, trigger refusal/recheck and concurrency limitations, timeout/restart, no fallback after denial, no display/RGB operations. |
| GUI | Presenter/state tests, asynchronous updates, stale responses, accessible controls, manual desktop smoke tests. |
| Debian | CLI-only build, GUI build, install/upgrade/remove/purge, policy/dependency compatibility in clean images. |
| Real hardware | Visible levels/off/on, hotkeys, coexistence, resume, power-source changes, both displays/effects untouched. |

The Ubuntu pull-request workflow gates changes on project-wide formatting,
Clippy with warnings denied, a locked build, and tests on stable Rust; a separate
job runs locked tests on the declared Rust 1.89 minimum. Adapt commands to the
features chosen later and add separate CLI-only and GUI/target-Debian jobs when
those features exist. The workflow changes have been checked locally, but have
not yet been observed on a GitHub runner.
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
11. `feat(gui): add a native keyboard backlight window`
12. `chore(debian): package the validated CLI and GUI`

Split or combine according to logical independence, not file count. Each
behavioral commit includes its tests and directly related docs. Nontrivial
messages explain why, important behavior, and actual validation. Use verified
repository-local author/committer name and email, no `Co-authored-by` or
`Assisted-by` credits, and no automatic sign-off. Commit only when explicitly
authorized; never push as an implicit follow-up.

Use the recommended [agent team](agent-team.md) for evidence, decisions, test
contracts, scoped implementation, and independent review. The owner supplies
hardware observations and approves privileged/external actions.

## 10. Decisions to confirm before implementation

- Exact laptop SKU, BIOS, Debian release/kernel, desktop, and ASUS software.
- Final project and binary names; whether the old practice command is retained.
- GTK4/libadwaita preference and target desktop/session support.
- Backend/authorization policy, especially headless and remote CLI use.
- Acceptance of MVP `on` semantics versus adding remembered-level persistence.
- Whether packaging is personal distribution first or a later Debian archive
  contribution; a `.deb` alone is not official Debian inclusion.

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

No GX550, GX551, GX650, or other Duo variant was hardware-validated here.
Presence of an interface, an upstream model entry, or successful readback is not
sufficient evidence to advertise model-wide support.
