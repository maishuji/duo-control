# Documentation

Duo Control is an independent Linux project whose long-term goal is to support keyboard backlighting, numpad behavior, and Duo secondary screens across ASUS Duo laptops. Current implementation is read-only keyboard LED discovery/status and touchpad metadata inventory, initially investigated on one Zephyrus Duo GX650RX. Zenbook Duo and other models are not yet validated. The `asusd` adapter remains disconnected from CLI controls. Start with the [project README](../README.md) for safe build and usage instructions.

## Reading paths

- **Understand the project and its gates:** [Implementation plan](zephyrus-duo-plan.md) — intended scope, architecture, proposed CLI/GUI behavior, security constraints, testing, and release milestones. Implemented work is distinguished from proposals.
- **Check per-model coverage:** [ASUS Duo model and hardware-surface matrix](support-matrix.md) — read-only evidence and validation status for each model/surface pair; unknowns are not presented as unsupported.
- **Check the exact target evidence:** [GX650RX hardware inventory](hardware-inventory.md) — dated Debian 12 observations, a bounded owner-confirmed keyboard-brightness test, authorized external-driver recovery, and limited NumberPad usability, with explicit limits. The installed ASUS path is hardware-validated for one dim-and-restore operation; the Duo Control adapter is not.
- **Review the write-path decision:** [Keyboard brightness authorization ADR](architecture/decisions/0001-keyboard-write-authorization.md) — selects compatible pre-existing `asusd` as the only v0.1 writer and rejects helper/sysfs/subprocess fallbacks. The current application remains read-only until its software and exact-host gates pass.
- **Coordinate specialist work:** [Agent-team proposal](agent-team.md) — optional roles, TDD handoffs, and review responsibilities; not an installed set of agents.

For development today, run `cargo test --locked` with an edition-2024-compatible toolchain. Tests use fakes and repository fixtures, not host `/sys` writes. Exact-host identity and one installed-path brightness transition are established; isolated D-Bus tests, lifecycle/coexistence evidence, and a separately approved Duo Control adapter trial remain future gates. See [security and authorization](zephyrus-duo-plan.md#6-security-and-authorization-gate).
