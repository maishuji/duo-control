# Duo Control documentation

Start with the [installation instructions](../README.md#installation) or [usage guide](../README.md#usage). The [build comparison](../README.md#overview) describes which commands can change device state. Older investigation reports describe specific revisions, not guarantees about the current GUI.

For current scope and acceptance checks, see the [desktop alpha PRD](prd/desktop-alpha.md). The [desktop UI decision](architecture/decisions/0004-desktop-ui-boundaries.md) maps those requirements to the Rust modules and test commands.

See [Desktop Alpha 2: KDE shortcuts on X11](prd/desktop-alpha-2.md) for manual setup and ScreenPad brightness acceptance criteria. The first command implementation is available for review; live shortcut acceptance is pending.

## Hardware and recovery

| Question | Reference |
| --- | --- |
| Which laptops and interfaces have been inspected? | [Model matrix](support-matrix.md) and [GX650RX observations](hardware-inventory.md) |
| What happens if a display change fails? | [Persistent power preflight](lower-screen-persistent-preview.md) and [proposed recovery contract](persistent-display-recovery-contract.md) |
| How are touch coordinates mapped? | [Original routing planner](touch-routing-preview.md) and [X11 session investigation](x11-session-observation.md) |
| How is the NumberPad controlled? | [Driver interface review](numberpad-control-interface.md) and [controller prototype](numberpad-controller-prototype.md) |

The desktop alpha implements a subset of the recovery designs. The designs are not evidence that every failure mode has been tested. Wayland support is deferred.

## Build and test

- [Desktop alpha installation](../README.md#desktop-alpha) — user-local installation, runtime dependencies and removal.
- [CLI package](cli-packaging.md) and [GTK development package](gui-debian-package.md) — separate Debian build and inspection workflows.
- [GUI smoke tests](gui-smoke-tests.md) — isolated D-Bus and X11 accessibility checks.
- [NumberPad integration workbench](numberpad-driver-integration.md), [source adoption](numberpad-source-adoption.md) and [candidate release policy](numberpad-candidate-release-policy.md) — upstream licensing, fixtures and distribution limits.

## Architecture decisions

1. [Keyboard brightness authorization](architecture/decisions/0001-keyboard-write-authorization.md)
2. [Display helper identity](architecture/decisions/0002-display-helper-identity.md)
3. [Capability-driven desktop UI](architecture/decisions/0003-duo-desktop-capabilities.md)
4. [Desktop pages, inventory and hardware actions](architecture/decisions/0004-desktop-ui-boundaries.md)
5. [Native KDE command shortcuts on X11](architecture/decisions/0005-desktop-shortcuts.md) — proposed, not accepted.
6. [NumberPad drawing ownership and recovery](architecture/decisions/0006-numberpad-draw.md) — proposed; [integration options](architecture/decisions/0006-numberpad-draw.md#j13c5--integration-options) and simulation only.
7. [NumberPad drawing launcher](architecture/decisions/0007-numberpad-draw-launcher.md) — approved for VM work only; not implemented.

## Plans and investigations

These documents record design work, earlier tests and proposals. They are not setup instructions.

- [Project implementation plan](zephyrus-duo-plan.md) and [review roles](agent-team.md)
- [NumberPad implementation plan](numberpad-implementation-plan.md) and [Wayland service investigation](numberpad-wayland-service-recovery.md)
- [NumberPad drawing requirements](prd/numberpad-draw.md) — interaction, accessibility and physical acceptance criteria.
- [Try Drawing in the local desktop alpha](draw-canvas-prototype.md) — GTK simulation and offline process tests, not physical NumberPad input.
- [Draw rescue console](draw-rescue.md) — focused pseudoterminal tests and limits of keyboard abort on KDE X11.
- [Physical drawing trial: preflight and rollback](draw-physical-trial.md) — XI2 source checks, driver return, prerequisites and stop conditions; trial blocked.
- [Handwriting input investigation](handwriting-ime-investigation.md)
