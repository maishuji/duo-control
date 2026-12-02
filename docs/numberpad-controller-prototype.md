# NumberPad controller prototype

This is an **unwired, fake-tested integration core**, intended to run inside the
existing external driver, not a second device writer. It does not add a GUI
switch, D-Bus service, concrete backend, permissions, installation step or package
payload. Importing `integrations.numberpad.controller` performs no device I/O.

The [installed-driver review](numberpad-control-interface.md) explains the live
control-interface gate. Owner-confirmed long-touch activation and key/pointer
usability remain accepted; these tests do not repeat or replace that evidence.

## Run the fake-only tests

From the repository root, with Python 3.10 or newer:

```sh
python3 -B -m unittest discover -s tests -p 'test_numberpad_controller.py' -v
```

The module uses only the Python standard library. All backend implementations in
these tests are in-memory fakes. No installed driver is imported, configuration
written, input emitted, service restarted, or hardware touched. The existing
Python discovery command in GUI CI includes these tests without requiring a
screen or GI bindings.

## Request and observation contract

`Controller(backend)` starts at `Unknown`. A known initial state must come from
trusted in-memory bookkeeping in the sole owning driver, never a saved flag,
service status, device presence or inferred physical state.

| Operation | Meaning |
| --- | --- |
| `snapshot()` | Return an immutable `Snapshot(state, busy, generation, error)` without waiting for backend I/O. |
| `set_enabled(bool, expected_generation)` | Request an explicit desired state. Reject competing or stale requests rather than queueing or blindly toggling. |
| `reconcile_from_trusted_driver(state, expected_generation)` | Accept a known bookkeeping state only after the owning driver has resolved an uncertain operation and preference handling. Performs no backend I/O. |

`Disabled`, `Enabled` and `Unknown` describe **driver-reported bookkeeping**, not
physical readback. A successful device request returns `applied-unverified`,
never hardware-confirmed success.

Admission publishes `busy=True` and advances the generation; completion clears
busy and advances it again. Reconciliation advances it once. Busy, stale,
unknown-state refusals and known-state no-ops do not advance it. Busy takes
precedence over stale generation and no-op checks. A known-state no-op performs
zero backend calls.

Results include the outcome, reason and snapshot at that request's decision
point. A competing caller can subsequently change the state; this is not a
lease. The generation is scoped to one controller lifetime, not a persistent
request ID or cross-restart token.

| Outcome | Meaning |
| --- | --- |
| `unchanged` | Desired known state already reported; no I/O. |
| `applied-unverified` | Request completed or trusted bookkeeping was reconciled; physical state remains unverified. |
| `refused` | Unknown state, preflight failure or an activation preference conflict prevented the request. |
| `busy` | Another operation is admitted; no new I/O. |
| `conflict` | Expected generation is stale; no new I/O. |
| `uncertain` | A mutation was attempted and failed; it may have applied. State becomes `Unknown`. |

Backend I/O occurs outside the snapshot lock. Queries and competing-request
rejection remain responsive during stalled calls, but the executing caller can
still block indefinitely: this core does not impose I/O deadlines, cancellation
or thread termination.

## Tapping policy

The controller now accepts a lifetime policy, selected explicitly at construction:

```python
Controller(mode3_driver_adapter, tapping_policy=TappingPolicy.DRIVER_MODE3)
```

On 2026-10-23 the owner selected the existing mode-3 interaction as the target:
**tap-to-click OFF before NumberPad enable, ON after successful disable**, with no
new exclusive pointer grab. `DRIVER_MODE3` delegates the entire serialized
workflow to `Mode3DriverAdapter`. It does not capture an initial preference,
fabricate revision tokens or promise preservation of external settings. Exit
forces tapping ON even if it was initially OFF, matching the selected driver's
normal mode-3 outcome.

