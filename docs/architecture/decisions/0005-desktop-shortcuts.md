# ADR 0005: Native KDE command shortcuts on X11

**Status: Proposed, not accepted.** No hardware validation is claimed.

## Context

The [desktop UI](0004-desktop-ui-boundaries.md) coordinates edits inside one GUI process. A KDE custom command starts a separate process, possibly while the GUI is closed. Its actions cannot rely on the GUI's pending state. The [Alpha 2 requirements](../../prd/desktop-alpha-2.md) define the exact command grammar and acceptance checks.

## Proposed decision

Let KDE Plasma on X11 own shortcut registration, conflicts and removal. Users opt in manually with the absolute path to the installed `duo-control-alpha`. Do not capture global keys, edit bindings, install a daemon or change privileges. Wayland is outside this decision.

In `desktop-alpha` only, dispatch the exact `--screenpad-brightness` forms before GTK startup. Handle `--help` locally and reject malformed requests before taking a lock or touching hardware. Only `up` and `down` authorize a single relative adjustment. Reuse the ScreenPad observation and write logic rather than simulating slider input or exposing an arbitrary level setter.

### One lock across processes

Use the same Linux abstract Unix socket address for shortcut steps, GUI brightness writes and display power operations. Binding the address acquires the lock; keep the socket open until the operation and verification finish, then close it. No filesystem lock file or message listener is needed. The lock coordinates participating writers, not external tools, and grants no hardware permissions.

- Acquire before observing the starting level. A competing bind fails busy; other lock errors also stop the action. Never wait, queue or retry automatically.
- Under the lock, require matching target and actual readings in `10..235`. Clamp only the computed ±10 step. Skip an unchanged write; otherwise verify both readings against the new level before reporting success.
- Keep conflicting actions excluded while a writer is still running. A timeout alone does not establish that a helper stopped. Do not treat an unverified write as a safe reason to repeat the step.

The launcher starts the same executable as a one-shot worker with the same validated arguments. A private process name selects the response format, not a different authorization path. On a helper timeout the worker reports uncertainty before waiting for the helper to exit. Normal GUI closure keeps the application alive during an active write. The timed display worker owns its own lock through recovery. Forced termination of a lock owner can still release the lock before its child exits; inspect actual state before retrying.

## Consequences and deferred decisions

**Key repeat.** Launching one process per press works without a resident GUI, but overlapping commands can fail busy. A future single coordinator could combine rapid presses. Define how opposite directions and bounds interact first: at 235, up then down yields 225, whereas summing the deltas would leave 235.

**Slider debounce.** A slider can schedule an absolute value, then a shortcut can finish before the timer fires. The later slider write can overwrite the shortcut even though both held the lock in turn. Consider rechecking the edit's original observation under the lock and asking the user to resolve stale edits, or routing both inputs through one coordinator.

**Settings and feedback.** KDE may hide stdout and stderr. Evaluate optional on-screen feedback for verified levels, busy responses and uncertain results. Future settings could expose feedback preferences and setup guidance without duplicating KDE's binding management.

**Power safety.** Brightness commands must not wake, disable or toggle a display. A blind or repeated power shortcut could remove the user's recovery screen. Keep power in the attended GUI; any future proposal needs target and layout checks, explicit intent, repeat protection and an independent [recovery path](../../persistent-display-recovery-contract.md). Never defer a power request until brightness work finishes.
