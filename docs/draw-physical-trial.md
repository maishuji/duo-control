# GX650RX X11 NumberPad drawing trial: preflight and rollback

**NO-GO — physical drawing is not authorized or ready.** Leave the installed driver in
control. This checklist describes a future attended trial, not a launch method.
[ADR 0006](architecture/decisions/0006-numberpad-draw.md) describes the
[combined offline trial](draw-canvas-prototype.md#exercise-the-three-process-runtime).
The [isolated GTK trial](draw-canvas-prototype.md#stream-synthetic-reports-into-gtk)
shows synthetic ink arriving in a mapped window. It does not demonstrate
physical suppression, safe release or native X11 presentation.

## Evidence available before preflight

- The guardian handles a synthetic Escape byte, malformed input or loss of the
  dedicated pipe independently of GTK and the driver. The pipe is not connected
  to a physical keyboard. No global shortcut has been registered.
- The [rescue console fixture](draw-rescue.md) models a focused terminal with a
  private pseudoterminal (PTY). A synthetic Escape byte requests abort; pipe
  closure signals failure. Both revoke Draw. Losing focus does **not** close
  the pipe: GTK may take focus or KDE may intercept Escape. The fixture proves
  neither physical key delivery nor recovery after session loss. A frozen helper
  cannot enforce its own deadline, so the independent guardian lease is required.
- The [isolated X11 test](draw-rescue.md#run-the-isolated-x11-rescue-test)
  verifies synthetic Escape, transient focus loss, helper death and server loss
  before lease expiry. A simplified GTK 4 canvas also tests local
  shortcut interception and UI stalls. The [Rust Drawing page](draw-rescue.md#rust-drawing-workspace)
  also passes keyboard cancellation, focus loss and suspension on Xvfb.
  KDE shortcut delivery and real device restoration remain unverified.
- The [one-shot handoff](../integrations/numberpad/draw_trial.py) runs in the
  combined offline fixture with an opaque handle and injected service operations. It checks
  release, trial process exit, the original baseline and a fresh Pointer acknowledgement. It cannot
  launch a physical trial. No system service adapter is provided.
- A failed handoff or uncertain release requires independent intervention.
  The tests deliberately refuse to restart a possibly competing service.

### Installed driver audit (2026-12-27)

The prior audit compared these `numberpad.py` files on disk:

- Installed `/usr/share/asus-numberpad-driver/numberpad.py` — SHA-256
  `8a3cf44914e39160a61f399d49956d61d01bfaa5d7788a4db80308143b6806cd`.
- Pinned upstream commit `0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2` — SHA-256
  `c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f`.

The only difference was in software activation (installed lines 1867 and
1882–1887): it resets the idle timestamp under `idle_lock` and cancels idle
mode. Reversing those edits in memory reproduced the pinned upstream hash.
The listener was unchanged. The upstream pin remains unchanged.

The driver logs grab errors, so a return from the grab call is not a reliable
acknowledgement of exclusive ownership. Require independent proof of suppression
and release. The file comparison does not identify code loaded by a running process.

## J13c.3 — what the offline checks prove

Run `python3 -B -m unittest discover -s tests -p test_numberpad_draw_trial.py`
from the repository root. The [fixture](../tests/test_numberpad_draw_trial.py)
uses five in-memory counters, not X11 or kernel observers. Synthetic positive
controls exercise each counter before handoff and after return. A stale reply,
observer failure or counter change revokes drawing. Recovery continues, but a
successful return never erases a suppression failure. The [runtime test](../tests/drawing_runtime.py)
injects numeric leakage during both Draw and quarantine.

The mock scope binds a principal, session, device lifetime, service and build
identities, configuration, restart policy and exact permitted operations.
It grants no OS rights. The model requires at least 35 seconds of remaining
scope at admission: at most 30 seconds for drawing and five for verified return
after handle closure. A held contact may delay release beyond the scope. Never
force release or restart under expired authority. Late evidence leaves recovery
unknown. These checks assume nonblocking injected operations, not a real service
manager with guaranteed response times.

## J13c.4 — source attribution and driver return

**Decision: do not launch a physical trial.** On 2026-12-28 the isolated
[XI2 test](../tests/test_numberpad_draw_xi2.py) observed a synthetic pointer
through X Input Extension 2 (XI2). It selected the XTEST pointer by its current
ID, not the master pointer or a keyboard. It saw `RawMotion`, `RawButtonPress`
and `RawButtonRelease` with the expected device and source. This shows detection,
not suppression. Neither a device ID nor this test identifies the real touchpad.

From the repository root, with the [Xvfb prerequisites](draw-rescue.md#run-the-isolated-x11-rescue-test)
plus `xinput` and `stdbuf`, run:

```sh
DUO_DRAW_X11_LAB=1 PYTHONPATH=tests python3 -B -m unittest -v test_numberpad_draw_xi2
```

Expect two tests. The live part creates its own authenticated Xvfb server and
private bus. It requires a positive motion event before injecting a synthetic
click. The parser is specific to this lab's `xinput` format. Unknown sources,
conflicting device fields and incomplete releases cannot establish success.
Do not point this test at the desktop. For any future observer, invalidate
attribution on device removal, remapping, hierarchy change or observer loss.

| Output | Available evidence | What still blocks physical use |
| --- | --- | --- |
| Motion | Positive XTEST raw motion | Bind the physical parent and lifetime to the current XI2 source; account for cursor motion from other devices. |
| Click | Positive XTEST press and release | Verify the physical button and tap-to-click paths. A raw button pair does not prove a tap was delivered or suppressed. |
| Gesture | Mock counter only | Establish coverage for scrolling, swipes and desktop actions. Pointer events alone cannot account for KWin actions. |
| Numeric key | Mock counter only | Verify the virtual NumberPad output boundary independently of the physical keyboard. No desktop-wide key collection. |
| Activation | Mock counter and synthetic listener checks | Require explicit driver evidence that legacy activation stayed blocked. XI2 silence cannot reveal internal mode changes. |

### Temporary owner decision

Reuse the [dispatcher](../integrations/numberpad/dispatcher.py) instance and
revision semantics, not a configuration-file toggle. The candidate
[bus endpoint](../integrations/numberpad/bus_endpoint.py) does not establish
that the installed driver implements this interface or can acknowledge physical
ownership. See the [control interface assessment](numberpad-control-interface.md).

1. Before stopping anything, require a reviewed return path. Bind the exact
   original runtime instance and generation to the approved baseline. Refuse
   drift before relinquishment and any surviving owner after it.
2. A future supervisor would run a single temporary owner with no automatic
   restart, using the existing guardian and detached reports. Require fresh
   suppression, idle contacts, an activation fence and independent rescue
   evidence before drawing. Never install a replacement or start a second reader.
3. After verified release and process exit, challenge the returned owner. Require
   a **new instance**, the same session, device and lifetime, idle Pointer mode,
   and a matching instance and generation before and after the output controls.
   Generation zero is valid on a new instance. A stale or changed reply means
   recovery unknown, not permission to retry.

The [mock handoff](../integrations/numberpad/draw_trial.py) exercises identity
checks, not a service manager. The reviewed installed interface does not
establish the required return acknowledgement. Do not stop the original owner.
The [integration comparison](architecture/decisions/0006-numberpad-draw.md#j13c5--integration-options)
therefore prefers a future in-place transition. That would retain the same
runtime instance, unlike the temporary restart described above. Neither path
is authorized. Loss of every acquisition holder remains a separate blocker:
closing the last reference can release a grab while a finger is still down.

## J13c.6 — stop if the guardian dies during contact

The [guardian-loss test](../tests/test_numberpad_draw_guardian.py) closes the final simulated grab reference while a contact is held. Motion, lift and the report reach a competing consumer. The old generation is rejected, but that cannot undo the leak. A passing test reproduces the failure; it does not prove containment.

The [J13c.7b keeper](architecture/decisions/0006-numberpad-draw.md#j13c7b--guardian-loss) contains this failure on the bench by holding a dormant reference to the same open file. A [disposable VM](draw-canvas-prototype.md#check-guardian-loss-on-a-virtual-touchpad) confirms this on a virtual evdev touchpad, not on the physical pad or its driver. The [J13c.7d services](architecture/decisions/0006-numberpad-draw.md#j13c7d--loss-of-both-processes) also contain the loss of both processes in that VM. They are not an installable launcher.

**Do not start a physical trial.** First provide a reviewed launcher with these protections and a verified all-up return with the real driver. A restart, expired lease or clean driver shutdown is not sufficient.

## Evidence required for a future attended run

| Phase | Independent evidence needed |
| --- | --- |
| Before handoff | Confirm the owner and session, then demonstrate ordinary pointer motion and clicks. Establish that each output observer can detect its channel without collecting unrelated input. |
| Draw and quarantine | Correlate actual owner-side contacts and report boundaries with continuous, source-attributed observations of motion, clicks, gestures, virtual numeric output and activation. Require zero leakage, including through the final lift. |
| After return | Confirm a single original owner, matching settings and a fresh Pointer acknowledgement. Verify real pointer movement and clicks, no stray numeric keys or gestures, and continued observer health. |

A stationary pointer alone proves nothing. Missing events, ambiguous source
attribution, stale observations or silence without confirmed contacts cannot
pass. Record only outcomes and aggregate counts. Do not add a second pad reader,
monitor unrelated keyboard input or trigger numeric output to test an observer.
If a channel cannot be checked within the approved scope, stop before handoff.

## Preflight — stop at the first missing proof

1. **Agree on scope.** Obtain explicit owner approval for the exact build,
   session, time limit, device access, temporary service handoff and restoration.
   List permitted settings and failure cases. Do not infer permission to inject
   faults, unplug hardware, write I²C or emit virtual keys. Require least
   privilege; no root GUI, new groups, permission changes or persistent rules.
2. **Bind identity.** Confirm GX650RX, the active local user's native X11 session
   and the intended lower display. Match `ASUE140F:00 04F3:31F7 Touchpad` by
   physical parent, touchpad capabilities, sysfs and device-node lifetime, and
   current XInput mapping. Exclude sibling Mouse/Keyboard, virtual NumberPad and
   lower-screen touch. Never reuse [recorded IDs](hardware-inventory.md).
3. **Resolve source drift.** Compare the [installed driver](numberpad-control-interface.md),
   unit launch target, running process and proposed build against the
   [reviewed source](numberpad-driver-integration.md). Require reviewed provenance
   for both trial and return path; never weaken the pin or distribute the patch.
4. **Record the baseline.** Identify the sole driver, service activity and
   restart policy, `gx551` configuration, idle Pointer mode, current X11 device
   enablement and tapping values, and observed movement and clicks. Refuse
   competing owners, automatic reacquisition or an unverifiable baseline.
5. **Rehearse escape before acquisition.** Demonstrate a keyboard-only abort
   reaching the guardian without the pad, GTK focus or a responsive driver.
   Verify independent lease expiry without further input and a separate rescue
   console usable after session loss. Agree who handles unknown recovery.
   Canvas Esc alone is insufficient.

## Temporary launch and stop criteria

Only after review of a concrete launcher and rollback path, use one time-limited,
non-restarting run. Confirm the installed owner has relinquished control before
acquisition. Do not install or replace files, edit configuration, enable units
or add autostart. Keep raw contacts and ink out of logs and persistent storage.

The guardian must hold the only device client throughout recovery. Only the
keeper may share that client, without reading while the guardian lives. Pass detached
reports to the driver, never a duplicate descriptor or a second GTK reader.
Require drained, complete all-up state, no owned keys or pending gestures,
verified exclusive suppression and a matching driver acknowledgement before
Draw. Input during acquisition cancels entry. Disabling tapping is not suppression.

**Abort immediately** on request, deadline, pointer motion, click, numeric or
activation leakage, ambiguous contact, dropped report, overflow, stale lease,
loss of focus, display, session, peer, device identity or exclusivity. Do not
wait for lift to cancel drawing.

## Rollback — also on normal completion

1. Revoke the session generation. Discard queued reports and unfinished ink;
   never replay input. Even if the driver dies, keep the guardian consuming and
   suppressing events until safe release. Drain through the next complete report
   after a partial or lost frame.
2. Require an authoritative snapshot newer than the interruption and last
   discarded event. Recheck device lifetime, revision and selected slot, every
   tracking ID, touch state and buttons. Silence is not all-up. Restore only
   trial-owned settings against the same identity and verify baseline readback.
   Verify grab release separately from driver acknowledgement.
3. **If uncertain, stop.** Loss of the guardian, keeper and stored copy, device replacement, missing evidence
   or uncertain release means **recovery unknown**. Use the independent rescue
   path and escalate to the owner. Do not retry release, reopen by path, start
   a competing driver or claim Pointer.
4. After verified release, confirm trial processes are gone. Return the original
   service to its recorded state only as authorized. Verify sole ownership,
   explicit Pointer acknowledgement, settings, movement and clicks without
   stray keys or gestures. Record pass/fail and unresolved differences, not
   input traces. Never resume Draw automatically.

**Remaining blockers:** reviewed launch permissions and handoff, integrated
lifetime and release checks, independent abort and recovery evidence, and
explicit approval. The [physical acceptance criteria](prd/numberpad-draw.md)
remain unverified, including leakage, failure recovery and visible-ink latency.