`Mode3DriverHooks` supplies explicit setting write/readback operations in addition
to the split transport/input/bookkeeping hooks. Enable checks a strict False
readback before transport; disable releases owned keys, completes transport and
only then writes/checks True. This intentionally avoids the legacy driver's
premature tap re-enable before a failed disable. Every operation uses the same
injected driver lock. A setting/transport/readback failure is uncertain and never
triggers automatic retry, rollback or on-error tapping re-enable. No-op requests
still perform zero I/O; they are not a preference-repair operation.

Mode-3 tests passed before any live integration: 65 controller and 56 driver-adapter
tests, including both initial tapping values, failure ordering, strict readback,
shared-lock exclusion and distinct profile readiness. This is unwired behavior,
not a claim that the installed driver or all of its producers use it.

`PRESERVE` requires only `DeviceBackend.set_device_enabled(bool)` and makes **zero
tapping observations or writes**, on success, failure, reconciliation and no-op
paths. It never fabricates revision tokens. It remains an alternative policy,
but is **not the owner's selected GX650RX interaction** because leaving tapping
unchanged may permit numeric touches to click. The existing default `MANAGED`
policy retains the strict contract below; it is
not silently weakened. The public `tapping_policy` property is read-only.

The injected device operation must itself preserve tapping and avoid synthetic
NumLock/input. The controller cannot enforce that on an arbitrary backend.
Preserving a preference is not proof of identical pointer usability: with tapping
left enabled, the existing driver's numeric input may coincide with desktop taps.
A real driver profile must handle that interaction explicitly and be accepted
separately. No live driver is changed by selecting this policy in a fake test.

On 2026-10-22, preserve-policy regressions failed before the behavior was added;
all 55 controller tests then passed, including the 45 unchanged managed-policy
tests. The full pure Python suite passed 129 tests. Coverage includes a
minimal device-only backend, both existing tapping values, external changes,
failed/interrupted requests and responsive snapshots while device I/O is held.

## Managed tapping preference ownership

The injected `Backend` exposes:

```python
capture_tapping() -> TappingObservation
read_tapping() -> TappingObservation
compare_and_write_tapping(expected, enabled) -> TappingObservation | None
set_device_enabled(enabled) -> None
```

A `TappingObservation` contains a Boolean preference and a nonnegative integer
revision. **Every preference write, including external and same-value writes,
must advance a non-reused revision.** Observations must be coherent and the
comparison/write atomic with respect to all those writers. A successful write
returns the requested value and a newer revision. `None` guarantees comparison
conflict without mutation. An exception may follow an applied mutation and does
not grant an acknowledged ownership token.

These are strict **adapter obligations**, not established capabilities of the
installed driver or desktop settings API. Boolean-only comparison, separate
read/write calls, or a revision incremented later by an asynchronous watcher do
not satisfy the contract. If an adapter cannot provide the guarantee, it must
not claim support or fall back to a non-atomic preference write.

On activation, tapping is disabled only if the captured preference is enabled.
Only the acknowledged conditional write grants restoration ownership. On
deactivation, the device request precedes restoration; restoration requires the
same value **and revision** and another atomic conditional write. External
changes relinquish ownership even when the Boolean returns to its earlier
value (the ABA case). A user writing the same value also relinquishes ownership.
Already-disabled tapping and initially enabled driver state never invent a
restore token.

Observed ownership loss is permanent for that capture, including after a failed
deactivation and enabled reconciliation. The restore token is discarded before
a restore attempt, so an unacknowledged restore cannot be automatically retried.
A restoration conflict preserves the external preference rather than overwriting
it. Preference readback checks the setting value/revision, not the physical pad.

## Failure and recovery boundaries

- A preflight read failure retains the previous driver state.
- Activation conditional conflict retains the previous state and makes no
  device request, relying on the backend's no-mutation conflict guarantee.
