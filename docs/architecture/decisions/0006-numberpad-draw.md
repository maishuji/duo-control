# ADR 0006: Route drawing through the existing NumberPad event owner

**Status:** Proposed for physical integration. J13a models the [drawing contract](../../prd/numberpad-draw.md) using synthetic input only.

## Decision

Keep acquisition, drawing policy and rendering separate. The existing physical event owner must arbitrate Pointer, Numeric and Draw. Never add a parallel input reader in GTK. The Rust simulator accepts typed Type-B events, not device paths or commands. It models what the owner must guarantee, not an authorization mechanism or a deployed driver. The existing `Canvas` owns bounded, normalized strokes. The local `desktop-alpha` [Drawing workspace](../../../src/gui_drawing.rs) translates GTK drags into synthetic tracking, position, report and release events for the J13a session. The [renderer](../../../src/gui_drawing/surface.rs) fits a simulated 3:2 surface and paints the session’s ink. Neither component decides whether a hardware mode is safe.

J13b can acknowledge restoration synchronously because it owns only synthetic state. On interruption it discards unfinished ink and requires an explicit restart. **Ready** describes the simulation, not physical pointer restoration. This shortcut must not cross the proposed hardware boundary. See the [prototype guide](../../draw-canvas-prototype.md).

An ordinary pointer drag cannot provide absolute pad mapping. Disabling tap-to-click alone still permits pointer motion. A second reader cannot suppress legacy numeric output or coordinate recovery. A single owner must therefore route input **before** gesture, inactivity, key and pointer effects, including concurrent configuration and NumLock producers. Keep client delivery bounded and outside the mutation lock. A lost frame or expired client lease must invalidate the session, never block the driver waiting for GTK.

## Source review

The [previous driver review](../../numberpad-control-interface.md) and [controlled integration](../../numberpad-driver-integration.md) remain the provenance references. A static comparison on 2026-12-27 found a local activation-timeout change in the installed source; excluding that change reproduced the earlier fingerprint. The event listener was unchanged. Do not relax the controlled source fingerprint or distribute the local patch. The source on disk does not prove which code is in memory.

The reviewed listener updates X and Y independently and runs activation logic. Its grab path can log failure without confirming exclusivity. Its dropped-event path synchronizes the virtual output, not the physical contact state. The controlled wrapper (`integrations/numberpad/controlled_source.py` and `controlled_driver.py`) is the candidate boundary, not a deployable DRAW backend. Reuse its identity, contact and gesture checks. Require verified pointer suppression, explicit restoration of owned settings and an independent emergency exit before any physical trial.

## Event and recovery contract

