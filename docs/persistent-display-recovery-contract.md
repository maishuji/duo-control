# Persistent lower-screen control: recovery contract to validate

**Status: proposal with an in-memory fake owner, not an implemented or approved write path.** Applies first to the exact GX650RX/X11 layout already inventoried. The [inert preflight](lower-screen-persistent-preview.md) is not a recovery mechanism; the existing [three-second experiment](zephyrus-duo-plan.md#phase-5b--x11-lower-display-controls-one-owner-observed-gui-trial) is not persistent control.

## The unresolved ownership decision

An indefinite Off request survives closing the GUI, but an automatic restoration on GUI exit would cancel that request. Conversely, leaving the output disabled without a separately reachable recovery command makes a GUI crash or session failure unsafe. A timer that always restores is a **timed trial**, not indefinite Off. Do not present either as a completed persistent toggle.

A possible design to validate is one per-session owner independent of the GUI, with explicit `On` and `Off` requests, observed state rather than a blind toggle, and a rescue `On` command reachable from the still-visible primary screen. Its lifetime, startup/shutdown policy, session credentials and recovery behavior after a compositor restart must be specified and tested **before** enabling Off. A daemon merely detached from the GUI is not independent recovery if its only invocation route, authentication or saved mode disappears with the GUI/session. An Off request cannot be silently replaced by an On merely because the GUI exits; an unrecoverable session may instead require a bounded fail-safe whose semantics are disclosed as non-persistent. This is a design question, not permission to run a service.

`src/display/persistent_owner.rs` now models this ordering **in memory only**: a single instance prepares a caller-supplied record before emitting an inert Off intent, requires a separately supplied Off readback before an inert On suggestion, retains uncertain records, and refuses competing requests. A new owner can be constructed from the supplied record for fake restart tests. It has no filesystem durability, cross-process lock, KScreen writer, independently reachable endpoint, trustworthy session/target identity or recovery after a real process dies. Its `Intent` is never write authorization. It does not settle whether persistent Off can safely be offered.

## Minimum write-boundary contract (not implemented)

1. Identify one selected physical panel and one authenticated current desktop session, rather than trusting a connector name, caller label or previously saved KScreen JSON. Confirm the other display is connected, enabled and usable as a rescue surface. A cached identity or the preflight's matching labels do not prove this.
2. Serialize requests through one owner; obtain a fresh full output/mode/position inventory immediately before any write. Reject a changed session, missing or primary target, last-active output, ambiguous target, unsupported geometry, GUI-only rescue, or an unknown source of saved restoration mode. A disabled output may have no current mode because KScreen clears it.
3. Save a restoration record durably enough for the chosen owner lifecycle **before** Off, with target identity, session, mode, position and layout provenance; prevent reuse after hotplug/replacement. Specify permissions, retention and cleanup; a data file alone is not a live recovery route. If persistence of the record cannot be made safe, refuse persistent Off.
4. After the operation, read back both displays and distinguish confirmed desired state from failure or uncertainty. An error or timeout may still mean the write took effect. KScreen does not offer an atomic compare-and-set: rechecking narrows, but does not close, the race with KDE or another writer. Never blindly replay the old layout after external drift; report uncertainty and provide a separately checked rescue path from the primary screen.
5. On a later explicit On, re-identify the target and session, check that the saved mode/position remain applicable, and refuse rather than restore an unrelated or replaced panel. Restore only fields the owner can justify; verify readback. Independently assess how lower-panel touch mapping and windows behave when it is Off or returns; do not move them as an implicit side effect.

## Failure-injection acceptance before any live Off

| Case | Required observation in a disposable/fake session |
|---|---|
| GUI closed or killed after confirmed Off | Recovery request remains independently reachable, or the design is rejected as non-persistent. |
| Worker crash/restart or user session loss | No false success; restoration record and rescue policy remain coherent, or Off is refused in advance. |
| KScreen command times out after possibly applying | State is `uncertain`, readback is attempted without assuming that an error means no change; no blind retry. |
| KDE changes mode/position between preview, write or rescue | Refuse unsafe replay and surface the conflict; never overwrite a newly observed layout as if it were ours. |
| Connector reused, panel disconnected or primary changes | Refuse Off/On until identity and a usable primary rescue surface are re-established. |
| Two simultaneous GUI/shortcut/CLI requests | Exactly one owner serializes them; no blind double-toggle or second writer. |
| Saved mode missing after Off | Do not infer it from the disabled output; separately validated restoration evidence is needed. |

After isolated tests, the exact-host acceptance still needs an independently demonstrated rescue path, owner-observed On/Off/readback, and bounded failure/lifecycle trials with separate consent. No such trial has been run for persistent control. If these gates cannot be met, expose only the already bounded, explicitly timed action and mark persistent Off unavailable; do not silently increase a milestone score.
