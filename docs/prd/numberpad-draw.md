# NumberPad drawing mode (J13)

**J13 remains open (50%).** The offline model (J13a) and [local GTK simulation](../draw-canvas-prototype.md) (J13b) are implemented in the checkout, not installed. J13c.1 exercises the selected listener offline. J13c.2a/b simulate exclusive ownership and driver loss. Physical testing requires separate approval. Recognition and text insertion are outside J13.

## User goal

Draw a multi-stroke character on the physical touchpad and see it on the lower display without holding a mouse button. Lift between strokes, pause as long as needed, correct a mistake and recover the pointer without relying on the pad. Recognition of Japanese and Traditional Chinese is a later, independent step.

## J13a — offline behavior

| ID | Requirement | Acceptance example |
| --- | --- | --- |
| D1 | Require a deliberate transition from Pointer or Numeric and a clean, exclusive owner snapshot. | Held contact, owned key, pending gesture, partial frame or unconfirmed suppression refuses entry without changing mode. |
| D2 | Use one absolute contact. Draw on touch, finish on lift. | A stationary tap makes one dot. Split X/Y changes appear together on frame completion. A pause never ends a stroke. |
| D3 | Never join unrelated contacts. | Second finger, slot replacement, invalid coordinates or missing synchronization discard unfinished ink. Completed strokes survive. Ordinary frames cannot rearm drawing after loss. |
| D4 | Ordinary switching waits for lift. Emergency exit cancels ink immediately, even mid-frame. | Esc, lost focus, display loss or disconnect request recovery. Do not claim Pointer until the owner confirms all-up and restoration. Never replay a suppressed contact. |
| D5 | Keep ink in bounded process memory. | Undo removes one completed stroke. No device, service, network, disk, keyboard injection or IME access. Report capacity refusal rather than silently truncating. |

## J13b — local workspace and acceptance criteria

The `desktop-alpha` **Drawing** page labels the simulation, shows Ready or Drawing and a stroke count, and offers **Exit drawing (Esc)**, Undo (`Ctrl+Z`) and confirmed Clear outside the frame. The simulated 3:2 frame is not a physical calibration.

Acceptance checks still require direct observation:
- Show a live contact indicator and ink immediately. Do not snap, straighten or discard dots. Fit the calibrated physical surface uniformly inside the canvas; raw axis ranges alone do not establish its proportions. Offer a centered square guide, not a stretched square mapping. Check circles and squares across resize with synthetic geometries (target: within 1% before rasterization).
- Test `十`, `口`, `あ`, `が`, `永`, `學` and `體` for stroke separation, fine marks and dense components, not recognition. Preserve the ink when moving the window to another display; stop accepting input if its display disappears.
- Support keyboard-only navigation, visible focus, named controls, theme-aware high contrast and 200% text. Announce mode and actionable errors, not every point. Example: “Lift your finger to switch modes.” Test screen-reader output and keyboard escape from every state.

## J13c.1 — offline owner contract

The [synthetic listener tests](../../tests/test_numberpad_draw_owner.py) must show that Drawing bypasses normal processing, rejects ambiguous contacts and stops delivering queued frames on loss of exclusivity, client expiry or overflow. Recovery must reject a snapshot taken at or before interruption or the last discarded input. These tests do not establish operating-system pointer suppression.