- An explicit `DeviceRequestRefused` from a delegated `PRESERVE` or `DRIVER_MODE3`
  device call guarantees
  zero mutation attempts and no hidden existing uncertainty. It retains known
  state and returns refused, with normal admission/completion generation advances.
  Unknown/malformed evidence is not eligible. `MANAGED` remains conservative if
  earlier preference work may have applied; see the [driver adapter contract](numberpad-driver-integration.md#refusal-versus-uncertainty).
- Other failures after a mutating call is attempted conservatively publish
  `Unknown`/`uncertain`, whether the exception occurred before or after applying
  the write. There is no automatic retry, rollback or alternate writer.
- Backend exceptions cannot leave busy set merely because their message is
  unprintable. Backend interrupts publish conservative state and then propagate
  the original interrupt object.
- Trusted reconciliation performs no discovery or hardware confirmation. Enabled
  reconciliation retains only an acknowledged, not-relinquished token; disabled
  reconciliation discards ownership. The owning driver must first resolve any
  unacknowledged preference mutation. A lost token is not reconstructed from a
  Boolean or saved setting.

No backend method may synthesize global NumLock or key presses. An owning
preserve-profile driver may acknowledge releases of its already-owned keys before
disabling, never releases of foreign keys. The core itself does not
implement held-key release, gestures, config persistence, shutdown cleanup or
transport failure propagation in the installed driver. A [strict unwired driver
adapter](numberpad-driver-integration.md#conservative-transition-adapter) now
checks the supplied hook ordering and accounting; the real source responsibilities
must still be integrated explicitly, not inferred from fake tests.

## Bounded in-driver command runtime

`integrations.numberpad.dispatcher.Dispatcher(controller)` now provides the shared
runtime used by the private-bus fixture. It takes exclusive command/bookkeeping
ownership of an idle controller: other code must not keep calling that controller
directly. Its construction-time tapping policy is not changed.

- One lifetime instance UUID, one worker and one reserved command slot; **no
  backlog and no thread per request**.
- `submit(enabled, instance, generation, callback)` rejects wrong instances,
  stale requests, invalid wire ranges and closing admission without backend I/O.
  Busy takes precedence over stale generation. A reservation is visible to
  `query()` before the worker can enter the controller.
- Immediate decisions invoke the callback inline and return the same result.
  Accepted requests return `None` and deliver their result on the sole worker.
  Callback invocation is attempted exactly once, outside the snapshot lock.
  Callback errors cannot kill the worker or strand admission; only a saturating
  counter is retained, not recipient/error objects.
- The slot stays reserved through callback delivery. The result contains the
  **controller-completion snapshot**, which may report `busy=False` while a
  dispatcher query still reports delivery-busy at that same generation. Delivery
  finishing clears busy without another generation increment. Clients must not
  treat receipt as a readiness lease or retry a mutation automatically.
- `close(timeout)` closes admission and waits boundedly. `False` means the worker
  is still running, **not cancelled**; already accepted work and its delivery
  still complete. A disconnected or timed-out client does not reopen the slot.
  Callbacks must return promptly; queries remain responsive even when one does
  not. A stuck backend still requires owner-side recovery before resource teardown.
- Admission reserves room for both generation increments before unsigned-64-bit
  overflow. Trusted driver reconciliation reserves one increment. It remains an
  owner-only method, not part of the remote interface.

On 2026-10-22, all 24 dispatcher tests passed; the full dispatcher suite also
passed 25 repeated runs. The private-bus fixture passed using this implementation,
including five additional independent repetitions. This establishes bounded
command dispatch with fakes, not service authorization, real driver producer
serialization or hardware transport deadlines.

## Draft wire contract: private-bus test only

The optional test uses Python GI and `dbus-run-session`, with no screen required:

```sh
make numberpad-contract-smoke
```

The Make target uses `/usr/bin/python3` so Debian/Ubuntu's system GI package is
visible. It never installs dependencies locally. Missing infrastructure returns
`77`. GUI CI explicitly provides `python3-gi` and runs this fake-only check.

`tests/numberpad_control_bus_smoke.py` supervises an owned private bus/process
group with a 30-second bound. Direct internal invocation against an inherited
session bus is refused. The fixture exports only the test name
`io.github.duo_control.NumberPadContractTest`, never the installed driver's name.
Client calls prohibit service auto-start and have a two-second method timeout.
The test imports only the repository's in-memory backend; no installed-driver
source is imported or copied.

The draft interface is `io.github.duo_control.NumberPad1`, at
`/io/github/duo_control/NumberPad`:

| Method | Input | Output |
| --- | --- | --- |
| `GetSnapshot` | None | `(ussbts)` snapshot: version, instance ID, state, busy, generation, error. |
| `SetEnabled` | `(bst)`: desired Boolean, expected instance ID, expected generation. | Two strings (outcome, reason), followed by the same snapshot struct. |

Version is currently `1`; generation uses unsigned 64-bit wire encoding. The
shared dispatcher refuses admission/reconciliation before overflow. A fresh
instance ID must accompany controller replacement:
generation alone cannot identify stale clients after a restart. The fixture
simulates replacement at generation zero and verifies old-instance rejection
without backend calls. It does not test an actual driver/process restart.

The real private-bus test also rejects an invalid argument signature and blind
`Toggle`, round-trips unknown/refused, applied-unverified, no-op, stale, busy and
uncertain results, and verifies that queries respond during held fake device
I/O. A failed mutation is never silently retried. Seven pure supervisor tests
cover private-bus guards, schema, dependency absence and owned cleanup on normal
exit, timeout and interruption.

This is an executable **draft test fixture**, not a deployed or production-ready
endpoint. It now exercises the shared single-worker dispatcher, but bus
rate-limiting, authentication and driver lifecycle integration are not production
implementations. Method timeouts do
not cancel accepted operations. No service files, bus activation entries or
client controls are installed. There is still no live API or adapter.

On 2026-10-21, the private-bus test passed, including five additional independent
repetitions. All 119 pure Python tests passed, and the CI YAML parsed locally.
A D-Bus inotify resource warning was observed without failed assertions; no host
limit was changed. The CI configuration was updated, but remote CI was not run.

## Evidence and next integration gate

On 2026-10-21, the initial 27-test core passed, but independent fake-only review
reproduced three defects: Boolean ownership missed external ABA, observed
ownership loss could survive a failed disable, and exception message conversion
could strand busy. Regression tests failed before the fixes. The strengthened
revision/conditional-write contract and defensive error reporting passed
**45 controller tests**, including before/after-write failures, preflight
interrupts, simultaneous admission and nine stalled backend phases. The review
also repeated the full controller suite 25 times successfully. The combined
Python suite, including installed-package harness tests, passed 112 tests.

This proves behavior with conforming in-memory backends, not a deployable driver
adapter. Before connecting a live GUI control:

1. Integrate the owner-selected `DRIVER_MODE3` workflow through every driver
   transition source. Its explicit OFF-on / ON-off policy does not require the
   unrelated `MANAGED` atomic preference-restoration contract. Keep transport,
   tapping acknowledgments and readiness honest; no source adoption is implied
   by having implemented hooks. Do not silently substitute `PRESERVE` or an
   exclusive pointer profile.
2. Route gestures, config reloads and API requests through one owning driver
   transition boundary; propagate transport failures and define input/key cleanup.
3. Integrate and review a real versioned request/result endpoint with instance
   identity as well as generation. The private-bus draft tests the wire shape,
   not production dispatch, lifecycle or driver/process restart. Bound transport
   calls and distinguish a timeout from a cancelled operation. No live endpoint
   is implemented or advertised by this prototype.
4. Cover lifecycle, persistence, crash/lost-acknowledgment and shutdown behavior
   with fakes/private buses before a bounded hardware acceptance trial.
5. Review upstream licensing/provenance before distributing derived driver code;
   this change copies no installed-driver source and supplies no installer.

See the [control-interface review](numberpad-control-interface.md),
[desktop ownership decision](architecture/decisions/0003-duo-desktop-capabilities.md)
and [roadmap](zephyrus-duo-plan.md#phase-5a--build-a-capability-driven-duo-desktop-foundation).
