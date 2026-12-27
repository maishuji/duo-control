# ADR 0006: Route drawing through the existing NumberPad event owner

**Status:** Proposed for physical integration. J13a models the [drawing contract](../../prd/numberpad-draw.md) using synthetic input only.

## Decision

Keep acquisition, drawing policy and rendering separate. The existing physical event owner must arbitrate Pointer, Numeric and Draw. Never add a parallel input reader in GTK. The Rust simulator accepts typed Type-B events, not device paths or commands. It models what the owner must guarantee, not an authorization mechanism or a deployed driver. The existing `Canvas` owns bounded, normalized strokes. GTK will read that model without deciding whether a hardware mode is safe.

An ordinary pointer drag cannot provide absolute pad mapping. Disabling tap-to-click alone still permits pointer motion. A second reader cannot suppress legacy numeric output or coordinate recovery. A single owner must therefore route input **before** gesture, inactivity, key and pointer effects, including concurrent configuration and NumLock producers. Keep client delivery bounded and outside the mutation lock. A lost frame or expired client lease must invalidate the session, never block the driver waiting for GTK.

## Source review

The [previous driver review](../../numberpad-control-interface.md) and [controlled integration](../../numberpad-driver-integration.md) remain the provenance references. A static comparison on 2026-12-27 found a local activation-timeout change in the installed source; excluding that change reproduced the earlier fingerprint. The event listener was unchanged. Do not relax the controlled source fingerprint or distribute the local patch. The source on disk does not prove which code is in memory.

The reviewed listener updates X and Y independently and runs activation logic. Its grab path can log failure without confirming exclusivity. Its dropped-event path synchronizes the virtual output, not the physical contact state. The controlled wrapper (`integrations/numberpad/controlled_source.py` and `controlled_driver.py`) is the candidate boundary, not a deployable DRAW backend. Reuse its identity, contact and gesture checks. Require verified pointer suppression, explicit restoration of owned settings and an independent emergency exit before any physical trial.

## Event and recovery contract

- A new simulated session starts in Pointer. The owner supplies a coherent all-up snapshot with no keys, pending gesture or incomplete frame. Draw also requires confirmed suppression. These are simulated facts, not permission to access a device.
- Follow [Linux Type-B semantics](https://docs.kernel.org/input/multi-touch-protocol.html): retain the selected slot, bind a nonnegative tracking ID to it, and treat `-1` as release. Accept only one contact. Require a complete initial position; an adapter must reconstruct omitted unchanged axes from trustworthy state or refuse. Never carry coordinates across contact identities. Publish at most one coherent point per `SYN_REPORT`.
- On ambiguous input, interrupt only unfinished ink. On `SYN_DROPPED`, [discard through the next report and query authoritative state](https://docs.kernel.org/input/event-codes.html). The simulator consumes no further events in recovery. A future adapter must attest drainage and a fresh identity-bound snapshot, including all tracking IDs, slot and applicable touch state. Never infer recovery from silence.
- Emergency exit, loss of focus, device, display or client must stop drawing immediately. Keep held input suppressed until verified release. Only an explicit restoration acknowledgement returns to Pointer. Never automatically resume Draw. Physical restoration must work without the GUI, including when it crashes. If unconfirmed, report uncertainty.

## Boundaries

J13a specifies an in-memory contract, not a wire protocol. Before IPC, decide peer authorization, device/session generation, sequence checks, bounded backpressure, stale-message rejection and independent lease expiry. No raw contact logging or persistence. A recognizer can consume completed ink later without owning the pad; no IBus or Fcitx dependency is needed now.

Run `cargo test --locked --offline --lib draw::` for fixture coverage. UI accessibility, physical geometry, permissions, actual suppression and recovery require separate evidence.
