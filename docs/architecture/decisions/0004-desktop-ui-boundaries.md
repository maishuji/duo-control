# ADR 0004: Separate desktop pages, inventory and hardware actions

- **Status:** Implemented in the working tree; proposed for acceptance
- **Date:** 2026-12-19
- **Scope:** GTK desktop application, including the inspection and trial builds

## Context

The overview and device pages need the same live controls. Recreating them for each view risks duplicate submissions and conflicting state. A refresh also changes widget values, which must not trigger writes. Finally, a slow external driver query must not stall unrelated observations. These constraints follow from [DA-01 through DA-05 and DA-09](../../prd/desktop-alpha.md#requirements-and-acceptance-criteria).

## Considered options

- Keep all callbacks in application activation. This keeps initial wiring together but makes it difficult to review which events authorize a write.
- Give each page a separate application and refresh loop. This simplifies page ownership but duplicates observations and loses coordination between brightness and display power.
- Keep one window and one set of page objects; separate presentation, observation and mutation. This preserves the shared controls and gives each device a small set of entry points.

## Decision

Use the third option. Keep the existing shared library and the capability rules in [ADR 0003](0003-duo-desktop-capabilities.md). No new daemon, privilege grant or hardware backend is introduced.

| Responsibility | Rust modules under `src/` | Invariant |
| --- | --- | --- |
| Application, navigation and dispatch | `gui.rs` | One set of pages per window. The overview changes visibility, not device ownership. |
| Core inventory and refresh coordination | `gui_inventory.rs`, `gui_refresh.rs` | Workers return data, not GTK objects. Accept each surface once per generation. Track external service queries independently. |
| Shared presentation | `gui_widgets.rs`, `gui_diagnostics.rs`, `gui_settings.rs` | Formatting observations and restoring preferences cannot issue device commands. |
| Keyboard and lower screen | `gui_keyboard.rs`, `gui_lower.rs`, `gui_brightness.rs` | Populate sliders while insensitive. Serialize submissions through shared pending state. A successful adjustment does not rebuild the page. |
| NumberPad | `gui_pad_page.rs`, `gui_numberpad.rs`, `gui_numberpad_x11.rs` | Keep mode observation separate from mutation. Reject a changed backend rather than redirecting a request to system Num Lock. |
| Touch and sketch | `gui_touch.rs`, `gui_sketch.rs` | Touch preview runs in a separate worker. The notebook demo uses only its own drawing area. |

GTK callbacks run on the UI thread. The result timer holds the pages and checks a weak window reference before dispatch. The refresh button uses a weak page reference so its handler does not retain the page graph. Feature flags determine which write handlers exist; an enabled widget is not authorization. Hardware actions still perform backend checks.

Display controls use weak references for callbacks that would otherwise retain one another. Closing the window lets the result timers release their widgets.

Manual and post-action refresh requests during brightness edits or writes coalesce into one request. The UI starts it only when the current inventory, debounce timers and writer are idle. A failed brightness operation cancels queued edits on that slider only. Power actions during debounce require a new user request; they never run later on a timer.

If a core inventory or external service thread cannot start or unwinds, it returns an error for its own generation. Missing observations cannot authorize writes. This does not impose a deadline on a worker that remains alive but stops responding.

## Consequences

The window coordinates refresh and focus while each page owns its widgets and applies observations. New controls must specify their build profile, owner, post-action verification and failure behavior. A worker timeout is not proof of cancellation. Separate X11 clients still leave a race between identity checks and writes, and the display lock cannot exclude external desktop tools.

Revisit this decision before adding background profiles or tray actions that outlive a window. Those would need an explicit lifetime for pending operations independent of the GTK pages.

## Verification

Run `make test`, `make gui-smoke` and `make test-install`. On an X11 test desktop, run the focused GTK check below. It constructs pages and exercises the slider with a fake writer without starting hardware inventory.

```sh
cargo test --locked --features desktop-alpha --bin duo-control-gui slider_keeps_latest_edit -- --ignored
```

Also compile the keyboard-only, timed-display and packaged inspection variants. These checks do not replace manual display recovery, touch positioning or keyboard accessibility acceptance on the target.