The [offline replay](../draw-canvas-prototype.md#replay-handwriting-offline) must preserve every point and stroke boundary for 十, 口, が, 永 and 學 across alternating slots. If the client disappears mid-stroke, expiry must not require a client stop request or another input event. Discard incomplete ink and refuse to resume normal processing while a contact remains down.

The [Linux process trial](../draw-canvas-prototype.md#exercise-the-private-channel-on-linux) must reject unexpected peers, expired or out-of-order reports and oversized packets. A responsive user can pause without losing the session. A stalled client must not block input processing or publish a queued lift after expiry. The test owner must revoke the session independently of new input and wait for explicit recovery evidence.

## J13c.2a/b — offline ownership and driver failure

The [guardian trials](../draw-canvas-prototype.md#exercise-recovery-after-driver-loss) must distinguish driver loss from guardian loss. While the simulated grab is held, competing consumers must receive no events. If the driver crashes or stops responding, the guardian must keep the grab until a complete, fresh all-up reading, then verify release without waiting for the driver. Reject stale generations and preserve the selected slot across restarts. A lost guardian, changed device or failed release cannot establish recovery.

The [combined offline trial](../draw-canvas-prototype.md#exercise-the-three-process-runtime) must preserve all five handwriting paths through the guardian, driver and Rust session. Failure of any process must stop delivery without automatically resuming drawing. In particular, a client that resumes before a suspended driver must reject an expired lift even while the connection remains open.

## J13c.2c — candidate checks before physical acceptance

The [isolated GTK client](../draw-canvas-prototype.md#stream-synthetic-reports-into-gtk) must show incremental ink without accepting local gestures during streaming. Escape or focus loss must preserve completed ink. A separate guardian abort channel must work even when the driver and client are suspended. The integrated fixture must keep the original service stopped after pad release until the supervisor confirms both drawing processes have exited. A failed restart or stale reply must leave restoration unknown without retry. Mock handoff must refuse identity drift or input during acquisition and require both the original baseline and a fresh Pointer acknowledgement after release. The [Xvfb rescue test](../draw-rescue.md#run-the-isolated-x11-rescue-test) must demonstrate cancellation before lease expiry on Escape, transient focus loss, helper death and X server loss. The final workspace must not require a second focused window. If a local shortcut consumes Escape, the exit control must remain reachable by keyboard from the drawing area. A stalled UI must revoke drawing even while the driver responds. The minimal GTK 4 test covers shortcut interception. The [Rust workspace test](../draw-rescue.md#rust-drawing-workspace) verifies keyboard traversal, Escape, focus loss and suspension. Each interruption must discard the active stroke, preserve completed coordinates and restore editing. Neither test establishes KDE shortcut delivery. These checks do not authorize a physical run.

## J13c.3 — offline handoff acceptance

The [mock handoff](../draw-physical-trial.md#j13c3--what-the-offline-checks-prove) must reject incomplete, expired or excessive scope before stopping the owner. Any simulated motion, click, gesture, numeric output or activation during protected input must fail suppression, even if restoration succeeds. Observer loss must stop forwarding without abandoning held contacts. No grant may exceed the absolute trial deadline. Late handback, an unexpected owner or configuration drift must not produce a verified return.

## J13c.4 — source attribution and return identity

The [feasibility assessment](../draw-physical-trial.md#j13c4--source-attribution-and-driver-return) must distinguish detection from suppression for each output. A synthetic pointer positive control cannot satisfy physical acceptance. Reject a changed original instance or revision before stopping it. A returned driver must identify a new instance, the expected session and device lifetime, and a stable idle Pointer revision across both return checks. Missing evidence blocks the trial.

## J13c.5 — in-place transition acceptance

For the [preferred same-owner design](../architecture/decisions/0006-numberpad-draw.md#j13c5--integration-options), a request captured before or during drawing must not activate Numeric after Pointer returns. Reject stale configuration reads and NumLock observations without changing preferences or emitting keys. Preserve the driver instance and require fresh revisions on both transitions. A failed return must leave legacy processing blocked. These [synthetic owner tests](../../tests/test_numberpad_draw_owner.py) do not exercise installed-driver startup or shutdown.

## J13c.6 — selected driver lifecycle

The [offline lifecycle suite](../../tests/test_numberpad_draw_lifecycle.py) must reject incomplete or occupied startup, duplicate binding and replayed guardian grants. Require an explicit return from Numeric to Pointer before drawing. Reject stale reloads, block drawing after uncertain transport, and refuse queued frames as soon as retirement begins. Shutdown must retire the input resource once without claiming physical recovery.

## J13c.7a — policy process loss during a stroke

If the policy process dies mid-stroke, the guardian must stop forwarding, reject the old generation and keep the simulated grab until a complete lift and report. No event may reach another consumer before release. The [process tests](../../tests/test_numberpad_draw_process.py) cover this with a simulated pad. Loss of the guardian itself is covered below.

## J13c.7b — guardian loss during a stroke

If the guardian dies mid-stroke, no event may reach another consumer before a complete lift and report. The keeper must not read while the guardian lives, including when it is frozen. Drawing must not start without an armed keeper and must stop if the keeper dies. The [keeper tests](../../tests/test_numberpad_draw_keeper.py) and the [combined runtime](../../tests/drawing_runtime.py) use real processes and a kernel file lock. The [VM test](../draw-canvas-prototype.md#check-guardian-loss-on-a-virtual-touchpad) repeats the keeper scenarios on a virtual evdev touchpad. Release must wait for the lift report to be delivered, not only for device state to show the lift.

## J13c.7d — loss of both processes

If the guardian and keeper die together, including from lack of memory, input must stay blocked until a restarted keeper sees a complete lift. Drawing must not start unless the service manager holds its copy of the pad. A frozen process must not block the pad without a time limit, and a forced stop must return it. Removing the pad must end the session without a restart loop. A release that cannot be confirmed must never be retried, even after a restart. A new session must be refused while the last one is still being recovered. The [service tests](../../tests/draw_services_guest.py) check this with systemd in a disposable VM. A reviewed launcher, a real logout and the physical pad remain untested and block physical use.

## J13d — launcher requirements

[ADR 0007](../architecture/decisions/0007-numberpad-draw-launcher.md) describes the design. Before any installation, tests in a disposable VM must show that:

- drawing starts only on request from the active local session, and never at boot;
- the services can open the NumberPad but no keyboard or other input device;
- input stays blocked through a real logout until a complete lift, and a session never resumes after suspend;
- drawing refuses to start, or stops, when Num Lock or numeric mode is on;
- a frozen guardian, a removed pad and a driver restart end safely, without blocking the pad forever;
- repeated requests cannot keep the pad blocked;
- the pad works normally after every exit, including a forced stop and package removal, except that numeric mode may remain on after a forced stop or a ten-second wait for Num Lock;
- the pad can be recovered from the keyboard alone.

Real suspend, pad lights and tap-to-click need separate checks on the laptop.

## J13c.8 — consecutive characters

**Next character** (`Ctrl+Enter`) must empty the canvas between strokes without leaving Draw, reconnecting or sending anything to the owner. Refuse it while a finger is down. Keep exactly one previous character in memory and let Undo restore it on an empty canvas. Pressing it on an empty canvas must not discard that character. The [runtime test](../../tests/drawing_runtime.py) draws 十 then 口 in one Xvfb window. Recognition and insertion remain part of J14.

### Physical acceptance, separately authorized

Follow the [preflight and rollback checklist](../draw-physical-trial.md). Require the [owner and recovery guarantees](../architecture/decisions/0006-numberpad-draw.md) first. Demonstrate that no pointer movement, clicks, numeric keys or activation gestures leak while drawing. Verify safe recovery on crash, held contact, unplug and session loss. Measure finger-to-visible-ink latency (proposed p95 ≤ 50 ms), comfort and accuracy with the owner. Never treat synthetic results as hardware acceptance.

## Design references

An independent ergonomics review recommended this direction for simulation only. The [GNOME keyboard guidance](https://developer.gnome.org/hig/guidelines/keyboard.html) and [accessibility guidance](https://developer.gnome.org/hig/guidelines/accessibility.html) inform the control layout. [W3C guidance on dragging](https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html) helps distinguish freehand paths from commands that should not require dragging. These are design references, not a conformance claim.
