# ADR 0003: Capability-driven ASUS Duo desktop application

- **Status:** Accepted product direction; additional model support and privileged service deferred
- **Date:** 2026-10-17
- **Scope:** One Rust/GTK desktop application for ASUS Duo laptops, starting with the recorded GX650RX on Debian 12 KDE/X11

## Desktop application update — 2026-12-19

[ADR 0004](0004-desktop-ui-boundaries.md) describes how the [desktop alpha requirements](../../prd/desktop-alpha.md) map to individual GTK pages and shared refresh coordination. The original decision to isolate capabilities remains in effect. The table below describes the original baseline, not the current alpha feature list.

| Current alpha surface | Selected route | Remaining verification |
| --- | --- | --- |
| Keyboard | Guarded `asusd` request with readback | Restart and coexistence checks on the target |
| Lower display | User-session KScreen, separate timed and persistent controls | Recovery after termination and changes by external desktop tools |
| ScreenPad brightness | Existing non-interactive permission for the fixed backlight path; no permission installed by the app | Independently enforced range and safe recovery from late completion |
| NumberPad | Compatible D-Bus service, or explicit system Num Lock consent when the service is absent | Physical input, driver disagreement and external keyboard effects |
| Finger touchscreen | Session-only X11 calibration preview for one active output | Device lifetime, external changes and independent restoration across the target matrix |

## Context

The owner wants one desktop application that brings together model-specific ASUS Duo functions, not separate applications for the keyboard, lower screen, and NumberPad. Today the optional GTK GUI displays read-only keyboard, touchpad, and KScreen observations. An experimental build can temporarily disable the lower output for three seconds on the recorded X11 layout; its default brightness slider is disabled. One bounded root-only ScreenPad brightness increase/restoration was visibly confirmed, but it does not authorize or validate a normal-user GUI slider. The [model/surface matrix](../../support-matrix.md) records exact-configuration evidence rather than family-wide compatibility.

Different surfaces already have different owners and permission boundaries. The selected v0.1 keyboard writer is the existing `asusd` Aura service ([ADR 0001](0001-keyboard-write-authorization.md)); KScreen configuration belongs to the desktop session; the ScreenPad backlight is root-owned in the recorded configuration, while systemd logind exposes a possible foreground-session setter whose live behavior and safe recovery are unverified. The installed external NumberPad user service is usable after the owner's long-touch interaction, but Duo Control has no validated NumberPad control protocol. A single privileged daemon for all four would duplicate or compete with existing owners.

## Decision

Keep one unprivileged Rust/GTK GUI and a shared library usable by both GUI and CLI. Model *capabilities per exact model, hardware surface, and session*, not one global “ASUS Duo supported” flag. Each observation should distinguish candidate identity, evidence and its limits, available action, authorization path, observed state, and an actionable reason when unavailable or ambiguous. A physically observed effect on one unit must not automatically enable its widget or another model's backend.

Use one selected writer per surface, with no automatic fallback after denial, timeout, drift, or ambiguity:

| Surface on the recorded GX650RX | Original route (2026-10-17) | Original gate |
| --- | --- | --- |
| Keyboard brightness | Existing guarded `asusd` Aura adapter, not a new helper | Broader exact-host lifecycle/coexistence and GUI acceptance; installed bus policy is broader than brightness-only. |
| Lower display layout | KDE KScreen in the user's desktop session, not root | Timed trial only; persistent Off requires its own recovery owner and lifecycle acceptance. |
| Lower physical backlight | Read-only `asus_screenpad` observation; no GUI writer | Compare normal-user logind authorization/effect and rollback against a separately reviewed ScreenPad-specific privileged transaction owner; validate a safe slider range. |
| NumberPad | Read-only touchpad metadata and loaded external user-service status in Duo Control; existing service owns behavior, and its health does not establish pad activation | Do not start a competing writer without a verified protocol, coexistence, restoration, and separate owner approval. |

Polkit is an **authorization mechanism**, not a device backend or a guarantee of rollback (see the installed `polkit(8)` manual for its authority/mechanism distinction). If an exact surface cannot be served safely through an existing authorized interface, design a separate narrow privileged service, review its sender-bound authorization and action policy, and package it only after fake/disposable-environment and exact-host gates. Such a service must independently enforce device identity, allowed operations and levels, bounded calls, readback, and recovery; the GUI must never run as root or accept arbitrary client-supplied sysfs paths. Do not install a universal root daemon or a Polkit rule now. A per-operation `pkexec` prompt is a poor default for a slider; authorization and release-on-apply behavior need their own usability and security review. A user-session service may own session-specific recovery but does not acquire root privileges merely by existing.

Keep the package structure simple: one shared Rust library plus separate CLI and opt-in GUI binaries. Introduce an independent system service or a workspace split only when a validated capability actually requires that boundary. Unknown models or missing dependencies remain observable or unavailable with a reason; they do not cause probing writes or substitution of another backend.

## Alternatives and reasons

- **Run the entire GUI as root:** rejected; it elevates GTK, its dependencies, and session integration without resolving device identity or recovery.
- **Route every operation through Polkit or one monolithic system daemon:** rejected; keyboard and KScreen already have different owners, and a broad privileged interface enlarges attack surface.
- **Use only logind for every backlight:** rejected as a general rule; the installed upstream v252 interface is per device, but ScreenPad permission, driver effect, and independent rollback have not been established on this Debian build. Delayed/coalesced requests can invalidate a naive rescue timer.
- **Use `pkexec` for each slider movement:** rejected as default UX and not a substitute for a fixed-target, recoverable backend.
- **Build separate GUIs for each Duo model:** rejected; share the user experience and state vocabulary while leaving model/surface implementations distinct.

## Validation and next decision gates

1. Define typed, read-only capability results and fake-test GX650RX, unknown model, ambiguity, missing service/session, permission denial, and external changes. Preserve the existing CLI and read-only GUI behavior.
2. Present a per-surface capability/status view in the GUI, with no new default write controls. Test error reasons, stale refresh responses, keyboard navigation, and target KDE/X11 usability.
3. Add each write control only after its own selected backend, authorization, recovery, and owner-observed exact-host acceptance. A three-second timed action is not a persistent switch; a single ScreenPad increase is not a tested slider range.
4. Before any ScreenPad-specific service/Polkit installation, write a focused authorization ADR and independently review sender identity, permission policy, narrow API, bounded transaction/rollback behavior, competing-writer handling, and Debian install/upgrade/remove. Request separate explicit approval for privileged installation and live hardware writes. No such approval is implied by this ADR.
5. Add another exact model only after separate discovery and per-surface validation; update the [matrix](../../support-matrix.md). Do not describe a whole product family as supported from this unit's evidence.

The [implementation plan](../../zephyrus-duo-plan.md#phase-5a--build-a-capability-driven-duo-desktop-foundation) tracks the ordered GUI work. This decision changes no hardware, service, package, or permissions.
