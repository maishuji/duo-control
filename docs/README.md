# Documentation

This project is a Debian-first Zephyrus Duo keyboard-backlight application prototype, migrated from a Rust `lsblk` practice CLI. The binary offers read-only `devices` inventory and `status` commands. The library has an unvalidated `asusd` Aura brightness adapter, but the CLI does not invoke it. Candidate identity remains unverified; there is no brightness-control CLI, GUI, or validated hardware-write support. Start with the [project README](../README.md) for safe build and usage instructions.

## Reading paths

- **Understand the project and its gates:** [Implementation plan](zephyrus-duo-plan.md) — intended scope, architecture, proposed CLI/GUI behavior, security constraints, testing, and release milestones. Implemented work is distinguished from proposals.
- **Check the exact target evidence:** [GX650RX hardware inventory](hardware-inventory.md) — dated read-only observations from Debian 12, with explicit limits. Do not treat the LED's presence as proof that writes change visible lighting.
- **Review the write-path decision:** [Keyboard brightness authorization ADR](architecture/decisions/0001-keyboard-write-authorization.md) — compares the existing `asusd` interface, a scoped helper, and keeping the product read-only. The current decision is to remain read-only; write support is not authorized.
- **Coordinate specialist work:** [Agent-team proposal](agent-team.md) — optional roles, TDD handoffs, and review responsibilities; not an installed set of agents.

For development today, run `cargo test --locked` with an edition-2024-compatible toolchain. Tests use fakes and repository fixtures, not host `/sys` writes. Hardware authorization, identity, `asusd` coexistence, and a controlled owner-approved trial remain future gates; see [security and authorization](zephyrus-duo-plan.md#6-security-and-authorization-gate).
