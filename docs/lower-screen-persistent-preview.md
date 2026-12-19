# Persistent lower-screen control: inert preview

This document describes the original planning model, not the current [desktop power controls](../README.md#use-the-desktop-alpha). The alpha can leave the lower panel disabled. Its persistent toggle does not provide the recovery guarantees proposed here.

`src/display/persistent.rs` contains only pure decision/preflight and recovery-preview models. It accepts two caller-supplied inventories, a session label, a target identity label, GUI availability, an explicit `On` or `Off` request, and a target connector name. It returns either a refusal or a **candidate** that separates the requested state from the observed state. `already_observed` means the supplied inventory already reports the request, **not** that an operation succeeded. Nothing here reads the host or writes a display, starts a worker, authorizes KScreen, or adds a GUI action.

The model refuses missing identity labels, session changes, target-identity changes (including a replaced output using the same connector), changed full layout, missing/ambiguous/disconnected targets, primary targets, missing target mode, absence or ambiguity of an enabled primary with a mode, and an Off request that would disable the last enabled output with a mode. It also refuses if the supplied GUI availability is lost, including between the two observations. The identity labels and GUI availability are **untrusted caller input**; a matching pair cannot authenticate the physical panel or establish that the GUI will remain available. The request preflight refuses a disabled target without a current mode rather than inventing a restoration mode. A candidate cannot be converted into an executable permission by this API.

The separate `recovery_preview` models an explicit `On` after a confirmed
`Off` using **three supplied observations**: enabled baseline with saved mode
and position, confirmed disabled inventory and fresh disabled inventory. It
requires unchanged session and target labels, an exact match of the two Off
inventories, a unique connected non-primary target, and exactly one usable
primary. It permits only the expected target change (enabled with mode →
disabled without mode); all other output fields must remain identical. It
returns an owned **suggestion** carrying the saved mode and position, not a
write command. Unlike the GUI preflight, it can propose recovery when the GUI
is gone; otherwise the recovery path would disappear exactly when needed.
Tests refuse missing saved mode, replacement, session change, wrong transition,
extra primary flags, a third target, and changes to any other output. A real
KScreen Off may also change priority or position; the strict comparison then
refuses rather than inferring a safe restoration.

**No persistent Off or restoration is safe to enable from these models.** A persistent switch needs a separately reviewed recovery owner independent of the GUI, including a way to restore from the visible primary screen after GUI crash/session loss, a durable ownership/intent policy for normal exit and competing KDE changes, and proof of target identity across hotplug/replacement. An automatic restore on GUI exit would also contradict an indefinite Off request unless its lifecycle is explicitly agreed. This model deliberately promises neither recovery nor completion after a GUI disappears. Even two equal snapshots cannot prevent a change after preflight: KScreen has no atomic compare-and-set here. Do not wire `Candidate` to a setter, turn it into an On/Off indicator, or silently retry on uncertainty.

The existing feature-gated KScreen watchdog restores after a bounded **three-second** GUI trial (and the CLI supports bounded timed trials); it is not a persistent recovery owner and must not be repurposed as one. [Phase 5B of the implementation plan](zephyrus-duo-plan.md#phase-5b--x11-lower-display-controls-one-owner-observed-gui-trial) keeps persistent control gated. The owner-observed timed X11 result does not validate extended Off, GUI loss, other sessions, or other models.

The [proposed independent recovery contract and failure matrix](persistent-display-recovery-contract.md) makes the unresolved owner lifecycle and refusal cases explicit. An in-memory fake owner now covers request serialization and retained records with injected readbacks; it is **not** a durable service, independently usable rescue or write implementation.

## Validation and remaining gates

Run the fake-only unit tests with `cargo +1.89.0 test --locked --lib display::persistent::tests`. They cover explicit requested/observed state, recovery from supplied saved mode after simulated GUI loss, unrelated-layout drift, target replacement, session changes, wrong On/Off transitions and unsafe/ambiguous targets. They exercise supplied values, not KScreen or hardware. The separate fake owner has **5 lifecycle tests** for prepared/retained records, uncertainty, GUI loss, restart with caller-supplied data and busy refusal. At the 2026-11-01 checkpoint, **12 focused preview tests** and the **5 owner tests**, the full locked Rust suite and library/test Clippy passed. Stable workspace rustfmt also passes. These results do not validate the host KScreen behavior, owner lifecycle or a persistent toggle. Before any live or packaged persistent control, independently review recovery and authorization, establish trusted current session/target mapping, design a write-boundary recheck and observed readback/uncertainty policy, test recovery and external drift with fakes, and obtain separate exact-host approval and acceptance for failure/lifecycle cases. This groundwork alone does not close the persistent-toggle milestone gate.
