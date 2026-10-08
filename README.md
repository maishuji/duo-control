# Zephyrus Duo keyboard backlight — Rust prototype

A Debian-first Rust project working toward safe keyboard-backlight status and control on an ASUS ROG Zephyrus Duo. The package and executable are still named `rust-cli-tool` while the product name and migration are undecided.

## Getting Started

Install Rust 1.89 or newer (the declared minimum is tested with the locked dependencies). From the repository root, run:

```sh
cargo test --locked
```

The tests use in-memory fakes and repository fixtures; they do not write to hardware. The executable currently has read-only `devices` inventory and `status` commands; it does not control brightness. See [Usage](#usage), [Development / Testing](#development--testing), and the [implementation plan](docs/zephyrus-duo-plan.md).

## Overview

The intended product is a scriptable CLI and, later, a desktop GUI for the **internal keyboard backlight**, not the Duo's displays, RGB effects, or general laptop settings. Work so far includes validated native brightness ranges, fake-backed on/off behavior, fixture-tested **read-only** LED inventory, a read-only `status` command that refuses zero or multiple candidates, and an unvalidated library adapter for the installed `asusd` Aura brightness property. Candidate identity remains unverified; no CLI command invokes the adapter, and no hardware write has been tested.

The first investigation targets one confirmed GX650RX on Debian 12. The [read-only hardware inventory](docs/hardware-inventory.md) is **unverified for visible brightness changes**; it is not a compatibility claim for this laptop or the Zephyrus Duo family. Authorization, coexistence with the installed `asusd`, and an owner-approved hardware trial are required before production writes. See the [security and release gates](docs/zephyrus-duo-plan.md#6-security-and-authorization-gate).

## Installation

There is no end-user keyboard-backlight application or Debian package to install yet. To build the development prototype, use a Rust edition-2024-compatible toolchain and run `cargo build --locked` in this checkout. This builds the read-only CLI and developing library; it does **not** install a keyboard controller. No root privileges, ASUS daemon installation, or hardware permission changes are needed for development tests.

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

`status` refuses to choose when there are zero or multiple candidates. With one candidate, it reports read-only evidence and marks identity as unverified; one matching LED name is not proof that it is the internal keyboard. The CLI does not provide `on`, `off`, or brightness-setting commands.

## Development / Testing

```sh
cargo fmt --all -- --check
cargo build --locked
cargo test --locked
cargo clippy --all-targets --locked -- -D warnings
```

Ensure `cargo --version` resolves to a toolchain that supports edition 2024. In the recorded Zed environment, `/usr/bin/cargo` is too old; the user's rustup Cargo 1.99 works when `~/.cargo/bin` is first on `PATH`. `cargo fmt --all -- --check` now passes locally. CI runs formatting, Clippy, a locked build, and tests on stable Rust, plus locked tests on Rust 1.89. It does not yet validate Debian, GUI, or hardware behavior.

Tests are fixture/fake-backed and require no ASUS device or root. Passing tests **do not** verify visible illumination, daemon compatibility, or permissions. Follow the [milestones and exit gates](docs/zephyrus-duo-plan.md#7-milestones-and-exit-gates) before hardware experiments. More documentation is indexed in [docs/README.md](docs/README.md).

## Contributing

Report issues or propose small changes with the exact model, OS/kernel, and command or test result where relevant; omit serial numbers, UUIDs, and private logs. Read the [implementation plan](docs/zephyrus-duo-plan.md) before proposing hardware access or a competing writer. No separate contributing policy has been adopted.

## License

[MIT License](LICENSE). The original template copyright and notice are retained in that file.
