# Duo Control for ASUS Duo laptops on Linux

An independent Rust project for ASUS Duo laptops on Linux. The long-term goal is to provide controls for keyboard backlighting, numpad behavior, and Duo secondary screens across supported models. Current functionality is read-only keyboard discovery and status; no model-wide support or hardware-write support is claimed.

## Getting Started

Install Rust 1.89 or newer (the declared minimum is tested with the locked dependencies). From the repository root, run:

```sh
cargo test --locked
```

The tests use in-memory fakes and repository fixtures; they do not write to hardware. The executable currently has read-only `devices` inventory and `status` commands; it does not control brightness. See [Usage](#usage), [Development / Testing](#development--testing), and the [implementation plan](docs/zephyrus-duo-plan.md).

## Overview

The long-term product is a scriptable CLI and, later, a desktop GUI for ASUS Duo laptops, including keyboard backlighting, numpad behavior, and the Duo secondary screen. Each model and hardware surface will need separate validation; see the [model and hardware-surface matrix](docs/support-matrix.md). Current work remains read-only: fixture-tested LED inventory, `devices` and `status` commands, plus an unvalidated `asusd` Aura adapter that is not connected to the CLI. Candidate identity remains unverified; no hardware write has been tested.

The first investigation targets one confirmed Zephyrus Duo GX650RX on Debian 12. The [read-only hardware inventory](docs/hardware-inventory.md) is **unverified for visible brightness changes** and does not establish compatibility even for this configuration. Zenbook Duo and other ASUS Duo models are future, separately validated targets. The accepted current policy is read-only; revisit the [security and authorization gates](docs/zephyrus-duo-plan.md#6-security-and-authorization-gate) before any production write.

## Installation

There is no end-user Duo Control application or Debian package to install yet. To build the development prototype, use Rust 1.89 or newer and run `cargo build --locked` in this checkout. This builds the read-only CLI and developing library; it does **not** install a hardware controller. No root privileges, ASUS daemon installation, or hardware permission changes are needed for development tests.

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