- A new simulated session starts in Pointer. The owner supplies a coherent all-up snapshot with no keys, pending gesture or incomplete frame. Draw also requires confirmed suppression. These are simulated facts, not permission to access a device.
- Follow [Linux Type-B semantics](https://docs.kernel.org/input/multi-touch-protocol.html): retain the selected slot, bind a nonnegative tracking ID to it, and treat `-1` as release. Accept only one contact. Require a complete initial position; an adapter must reconstruct omitted unchanged axes from trustworthy state or refuse. Never carry coordinates across contact identities. Publish at most one coherent point per `SYN_REPORT`.
- On ambiguous input, interrupt only unfinished ink. On `SYN_DROPPED`, [discard through the next report and query authoritative state](https://docs.kernel.org/input/event-codes.html). The simulator consumes no further events in recovery. A future adapter must attest drainage and a fresh identity-bound snapshot, including all tracking IDs, slot and applicable touch state. Never infer recovery from silence.
- Emergency exit, loss of focus, device, display or client must stop drawing immediately. Keep held input suppressed until verified release. Only an explicit restoration acknowledgement returns to Pointer. Never automatically resume Draw. Physical restoration must work without the GUI, including when it crashes. If unconfirmed, report uncertainty.

## J13c.1 — offline listener integration

The [offline owner](../../../integrations/numberpad/draw_owner.py) subclasses the [controlled driver](../../../integrations/numberpad/controlled_driver.py). Only the synthetic fixture selects it. The listener routes each event under the existing lock before activity, wake or numeric handling. Entry requires idle Pointer, a matching all-up snapshot and an explicit synthetic suppression acknowledgement. No second reader is involved.

Each queued tuple contains ordered absolute fields through one implicit report. The initial slot is explicit. The first report for each contact needs both coordinates; later reports can omit unchanged axes. The fixture buffers at most 64 reports and 128 fields per report. Overflow, invalid contact sequences, stream loss, suppression loss or expiry discard the queue and block normal processing. A new all-up snapshot strictly newer than the interruption and discarded events, plus drain and restoration acknowledgements, is required to resume Pointer.

The unit tests drive a one-second lease with a manual clock. They do not verify a real grab, calibrate coordinates, establish live communication with GTK or restore hardware. An in-process session token rejects stale calls but does not authenticate a peer. These limits and timings are test parameters, not hardware acceptance criteria.

The [Python replay fixture](../../../tests/drawing_replay.py) sends synthetic contacts through the rewritten listener and returns the resulting reports on standard output. The [test-only Rust bridge](../../../src/gui_drawing/replay.rs) maps each field to a typed event and adds one report boundary per tuple. It keeps both slot numbers and uses the same session constructor as the workspace. The renderer test uses that session directly. The JSON batch is not an IPC design or a source of runtime input.

## Private Linux process trial

Keep the existing D-Bus `GetSnapshot` and `SetEnabled` interface for mode control. For the offline trial, a [trusted launcher](../../../tests/drawing_ipc.py) creates an unnamed Unix `SOCK_SEQPACKET` pair and passes one endpoint to a Rust child. This preserves report boundaries without a public listener, a bus service or a new discovery mechanism. The launcher closes its duplicate. This design assumes a trusted parent and child, not independently launched desktop and system services.

The [Rust test client](../../../src/gui_drawing/ipc.rs) checks the socket type and the creator’s PID and UID. The [Python channel](../../../integrations/numberpad/draw_channel.py) checks the actual child PID and UID on each acknowledgement using Linux `SCM_CREDENTIALS`. On a pair created before launch, `SO_PEERCRED` alone would identify the creator rather than the child. See [unix(7)](https://man7.org/linux/man-pages/man7/unix.7.html). The owner sends no coordinates before the initial acknowledgement.

Each packet carries a version, generation, consecutive sequence number, absolute monotonic lease deadline, message kind and fields. One delivery worker sends at most one outstanding packet (4,096 bytes, at most 128 fields). It drains bounded batches outside input processing and challenges an idle client every 250 ms. Only a valid reply renews the one-second lease. A separate owner thread checks expiry every 20 ms, even if input stops or the delivery worker is waiting. These are fixture settings, not real-time guarantees.

A failed exchange or expired lease shuts down the connection and requires recovery. The client checks peer closure and the owner’s deadline before accepting a report. A resumed client must not commit a queued lift after expiry. This check is not atomic with canvas mutation. The watchdog shares the owner process: it cannot recover from owner death or prove that a physical pointer was restored.

## J13c.2a/b — simulated exclusivity and recovery after driver loss

The [guardian model](../../../integrations/numberpad/draw_guardian.py) separates acquisition from drawing policy **inside the synthetic owner**. The guardian holds the only simulated input client from acquisition through recovery. The driver receives detached events, never a duplicate device descriptor. This is a proposed change to the owner boundary, not a second reader alongside the installed driver.

The model distinguishes an exclusive client from the process using it. Closing the last reference can release a grab; opening a new client after driver death is not a handoff. An unplanned duplicate reference also makes ownership uncertain. J13c.7b proposes one deliberate exception. See the Linux [evdev grab and release implementation](https://github.com/torvalds/linux/blob/v6.1/drivers/input/evdev.c) and [input event semantics](https://docs.kernel.org/input/event-codes.html). The fixture models these constraints without opening an input node.

1. Acquire only from an idle, drained two-slot device with no held keys or competing grab. Confirm ownership and the selected slot. A matching driver acknowledgement admits Drawing. Input during acquisition cancels admission.
2. In the [separate process fixture](../../../tests/test_numberpad_draw_process.py), a healthy driver renews every 100 ms. A 500 ms lease, peer disconnect, emergency exit or lost report revokes the generation. The guardian discards revoked batches and continues consuming simulated input without forwarding it.
3. Keep the grab through the next complete report if a frame was pending or lost. Require fresh device state with every contact and button released. Compare the lifetime, revision and selected slot before release and verify the result. Uncertain release is terminal: do not retry. A restored simulated pointer and a matching driver acknowledgement are separate facts. Neither restarts Drawing.
4. If the guardian itself disappears, report **unknown**. This trial cannot demonstrate continued suppression after loss of the sole acquisition owner. J13c.7b addresses this separately.

## Combined offline runtime

The [integrated trial](../../../tests/drawing_runtime.py) joins the three processes for one drawing session. The guardian sends its generation, selected slot and absolute grant deadline to the Python driver. Only a strictly newer grant from the same generation can extend an unexpired lease. Every packet carries the earlier of the guardian and client deadlines. A responsive Rust client cannot keep a stalled guardian alive. A dropped connection during renewal revokes the grant rather than terminating the guardian.

The supervisor waits for a release packet to be outstanding before suspending the driver. It resumes Rust first, while the driver still holds the connection open. The client must reject the expired lift and discard unfinished ink. The supervisor adopts and reaps children orphaned by an injected driver failure. It does not own the simulated device or establish pointer restoration.

The fake device tracks both slots and counts events injected without simulated exclusivity. This measures a fixture condition, not actual X11 movement, clicks or keys. No trial here changes pointer settings, installs a service or authorizes a hardware grab. See the [physical trial prerequisites](../../draw-physical-trial.md).

## J13c.2c — candidate boundaries

The [GTK test client](../../../src/gui_drawing/live.rs) consumes one authenticated packet per main-loop turn without blocking on input. During stream ownership it rejects local gestures and edits. It snapshots the mapped widget tree mid-stroke and after completion. This test-only path is not a new input source in the installed application.

The guardian monitors a separate inherited pipe before processing queued socket messages. Escape, malformed input, read failure or EOF permanently closes admission for the trial. A held contact still prevents immediate release. The frozen-peer test sends synthetic Escape through a [private terminal helper](../../draw-rescue.md), not KDE. The [Xvfb fixture](../../draw-rescue.md#run-the-isolated-x11-rescue-test) uses a focused GTK 4 test canvas, not a second foreground rescue window. Its main loop sends timestamped pulses directly to the guardian. Drain pending aborts before processing grants and fail closed on stale pulses or excess backlog. Require abort evidence before the existing driver grant expires. A responsive window can still miss Escape, so retain a keyboard-reachable exit button. The [Rust workspace test](../../draw-rescue.md#rust-drawing-workspace) sends the pulse from the GTK thread before and during synthetic streaming. Count rescue only when it causes the transition from Draw to quarantine, never after a driver disconnect. The application build does not expose this fixture channel. A verified keyboard-only rescue route remains a separate physical prerequisite.

The [evdev and handoff candidate](../../../integrations/numberpad/draw_trial.py) runs inside the integrated guardian. All operations are injected. A borrowed-handle decoder reads slots, tracking IDs and key state without opening another device. The trial compares input revisions across acquisition and final activation. The mock supplies independent evidence of exclusive suppression; `EVIOCGRAB` does not provide an ownership-query ioctl. Repeated reads cannot eliminate real kernel races.

The one-shot transaction models an initially running service in Pointer mode, checks that the original owner has relinquished control and limits drawing to 30 seconds when polled. It never forces release of held input at timeout. Pointer in the guardian means verified release, not service restoration. After handle closure, require driver disconnection and a trusted supervisor report that the driver and all adopted descendants have been reaped. A stopped process does not qualify. Both a matching baseline and a fresh challenge response for the expected device in Pointer mode are required. Terminal uncertainty fences the generation and blocks automatic retries. This is not a real service manager or a recovery mechanism for guardian death.

## J13c.3 — separate suppression from restoration

Use an explicit [mock scope and baseline](../../../integrations/numberpad/draw_trial.py), never ambient privilege. Require an exact operation set, a single original owner, explicit relinquishment and zero competing owners before opening the opaque handle. Cap every guardian grant at the 30-second limit, including renewals issued between polls. Allow at most five seconds after closure for quiescence and fresh return evidence, never beyond scope expiry. Check the clock after the last readback.

The [output fixture](../../../tests/test_numberpad_draw_trial.py) answers a fresh challenge with a device lifetime and cumulative counters. Exercise all five sinks before relinquishment and after return. A missing reply or changed count during protected input revokes the generation. Keep draining to safe release. Report the failed suppression separately from any later successful return. These injected counters do not observe operating-system effects. See the [physical evidence requirements](../../draw-physical-trial.md#evidence-required-for-a-future-attended-run).

## J13c.4 — runtime identity is not configuration identity

Keep stable configuration separate from the driver's runtime revision. Bind mock permission to the original instance and generation. Compare them again before relinquishment and require the absence of an owner while stopped. On return, challenge a new instance and compare its revision with independent service readback before and after positive controls. Generations are comparable only within one instance. Neither `SetEnabled` nor a matching configuration establishes physical ownership. The [channel assessment and temporary owner decision](../../draw-physical-trial.md#j13c4--source-attribution-and-driver-return) keep physical execution blocked.

## J13c.5 — integration options

**Prefer A for development. No option is ready for physical use.** A logical owner is the service responsible for all three modes. It need not be a single process. Keep the sole acquisition client in a separately supervised guardian. The policy process consumes detached reports, never a duplicate pad handle. GTK only receives drawing reports.

| Option | Minimum change and engineering cost | Compatibility, maintenance and recovery |
| --- | --- | --- |
| A. Extend the logical owner | High initial cost: route input before legacy effects, coordinate every producer, add explicit Draw admission and Pointer acknowledgement. | Reuses the existing policy and recognizers. Avoids a service restart per character. Requires an upstream integration point or renewed review of each pinned source revision. A watchdog inside the driver cannot survive its death. |
| B. Temporary handoff | High operational cost: supervise two owner transitions, prevent automatic reacquisition, verify exit and authorize return. | No permanent replacement, but both executables and the unit policy need review after updates. The installed driver's return acknowledgement is unproven. Keep this as a conditional experiment, not a fallback. |
| C. Separate reader | A basic canvas would be small, but a second reader cannot coordinate numeric keys, gestures and restoration. | Reject parallel acquisition. Stopping the original owner turns this into B. Replacing it entirely would also require maintaining the original driver's other features. |

### Same-owner transitions

For A, keep the same dispatcher instance while moving from idle Pointer to Draw and back. Numeric remains disabled. Under the existing mutation lock, [DrawOwner](../../../integrations/numberpad/draw_owner.py) advances the command generation, runtime revision and configuration revision at both boundaries. This expires detached work without writing preferences. Reject entry without capacity for both advances. Reject commands while drawing or recovering. If return reconciliation fails, keep legacy processing blocked. None of these bookkeeping checks establishes physical Pointer mode.

For B, the original process has exited. The **new instance** requirement in J13c.4 still applies. Never accept a process change as an in-place transition or reuse a generation across instances.

### Integration blockers

The [source adapter](../../../integrations/numberpad/controlled_source.py) rewrites a selected subset, not the complete upstream driver. [Bootstrap](../../../integrations/numberpad/bootstrap.py), [lifecycle](../../../integrations/numberpad/lifecycle.py) and [reload](../../../integrations/numberpad/configuration_reload.py) require the exact controlled driver type.

### J13c.6 — offline lifecycle composition

Attach one optional drawing policy to the exact driver after successful bootstrap. The driver routes selected events under its existing lock before legacy processing. No new public endpoint is exposed. Each new bootstrapped session requires a higher guardian generation, even if the previous grant has not expired. Retirement closes admission; shutdown discards queued ink without acknowledging Pointer.

The numeric adapter marks a mutation uncertain before transport. Its own completion checks must still see ownership during the admitted command. A failed operation leaves uncertainty latched and blocks further admission. The [lifecycle tests](../../../tests/test_numberpad_draw_lifecycle.py) use fake external resources, not the complete installed driver. Audit all upstream producers before considering a launcher.

### J13c.7a — policy process loss

Give the [guardian](../../../integrations/numberpad/draw_guardian.py) an optional process file descriptor (pidfd) for the policy process. It detects process exit without waiting for lease expiry or a message from that process. The guardian keeps the simulated grab, rejects the old generation and waits for a complete lift and report before release. The policy process never holds a copy of the pad handle. The [process tests](../../../tests/test_numberpad_draw_process.py) use a simulated pad. This does not cover loss of the guardian itself; see J13c.7b.

### J13c.7b — guardian loss

**Proposed: add a dormant [keeper](../../../integrations/numberpad/draw_keeper.py) process that inherits the guardian's own open file.** In Linux, an evdev grab and its event queue belong to the open file description. The kernel drops the grab [when the last reference closes](https://github.com/torvalds/linux/blob/v6.14/drivers/input/evdev.c), not when one process dies. The keeper is not a second reader: it opens nothing and does not read while the guardian lives.

- Drawing must not start until the keeper is armed. The test fixture enforces this; a real launcher must do the same. If the keeper dies, the guardian stops drawing, waits for a complete lift, releases and refuses to restart.
- After proven guardian exit, the keeper discards input. It releases only after consuming a report with every contact up. A failed watch is not proof of exit. It never forwards ink or resumes drawing.
- If the guardian dies around a lift, the keeper cannot tell whether the last report was complete. The pad stays blocked until the next complete touch, which is discarded.
- A frozen guardian keeps the grab and the keeper stays silent. Input stays blocked until the guardian resumes or exits. J13c.7d adds a time limit.

The [keeper tests](../../../tests/test_numberpad_draw_keeper.py) kill real processes. They use `flock`, which has the same last-reference lifetime, in place of the evdev grab. They do not exercise evdev itself.

A [disposable VM test](../../../tests/draw_evdev_vm.py) repeats the scenarios with the same guardian and keeper on a virtual evdev touchpad. Another client receives nothing until release, including after a real buffer overflow or with a button held. It confirmed that a shared open file keeps the grab, and found two faults that the mocks had hidden:

- **Early release.** Linux updates readable contact state before it delivers the lift report. Both processes now also require the delivered events to show every contact and key up. After a dropped report, the guardian still relies on readback and has a brief window where it could release too early. The keeper waits for another report.
- **Key-state reads.** `EVIOCGKEY` returns a byte count, not zero. The contact reader rejected every successful read.

The [combined runtime](../../../tests/drawing_runtime.py) also runs with a keeper. Its simulated pad lives in a shared file and queue, so it survives the guardian. Killing the guardian mid-stroke leaves input blocked until the lift and report. The keeper must exit before the original owner returns, because its reference is still open. Release by the keeper does not restart the original driver or prove that Pointer mode is back.

Without a service manager, losing both processes releases the grab mid-contact. J13c.7d covers this case.

### J13c.7d — loss of both processes

**Proposed: run the guardian and keeper as separate system services, and let systemd hold a third copy of the open pad.** The keeper puts the pad in its [file descriptor store](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html#FileDescriptorStoreMax=) before drawing starts. PID 1 then keeps the grab while both processes are dead and passes it to the restarted keeper.

- Store the guardian's pidfd with the pad. Without it, a restarted keeper could read beside a live guardian. Set `FDPOLL=0` on the pidfd, or systemd may drop it once the guardian exits. Do not set it on the pad, so that systemd drops a pad that has been removed.
- systemd does not report a full or disabled store to the service. The keeper must clear old entries, confirm that the store is empty, then check the count after storing. Otherwise a leftover entry can take the pad's place and still give the expected count.
- Set `Restart=always` and disable the start limit. A failed unit loses its stored files.
- A normal stop ends drawing and waits for the lift. After the stop timeouts, systemd kills the services and the pad returns to normal use even with a finger down. The fixture allows three seconds for the guardian and five for the keeper. They add up when the guardian stops first.
- Use systemd's watchdog to kill a process that stops responding. The fixture allows three seconds for the guardian and five for the keeper. Killing a frozen guardian lets the keeper take over; killing a frozen keeper restarts it with the stored pad.
- If the pad disappears, the session ends and the store is emptied. The keeper does not treat this as a failed release.
- If a release fails or cannot be confirmed, nobody tries again. The keeper stores a marker, so a restarted keeper also leaves the pad blocked. Stopping both services closes every copy and returns the pad.
- While the keeper is still finishing a session, it refuses a new one at once.
- If the guardian dies after the keeper is armed but before it grabs the pad, nothing is blocked. The keeper still waits for one complete touch before it accepts a new session.
- If the finger lifts while no process is running, the pad stays blocked until the next complete touch.

The [service tests](../../../tests/draw_services_guest.py) boot systemd in the disposable VM. They cover killing both services together, an out-of-memory kill of both, repeated keeper loss, a leftover stored entry, manager re-execution, and normal and forced stops. They also cover a removed pad, a frozen guardian or keeper, a failed release and a request during recovery. With the store disabled, losing both services leaks input. One gap remains: if a release fails and the keeper dies before storing its marker, the next keeper may try once more. The services run outside the user's session, but no test performs a real logout. The units are test fixtures, not an installable launcher. Permissions, the real pad and return of the original driver remain open.

Reject A if any legacy producer can bypass the owner, or if no reviewed acquisition and recovery boundary can be maintained. Without a keeper, guardian loss releases the last grab mid-contact; driver restart cannot contain that failure. Treat this as unknown, not successful restoration. The [physical gates](../../draw-physical-trial.md) still require independent containment, session-loss rescue and evidence for all five channels.

## Boundaries

Production integration still needs a reviewed launch and authorization model, device lifetime binding, verified suppression and recovery independent of the GUI. No raw contact logging or persistence. A recognizer can consume completed ink later without owning the pad; no IBus or Fcitx dependency is needed now.

Run `cargo test --locked --offline --lib draw::` for fixture coverage. UI accessibility, physical geometry, permissions, actual suppression and recovery require separate evidence.
