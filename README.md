# Zephyrus Duo keyboard backlight — Rust prototype

A Debian-first Rust project working toward safe keyboard-backlight status and control on an ASUS ROG Zephyrus Duo. The package and executable are still named `rust-cli-tool` while the product name and migration are undecided.

## Getting Started

Install a Rust toolchain that supports edition 2024 (the current code has been tested with Rust 1.99). From the repository root, run:

```sh
cargo test --locked
```

The tests use in-memory fakes and repository fixtures; they do not write to hardware. For the current executable, `cargo run --locked -- --help` shows the **legacy `lsblk` practice CLI**, not keyboard controls. See [Development / Testing](#development--testing) for toolchain notes and the [implementation plan](docs/zephyrus-duo-plan.md) for what comes next.

## Overview

The intended product is a scriptable CLI and, later, a desktop GUI for the **internal keyboard backlight**, not the Duo's displays, RGB effects, or general laptop settings. Work so far includes validated native brightness ranges, fake-backed on/off and status behavior, and fixture-tested **read-only** LED candidate inventory (levels, trigger, and parent driver). The proposed `duo-kbd` commands, GUI, device-selection policy, and production write backend **do not exist yet**.

The first investigation targets one confirmed GX650RX on Debian 12. The [read-only hardware inventory](docs/hardware-inventory.md) is **unverified for visible brightness changes**; it is not a compatibility claim for this laptop or the Zephyrus Duo family. Authorization, coexistence with the installed `asusd`, and an owner-approved hardware trial are required before production writes. See the [security and release gates](docs/zephyrus-duo-plan.md#6-security-and-authorization-gate).

## Installation

There is no end-user keyboard-backlight application or Debian package to install yet. To build the development prototype, use a Rust edition-2024-compatible toolchain and run `cargo build --locked` in this checkout. This builds the legacy executable and the developing library; it does **not** install a keyboard controller. No root privileges, ASUS daemon installation, or hardware permission changes are needed for development tests.

## Usage

```sh
cargo run --locked -- --help
```

This displays the existing `rust-cli-tool` help for a practice `lsblk --device` wrapper. Do not use it expecting keyboard status, on/off, or brightness commands. The proposed command shapes and their safety gates are documented in the [CLI contract proposal](docs/zephyrus-duo-plan.md#cli-contract-proposal); they are **not available** in the binary. Read-only inventory functions currently exist as a library API, exercised by [fixture tests](tests/led_inventory.rs), not a CLI command.

## Development / Testing

```sh
cargo build --locked
cargo test --locked
cargo clippy --all-targets --locked -- -D warnings
```

Ensure `cargo --version` resolves to a toolchain that supports edition 2024. In the recorded Zed environment, `/usr/bin/cargo` is too old; the user's rustup Cargo 1.99 works when `~/.cargo/bin` is first on `PATH`. The project-wide `cargo fmt --check` still reports pre-existing formatting in the practice code; check formatting of files you modify with `rustfmt --edition 2024 --check <files>` until the legacy code is migrated. CI currently runs only a locked build and tests on Ubuntu pull requests, not Debian, GUI, or hardware checks.

Tests are fixture/fake-backed and require no ASUS device or root. Passing tests **do not** verify visible illumination, daemon compatibility, or permissions. Follow the [milestones and exit gates](docs/zephyrus-duo-plan.md#7-milestones-and-exit-gates) before hardware experiments. More documentation is indexed in [docs/README.md](docs/README.md).

## Contributing

Report issues or propose small changes with the exact model, OS/kernel, and command or test result where relevant; omit serial numbers, UUIDs, and private logs. Read the [implementation plan](docs/zephyrus-duo-plan.md) before proposing hardware access or a competing writer. No separate contributing policy has been adopted.

## License

[MIT License](LICENSE). The original template copyright and notice are retained in that file.
