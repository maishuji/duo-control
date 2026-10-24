# Duo Control for ASUS Duo laptops on Linux

An independent Rust project for ASUS Duo laptops on Linux. The long-term goal is to provide controls for keyboard backlighting, numpad behavior, and Duo secondary screens across supported models. The default build provides read-only keyboard LED discovery/status and touchpad metadata inventory; no model-wide support or Duo Control hardware-write support is claimed.

## Getting Started

Install Rust 1.89 or newer (the declared minimum is tested with the locked dependencies). From the repository root, run:

```sh
cargo test --locked
```

The tests use in-memory fakes and repository fixtures; they do not write to hardware. The default executable has read-only `devices`, `status`, `touchpads`, and `displays` commands and does not control hardware. Separate non-default `experimental-writes` and `experimental-display-writes` features expose guarded keyboard-brightness and timed display commands. One approved GX650RX trial containing two `2 -> 1 -> 2` transitions produced matching readback and owner-confirmed visible dimming; the full hardware-acceptance matrix is still incomplete, and further use requires separate explicit approval. See [Usage](#usage), [Development / Testing](#development--testing), and the [implementation plan](docs/zephyrus-duo-plan.md).

## Overview

The long-term product is a scriptable CLI and a native Rust desktop GUI for ASUS Duo laptops, including keyboard backlighting, numpad behavior, and the Duo secondary screen. An opt-in read-only GTK4/libadwaita GUI prototype builds and launches on the target KDE/X11 session; one separately gated three-second lower-screen GUI trial was owner-observed on this session. The owner has since confirmed that the opt-in keyboard GUI visibly applies all native levels `0..=3` on the GX650RX, with `0` off and `1 < 2 < 3`; detailed keyboard navigation, contrast, and screen-reader acceptance remain open. See the [GUI roadmap](docs/zephyrus-duo-plan.md#phase-5--deliver-a-native-read-only-gui-in-parallel-with-phase-4). Each model and hardware surface will need separate validation; see the [model and hardware-surface matrix](docs/support-matrix.md). The default build remains read-only and provides fixture-tested LED and touchpad inventories, plus `devices`, `status`, `touchpads`, and a `displays` query through KDE's `kscreen-doctor` when available. The non-default `experimental-writes` feature connects guarded `brightness set`, `off`, and `on` commands to the `asusd` Aura adapter; they require `--experimental-write` and accept no caller-supplied sysfs path. Duo Control has visibly validated one approved trial containing two level-1 decreases and restorations on the exact GX650RX. The owner later corrected a mistaken impression that NumberPad had become active; no NumberPad-specific command was issued, and its state was not tested in this trial. The owner noticed no visible Duo-screen change during that keyboard-brightness trial. In a separate X11 test, the owner confirmed `DisplayPort-0` drives the lower Duo screen: XRandR turned it off for three seconds and restored its original layout. That manual trial established the mapping; a later feature-gated Duo Control trial also restored the lower panel after three seconds on the same X11 configuration. RGB effects are unreported. Automatic inventory still reports identity as unverified, while exact-host evidence and an owner-observed `asusctl` brightness test identify the GX650RX path separately. The plan selects compatible pre-existing `asusd` as the only v0.1 keyboard-brightness writer, subject to fail-closed software and hardware gates. Separately, the owner confirmed NumberPad usability using an existing external driver; that does not validate a Duo Control writer.

The first investigation targets one confirmed Zephyrus Duo GX650RX on Debian 12. Owner-approved `asusctl` testing and one bounded Duo Control adapter trial confirmed visible keyboard-brightness decrease and restoration for the recorded operation on this exact unit; neither validates other models or the broader acceptance matrix. Zenbook Duo and other ASUS Duo models are future, separately validated targets. The default build remains read-only. Separate feature-gated brightness and temporary display-output commands are experimental and require explicit command-line opt-in; review the [security and authorization gates](docs/zephyrus-duo-plan.md#6-security-and-authorization-gate) before any hardware use.

## Installation

There is no release package to install yet. On Debian 12, the repository can build a temporary read-only `.deb` for inspection without installing it:

```sh
CARGO_BIN=/path/to/cargo packaging/build-deb.sh .private/debian-validation
```

By default, the script builds a read-only package with `packaged-helper-paths`, pins `/usr/bin/kscreen-doctor` at build time, declares `libkf5screen-bin`, and writes the archive only to the selected output directory. Inspect it with `dpkg-deb --info` and `dpkg-deb --contents`; use `dpkg --simulate --unpack` for a non-installing dependency check. The read-only package was temporarily installed on the target Debian 12 host: installed help and display inventory succeeded, then the package was removed and confirmed absent. This is local acceptance, not a release package or clean-VM upgrade test.

For package-path acceptance only, an explicit opt-in also builds the experimental display writer with pinned Debian helpers and its `util-linux` dependency:

```sh
DUO_CONTROL_PACKAGE_DISPLAY_WRITES=1 CARGO_BIN=/path/to/cargo packaging/build-deb.sh .private/debian-validation/writer-package
```

The writer package remains experimental, requires `--experimental-display-write` for a real operation, and must not be treated as release-ready. The artifact has been inspected, simulated, and unpacked in a private fake-root. A fake-root dpkg database also accepted an unpack upgrade from package version `0.1.0` to `0.1.1` and removal. The writer package was then temporarily installed on the target Debian 12 host; installed help and read-only display inventory succeeded, and it was removed and confirmed absent. The installed writer-enabled package also passed one separately authorized `DisplayPort-0` three-second X11 disable/restore trial: the owner saw the lower panel turn off and return, and post-test KScreen readback matched the original layout. This is narrow evidence for the exact GX650RX session, not general support. Clean Debian 12 container install/upgrade/purge passed; a full clean-VM test remains open. To build the development prototype instead, use Rust 1.89 or newer and run `cargo build --locked`. Package installation requires administrator privileges; inspection and build do not. No ASUS daemon installation or hardware permission changes are needed.

A separate optional **read-only GUI** development package can be built with `make gui-deb` on Debian 12 amd64. It includes a desktop entry/icon, has no writer features or service/policy installation, and does not make the CLI depend on GTK. Its artifact passed disposable-root lifecycle checks and dependency installation/remove/purge in a clean Debian 12 container; installed desktop/VM acceptance and release readiness remain open. See the [GUI package build and acceptance guide](docs/gui-debian-package.md).

## Usage

```sh
cargo run --locked -- --help
```

List read-only keyboard LED candidates and their independently collected driver, USB interface, brightness, and trigger evidence:

```sh
cargo run --locked -- devices
cargo run --locked -- devices --json
```

The command reads `/sys/class/leds` by default. Tests and diagnostics may point it at an explicit fixture root with `--sysfs-root PATH`; the command never writes or chooses a candidate. USB vendor/product and interface class/subclass/protocol are observations only; missing USB interfaces and malformed candidate attributes appear as per-field errors. These attributes do not prove internal-keyboard identity. A missing root fails with a nonzero exit and a diagnostic on stderr. No candidates is a successful empty inventory.

Read status only when exactly one candidate exists:

```sh
cargo run --locked -- status
cargo run --locked -- status --json
```

`status` refuses to choose when there are zero or multiple candidates. With one candidate, it reports read-only evidence and marks identity as unverified; one matching LED name is not proof that it is the internal keyboard. The default CLI has no write commands.

Read the active KDE display-output inventory without changing the layout:

```sh
cargo run --locked -- displays
cargo run --locked -- displays --json
```

`displays` invokes `kscreen-doctor --json` and reports connected/enabled and primary-output observations, current modes with session-specific mode IDs, positions, scale, rotation, replication source, and preferred-mode policy. It requires a running KScreen session and returns an error if the helper is missing, fails, or omits/malforms one of these required fields. It does not select a Duo screen, infer hardware identity, or change output settings. The lower Duo screen was owner-confirmed as `DisplayPort-0` only on the recorded GX650RX X11 session; this mapping must be freshly checked and must not be assumed on another session or device.

A non-default `experimental-display-writes` build also exposes a guarded temporary display disable. It builds one executable; the restore worker is a hidden internal mode of that same executable:

```sh
cargo build --locked --features experimental-display-writes --bin duo-control
```

Only after separately approving a specific hardware test, the command form is:

```sh
target/debug/duo-control display-disable --output DisplayPort-0 --after-seconds 3 --experimental-display-write
```

The command rejects primary, last-active, disconnected, ambiguous, or stale targets. After a parent preflight, it relaunches the running `duo-control` executable through `setsid --wait` and uses bounded frames and bounded parent-side phase waits in a versioned, nonce-correlated `READY -> ARM -> ARMED -> DISABLED -> RESTORED` protocol. Once `ARM` is accepted, the detached worker owns the final preflight, disable, readback, countdown, restore, and final verification; parent termination or a closed reporting pipe must not cancel recovery. If KScreen clears the disabled output's mode or position, restoration uses the pre-disable snapshot only while the parsed fields for the other outputs and the target's scale, rotation, replication source, and preferred-mode policy remain unchanged. Final verification includes connection/enabled/primary state, priority, current mode, position, scale, rotation, replication source, and preferred-mode policy; it does not cover every property KScreen may manage.

Fake-backed tests cover the self-relaunch, protocol failures, parent termination, bounded post-terminal worker exit, stale layouts, reporting failures, and guarded recovery. One earlier owner-approved live trial on the GX650RX X11 session disabled `DisplayPort-0` for three seconds; the owner saw the lower display return, and KScreen readback confirmed the original mode and position while `eDP` remained primary. That earlier trial predates the same-executable worker refactor. On 2026-10-15, a separately authorized test used a local release binary built with `packaged-display-writes` and absolute Debian helper paths: the current worker disabled `DisplayPort-0` for three seconds, reported successful restoration, and the owner saw the lower panel turn off and return. Immediate KScreen readback matched the pre-test mode and position with `eDP` still primary. This is narrow evidence for that worker operation on this GX650RX X11 session, not general display support or validation of a write-enabled `.deb`. KScreen still provides no compare-and-set or ownership lock. Source/development builds continue to resolve helpers through `PATH`. Packaged builds can select `packaged-helper-paths` for read-only inventory or `packaged-display-writes` for the separately gated timed writer; both require absolute compile-time helper paths and use no runtime `PATH` fallback. Fake-backed packaged-mode tests shadow both helper names in `PATH` and confirm that inventory, planning, parent, worker, and spawn use the compiled paths. This does not resolve KScreen TOCTOU or validate a write-enabled Debian package. The read-only package's temporary installation, help, inventory, and removal passed; a separately built packaged-path writer has now passed one owner-observed three-second restore trial on the exact X11 session. See the [packaged helper identity decision](docs/architecture/decisions/0002-display-helper-identity.md). Hardware and release gates remain. This is not general display support or Wayland validation. The command changes real display state and must not be run without explicit approval for each trial. See the [display-control gates](docs/zephyrus-duo-plan.md#display-control-status) for current limits.

A development-only experimental build exposes native-level control:

```sh
cargo run --locked --features experimental-writes -- brightness --help
```

The `brightness set <level>`, `brightness off`, and `brightness on` operations also require `--experimental-write`; success reports requested and read-back levels, while JSON errors include a stable category. Exit codes are `0` success, `2` invalid request or missing opt-in, `3` control unavailable, `4` write failure, and `5` verification failure. One approved trial containing two `set 1` transitions, each restored to level 2, has been completed on the exact GX650RX. These blocking commands provide no cancellation operation: if interrupted or timed out, treat completion as uncertain, inspect read-only status, and do not automatically retry. Signal-interruption behavior has not been separately tested. The owner later corrected a mistaken impression that NumberPad had become active; no NumberPad-specific command was issued, and its state was not tested in this trial. The owner noticed no visible Duo-screen change during the keyboard-brightness trial. Separately, the owner confirmed that the feature-gated Duo Control display command turned the lower `DisplayPort-0` panel off for three seconds and restored its original X11 layout. This remains one narrow session-specific validation, not general display support. RGB effects are unreported. The broader acceptance matrix remains incomplete. Do not invoke these commands again without separate explicit approval; see the [plan](docs/zephyrus-duo-plan.md#7-milestones-and-exit-gates). The feature is not enabled by default, and no write command accepts `--sysfs-root`.

Inventory touchpad-name candidates and their HID metadata without opening input event streams:

```sh
cargo run --locked -- touchpads
cargo run --locked -- touchpads --json
```

`touchpads` reads `inputN/name` and candidate `inputN/device/uevent` under `/sys/class/input`; `--sysfs-root PATH` supplies an input-class fixture root. Names ending in ` Touchpad` (case-insensitive) are a discovery heuristic, not ASUS or NumberPad verification. Entries are sorted lexically. JSON preserves HID errors per candidate and name-read errors in `unreadable_inputs`; an empty inventory succeeds, while root errors fail with the root path on stderr. Only `HID_NAME`, `HID_ID`, and `DRIVER` are returned from the HID metadata, not serial fields.

The command neither selects a device nor reports NumberPad enabled state. Its `numberpad: "unverified"` field reflects the limits of automatic metadata discovery, even where the owner has separately confirmed operation. It does not start services, monitor keystrokes, or send hardware reports.

## Development / Testing

A non-default, read-only native GUI prototype can be built and launched on Debian 12 with GTK4 and libadwaita development libraries installed (verified on the target with GTK 4.8.3/libadwaita 1.2.2). GUI library tests additionally require `dbus-daemon` to launch private disposable test buses; they do not query the host service manager. The Makefile uses the user's rustup Cargo because Debian's `/usr/bin/cargo` is too old; override `GUI_CARGO` if rustup Cargo is elsewhere:

```sh
make gui
```

The window opens on a compact **Keyboard** tab. **Lower screen** and **NumberPad** have separate tabs; detailed LED, touchpad, and KScreen inventories are collapsed until requested. The banner identifies the build: `READ-ONLY` means there is no keyboard-level selector or confirmation checkbox, so close it and run `make gui-keyboard` for the separately gated experimental control. Merely seeing a prior successful trial in the device evidence does not enable a write.

The default GUI reads the same library inventories as the CLI, shows a read-only native ScreenPad backlight candidate value on a disabled slider, and has no active write controls.

The **NumberPad** tab also queries loaded `asus_numberpad_driver@*.service` instances in the current user's systemd manager through the session bus. It shows Running, Stopped, Failed, other reported states, or an unavailable reason, independently of touchpad metadata. No loaded instance does not prove the driver is uninstalled. Service health is **not** NumberPad activation or working key output; Duo Control neither starts the service nor toggles the pad. Refresh updates the snapshot; it is not continuous monitoring. A pending service query is coalesced rather than restarted, and does not block other observations or their controls. The optional `make gui-smoke` [runtime test](docs/gui-smoke-tests.md) drives Refresh and evidence controls on X11 using private service fixtures, without touching the real NumberPad service. An in-app activation switch remains blocked on a [verified driver control interface](docs/numberpad-control-interface.md), not on repeating the successful basic usability check.

`make gui-keyboard` builds a **separate experimental** GUI with native keyboard levels `0..=3`; Apply is disabled until a current exact-host inventory passes, and each attempt needs a fresh confirmation. It rechecks identity and trigger before one `asusd` request, reads back the result, and never retries an uncertain request automatically. Merely launching this build performs no write. **Do not press Apply without a separately agreed, attended, bounded hardware trial and a restoration plan.** The owner reports that this experimental GUI now applies all levels `0..=3` visibly on the recorded GX650RX (`0` off; `1 < 2 < 3`). The exact operation sequence, final level, readback logs, and effects on other surfaces were not supplied with that report. Neither this report nor the earlier CLI trial establishes production release readiness.

A separate `make gui-timed` build offers an **experimental X11-only**, explicitly confirmed **three-second** lower-output disable with a watchdog that attempts restoration after three seconds and verifies parsed KScreen readback on success; failure can leave recovery uncertain. It is not a persistent on/off toggle. Do not activate it without a new, specific approved trial, a confirmed `DisplayPort-0` mapping and a visible primary `eDP` recovery path. In one authorized GX650RX KDE/X11 GUI trial on 2026-10-17, the owner saw the lower screen go dark and return after about three seconds, and post-trial parsed KScreen state matched the baseline. This is not validation of crash recovery, repeated use, other sessions or models; no watchdog success message was captured from the GUI process. No GUI physical-brightness slider writes are enabled: a separate root-only GX650RX trial visibly brightened the lower panel for one native `92 → 160 → 92` transition, but a safe normal-user GUI authorization path and broader range remain unverified. Only the read-only GUI has an optional development package; the experimental GUI writers are not packaged. Wayland and full GUI usability/accessibility acceptance remain open. The default CLI build needs no GTK libraries.

```sh
cargo fmt --all -- --check
cargo build --locked
cargo test --locked
cargo test --locked --features experimental-writes --all-targets
cargo test --locked --features experimental-display-writes --all-targets
cargo test --locked --features "experimental-writes experimental-display-writes" --all-targets
cargo clippy --all-targets --locked -- -D warnings
```

Ensure `cargo --version` resolves to a toolchain that supports edition 2024. In the recorded Zed environment, `/usr/bin/cargo` is too old; use the user's rustup toolchains instead. Rust 1.89 runs the locked test matrix, while Rust 1.90 provides the installed formatting and Clippy components. CI runs formatting plus Clippy for default, keyboard-write, display-write, and combined features on stable Rust, and runs the same four locked test configurations sequentially on stable and Rust 1.89. A separate GUI job builds/tests with Rust 1.89 and lints with stable Rust against Ubuntu GTK development libraries. The owner reports CI is OK; its run and logs have not been independently reviewed here. CI does not validate Debian GUI packaging, desktop accessibility, a live KScreen session, or hardware behavior.

Tests are fixture/fake-backed and require no ASUS device or root. The disposable-bus test exercises D-Bus protocol behavior without contacting the system bus. Passing tests do not verify hardware behavior beyond the separately recorded, narrow GX650RX trial, nor broader daemon lifecycle coexistence or permissions. Follow the [milestones and exit gates](docs/zephyrus-duo-plan.md#7-milestones-and-exit-gates) before hardware experiments. More documentation is indexed in [docs/README.md](docs/README.md).

## Contributing

Report issues or propose small changes with the exact model, OS/kernel, and command or test result where relevant; omit serial numbers, UUIDs, and private logs. Read the [implementation plan](docs/zephyrus-duo-plan.md) before proposing hardware access or a competing writer. No separate contributing policy has been adopted.

## License

[MIT License](LICENSE) for the project, except explicitly identified GPLv2 NumberPad
integration material. The source-grounded
[`configuration.py`](integrations/numberpad/configuration.py) uses GPL-2.0-only;
its [GPLv2 license text](integrations/numberpad/COPYING) and upstream provenance
are retained separately. Extracted driver definitions also remain upstream GPLv2
derivatives, not MIT. See the [source-adoption boundaries](docs/numberpad-source-adoption.md).
The original template copyright and notice are retained in `LICENSE`.
