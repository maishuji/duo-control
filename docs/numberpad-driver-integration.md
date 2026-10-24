# NumberPad driver integration workbench

This workbench prepares and checks a private candidate of the existing external
driver. **It does not install, import, start, restart or run that driver.** The
working installed service remains the sole hardware owner. Do not deploy the
candidate: transport error propagation is only the first part of the required
integration.

See the [installed-interface review](numberpad-control-interface.md) and
[controller contract](numberpad-controller-prototype.md) for the existing
usability evidence and remaining control/lifecycle requirements.

## Exact source and license provenance

Read-only inspection on 2026-10-22 established an exact byte match between the
installed `numberpad.py`, the local upstream checkout, and its committed blob at
[`0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2`](https://github.com/asus-linux-drivers/asus-numberpad-driver/commit/0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2).
This is local Git/blob evidence, not a claim that a fresh remote download or
signature was verified. `dpkg-query -S` did not associate the installed script
with a Debian package.

| Input | SHA-256 |
| --- | --- |
| `numberpad.py` | `c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f` |
| Upstream `LICENSE.md` | `8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643` |

The exact revision includes the GNU GPL version 2 text and a GPLv2 README badge.
The generated modified driver retains the original GPL terms, license and
notices; it is **not relicensed under this repository's MIT license**. No complete
upstream driver source is vendored in tracked repository files. The private
output includes the license, a dated modification notice and provenance manifest.
Redistributing that output requires respecting its original license obligations.

## Prepare the private transport candidate

Run from the repository root with a copy of the pinned upstream `LICENSE.md`.
The license path is an explicit read input, not a guessed home-directory default:

```sh
python3 -B -m integrations.numberpad.prepare_driver --help
```

Invoke the command with `--license` followed by the actual license-file path.
`--source` optionally selects a read input instead of the installed standard
path. Both inputs must match the pinned hashes. No output-path or deployment
option exists.

The only output is a fresh `.private/numberpad-driver-candidate/` containing:

- `numberpad.py`: modified source, compiled in memory but never executed.
- `LICENSE.md`: verbatim pinned GPLv2 text.
- `NOTICE.txt`: dated changes and an explicit non-deployable warning.
- `provenance.json`: source/license/candidate identities and modification scope.

Existing outputs are refused, including empty directories, files and dangling
symlinks. Inputs are bounded regular files and final-component links are refused.
Output ancestors are opened without following symlinks; staging is private and
failures clean only owned files. Publication requires Linux atomic no-replace
`renameat2`; it never falls back to an overwriting rename. Do not remove an old
candidate merely to rerun: preserve its identity and archive it deliberately if
another candidate is needed. The normal test suite uses temporary synthetic
inputs, not the installed source or this output.

## Scope of the transport patch

The preparer checks the whole source identity plus reviewed AST shapes. It
replaces only these three function spans and verifies that the rest of the AST
is unchanged:

1. `send_value_to_touchpad_via_i2c`: logs and **re-raises** transport errors.
2. `activate_numpad`: selects and validates brightness before mandatory transport;
   optional indexed-lookup failures are separate from I/O failures. Invalid
   explicit brightness aborts before unlock/enable rather than partially
   activating first. Transport failures are no longer swallowed by the optional
   brightness handler.
3. `cancel_idle_numpad`: selects a missing/invalid lookup fallback before I/O,
   then attempts transport once. A transport error does not trigger a second
   fallback write.

Valid activation retains unlock, enable and optional brightness ordering.
Successful configuration recording remains after transport. Pointer setup and
all other driver behavior are intentionally unchanged: this patch alone does
**not** implement the complete mode-3 controller profile.

A separate [source-adoption extractor](numberpad-source-adoption.md#source-derived-transport-hooks)
now derives transport-only enable/disable hooks, removing the legacy pointer,
tapping and configuration effects from that slice. It returns inert in-memory
GPL source, not an installer or permission to run the whole driver.

Reviewed empty `type_params` and empty-list AST serialization differences are
normalized for the pinned function hashes; nonempty type parameters and unknown
function fields are refused. Python 3.11.2 and 3.13.5 passed the real-source
checks. Python 3.12 was not available for validation; syntax alone is not a
cross-version acceptance claim.

## Safe checks and recorded evidence

Pure synthetic preparation tests, including output/race/failure checks:

```sh
python3 -B -m unittest discover -s tests -p 'test_numberpad_driver_preparation.py' -v
```

Once the candidate exists, this optional check verifies its provenance, license,
source-derived AST and compilation, then executes **only the three extracted
function definitions** against in-memory dependencies:

```sh
PYTHONPATH=. python3 -B tests/numberpad_driver_candidate_smoke.py
```

To check the current transformation without reading or publishing an output
artifact, add `--in-memory`. Neither mode imports the driver, runs its top-level
initialization, loads real SMBus bindings or touches input/configuration/service
state. Source identity is rechecked afterward.

On 2026-10-22, 32 synthetic preparation tests and 39 extracted-definition acceptance cases
passed on both Python 3.11.2 and 3.13.5. Regression tests first reproduced invalid
explicit-brightness partial activation and Python-version AST pin rejection;
both were fixed. SMBus open/write/close failures propagate without configuration
success or hidden retries. Test encoders enforce byte-range constraints.

The corrected private artifact SHA-256 is:

```text
a955580eaa48abf7d89daa4fe5ec7af480e8e8e27b1225b5bb10837701dd5c2c
```

An earlier generated artifact was verified and archived without overwriting it
before the corrected candidate was prepared. The installed and upstream checkout
sources remained unchanged. Candidate syntax and extracted-function tests do not
establish whole-driver behavior, kernel transport deadlines or hardware effects.

## Conservative transition adapter

`integrations.numberpad.driver_adapter.DriverAdapter` now implements the
controller's device-only preserve contract with **explicit driver-owned hooks**.
It neither imports the installed driver nor binds its legacy functions.
Construction creates no device writer, worker or new mutation lock.

The owner supplies its existing single `threading.RLock` and all five hooks:

| Hook | Required responsibility |
| --- | --- |
| `observe()` | Return coherent `DriverObservation` memory: mode, sole-owner/profile/input readiness, NumLock knowledge, contacts and key accounting. No I/O or mutation. |
| `enable_transport()` | Run only the split device enable sequence, propagating every failure. No tapping, pointer setup, global NumLock, input presses, configuration or mode bookkeeping. |
| `disable_transport()` | Run only the split device disable sequence, under the same restrictions. |
| `release_owned_keys()` | Release/flush only already-owned keys/buttons, retaining unresolved ledger entries on failure. Never press keys or release foreign keys. |
| `commit_enabled(bool)` | Publish only in-memory bookkeeping, after transport success. No watched-configuration write. |

Every hook runs under the injected lock. Before activation the adapter requires a
known driver mode, established ownership/preserve-profile/input lifecycle,
no active contacts or key conflicts, and system NumLock **known on**; it does
not turn NumLock on. Disable releases and verifies the owned ledger before the
transport call. Completion rechecks profile/input readiness and requested mode.
Success remains bookkeeping, not hardware readback.

The source integration must make **every** producer participate in that same
lock, lifecycle gates and coordinated controller/dispatcher bookkeeping. Readiness
fields are strict callback obligations, not evidence that the existing driver
meets them. Do not set them to `True` as a workaround. Contacts and keys refer to
the driver's controlled input/accounting; no global key recorder is introduced.

### Refusal versus uncertainty

For `PRESERVE`, `DeviceRequestRefused` now explicitly guarantees that no mutation
was attempted **and** no existing uncertainty is hidden. Valid-known-state
readiness, contact and NumLock admission refusals retain the controller's prior
state, return `refused`, and advance admission/completion generation normally.

Unknown/malformed mode evidence, invalid or unknown counts and inconsistent
bookkeeping remain conservative errors, not harmless refusals. Readiness blockers
cannot mask those conditions. Observation exceptions and reentrancy also remain
conservative. `MANAGED` never uses the typed device refusal to excuse possible
prior preference writes.

The adapter latches uncertainty **before** release or transport. Any subsequent
failure—including commit/readback validation, interrupts and a misplaced typed
refusal from a mutating hook—keeps that terminal gate. There is no automatic
retry, rollback or stale-state recovery. Controller reconciliation alone cannot
reopen a faulted adapter; the owning driver must resolve device/input uncertainty
and retire the lifetime. Adapter preflight is a non-reserving diagnostic, not a
bypass around admission or generation checks.

`close()` gates adapter changes after acquiring the shared lock; it is **not a
bounded wait, cancellation, key release or device shutdown**. Close dispatcher
admission first, then quiesce/join producers outside the lock they need to exit.
An in-flight transport may still require owner recovery before releasing its
resources. The ordinary GUI must never wait on this hardware lock.

On 2026-10-22, 59 controller and 39 adapter tests passed; all 228 pure Python tests
passed. Independent fake-only review and repeated suites checked hook ordering,
no preference/NumLock calls, shared-lock exclusion, release accounting, close,
post-mutation faults and controller reconciliation. A regression first reproduced
unknown driver evidence being misclassified as harmless; validation ordering was
fixed before commit. None of these checks executed a whole driver or real I/O.

## Selected mode-3 interaction

On 2026-10-23, the owner explicitly chose to retain the current driver's normal
mode-3 interaction: **disable tap-to-click while using NumberPad and enable it
again on exit**. This supersedes the earlier exclusive-profile recommendation.
Pointer movement is not the same as tap-to-click; this decision does not ask for
a new grab that blocks the pointer or for numeric touches that also click.

`Mode3DriverAdapter` and `Mode3DriverHooks` now implement the selected transition
ordering under the same injected driver lock:

1. Enable: validate coherent mode-3/input readiness; write tapping OFF and verify
   a strict False readback; run enable transport; commit/check memory.
2. Disable: validate readiness; release/check owned keys; run disable transport;
   write tapping ON and verify a strict True readback; commit/check memory.

`DriverObservation.mode3_profile_ready` is separate from preserve readiness. Use
`Controller(adapter, tapping_policy=TappingPolicy.DRIVER_MODE3)`; it delegates
settings and device work as one driver workflow. The existing preserve adapter
still forbids preference writes; it is not mislabeled or weakened.

This deliberately forces tapping ON after successful exit, including if it was
OFF before entry. It matches the selected mode-3 outcome, not a saved-preference
restoration scheme. No compare-and-set/revision contract is asserted. External
writers can still change a setting after a checked readback; no lifetime lease
or continuous monitoring is claimed. Source adoption must keep input eligibility
and tapping knowledge coherent and propagate failures rather than silently
returning success.

Unlike the legacy disable ordering, tapping is enabled only after disable
transport completes. A failed disable does not quietly re-enable tapping while
the physical mode may still be active. Other partial failures latch uncertainty;
no automatic retry, fallback writer or hidden restoration is added.

All 65 controller and 56 driver-adapter tests passed, including fail-before/after
setting writes, mismatched readbacks, failed transport, typed admission refusal
and lock exclusion. These are fake-only tests. The active driver was not changed,
and whole-driver/API/GUI integration remains separate work.

## X11 tapping setting hooks

`integrations.numberpad.x11_tapping.X11TappingAdapter` now supplies concrete
setting hooks for mode-3 adoption inside the sole owning driver. Construction
requires an explicit numeric XInput device ID, exact expected device-header name
and driver-owned lifetime ID. It performs no discovery or I/O. Bind its
`set_tapping_enabled` and `read_tapping_enabled` methods to `Mode3DriverHooks`;
there is no executable entrypoint, service installation or GUI-side writer.

The adapter pins `/usr/bin/xinput`, uses argument vectors rather than a shell,
and has no `PATH`, desktop-daemon or other-backend fallback. The setter checks a
single explicit integer-property command's exit status. The separate reader
verifies the expected header and parses exactly **`libinput Tapping Enabled`**,
not `libinput Tapping Enabled Default`. Missing, duplicated, malformed or
non-Boolean current values fail closed. The mode-3 adapter performs the setting
readback before proceeding; setter exit success alone is insufficient.

The default runner bounds both pipes to 64 KiB combined and command completion
to two seconds, with owned process-group cleanup and a one-second bounded reap
wait on failure. OS process creation and uninterruptible kernel work are not
hard-real-time bounded. A timeout, interrupt, output overflow or failed command
may follow an applied setting write: errors propagate without retry/rollback.
Diagnostic annotation is best-effort, including on Python versions without
`BaseException.add_note`, and cannot replace the primary failure or skip reaping.

XInput IDs can be reused. An expected header and opaque lifetime token are
consistency inputs, **not hardware identity or a server-side lease**. Before
every operation the owning driver must validate its device/model/hotplug lifetime
under the shared lock and retire stale bindings. These hooks do not prove model
support, Wayland behavior, global preference persistence or immunity to external
setting changes after readback. They do not implement `MANAGED` atomic preference
ownership or the preserve-only adapter's no-write contract.

On 2026-10-23, 26 pure X11 tests and six integration tests passed. The latter wire
the real X11 adapter, mode-3 adapter, controller and dispatcher together with a
synthetic command runner. They verify both initial preference values, actual
versus opposite `Default`, OFF/readback/enable and disable/ON/readback ordering,
setter failure after simulated application, mismatched readback, no premature
re-enable on failed disable and mutation-free admission refusals. No test calls
a live setter. All 283 pure Python tests passed. The only live XInput command
used while implementing this step was read-only `--help`.

Run these checks without a display or XInput installation:

```sh
python3 -B -m unittest discover -s tests -p 'test_numberpad_x11_tapping.py'
python3 -B -m unittest discover -s tests -p 'test_numberpad_mode3_x11.py'
```

Python 3.11 and 3.13 were exercised. Python 3.10's missing annotation API was
simulated, not validated with an installed 3.10 interpreter. Actual X11 setting
writes, full driver adoption and hardware behavior remain untested by this step.

## Remaining in-driver integration boundary

The [selected real-source binding](numberpad-source-adoption.md#selected-real-source-binding)
now routes the extracted listener, press/release and reset definitions through
contact/frame and owned-key accounting under the shared lock. Selected source
idle/wake/brightness paths also use that boundary, with runtime-only post-ack
commits, no persistence claims, and no idle while contacts/owned keys remain.
These paths have
exact-source fake acceptance, including per-slot release and interrupted close.
The binding deliberately refuses public control readiness because the remaining
owners below are not adopted. The installed source and private candidate are
unchanged; this is not a complete profile or a deployment handoff.

The static audit found that a GUI-side writer or API-only lock would not fix the
existing driver's independent mutation paths:

- Gestures, saved-state reloads, NumLock polling, touchpad-status polling,
  inactivity and cleanup can all change the mode.
- Brightness/wake/idle, uinput/keymap replacement and emitted key/button events
  also need the same mutation/lifetime boundary.
- Mode 3 changes tapping; some paths emit global NumLock before hardware success.
  The NumLock poller disables the pad when system NumLock is off, even when the
  enable-via-NumLock configuration flag is disabled.
- Held-key bookkeeping can be cleared before release; disabling can skip later
  release processing. Shutdown performs writes before quiescing producer threads.

The selected mode-3 integration must route tapping writes and transport through
one owning transition boundary across **all** these paths. The earlier preserve
profile would instead prohibit tapping writes; it is no longer the GX650RX
integration target. Independently, establish numeric behavior with system NumLock
off or refuse activation unless it is known on, release owned keys before losing
their bookkeeping, and serialize shutdown with any still-running transport
operation.
No watched-config edit, restart-as-toggle or competing device writer is an
acceptable replacement for this integration.

Keeping tapping enabled can produce normal desktop taps alongside numeric
input, while grabbing the touchpad changes pointer behavior. The owner has now
resolved that choice in favor of existing mode-3 tap suppression; a green fake
suite must not silently substitute either alternative. The transport candidate
is still intentionally not offered as an installer or live GUI backend.

### Compatibility gate found before whole-driver adoption

The pointer-policy decision below was resolved on 2026-10-23 by choosing existing
mode-3 tap suppression, now implemented in the unwired adapter above. The gesture,
input-lifetime and source-adoption work remains; this historical audit is not a
remaining request to choose an exclusive pointer profile.

A second read-only audit of the exact pinned source on 2026-10-22 confirmed two
specific conflicts; it changed no files or settings and verified the source hash
before and after inspection:

1. **Pointer semantics:** activation at lines 1339–1342 and deactivation at
   1369–1374 either manage a grab or change tapping. Mode-3 tap suppression cannot
   simply be removed while claiming identical numeric-touch behavior. The
   alternatives are non-grabbing coexistence (numeric touches may also click),
   exclusive numeric input (pointer input suppressed while enabled), or retaining
   preference writes under an explicitly selected mode-3 contract. The owner
   selected the last option: checked tap suppression/re-enable, not atomic saved-
   preference restoration. Exclusive numeric input was an earlier proposal and
   is not the selected direction. It would also require grab ownership and cleanup.
2. **Gesture timing:** lines 2221–2224, 2258–2272 and 2298–2300 submit transitions
   while a physical touch/slide is still active. Clearing slot/key bookkeeping
   at 1411 and 1158–1178 does not mean fingers are up. Reporting zero contacts
   after that reset would falsify the adapter's admission evidence. A coherent
   redesign records one gesture-local explicit desired-state intent/generation
   and submits it once after an authoritative all-contacts-up frame and resolved
   key releases. Busy/stale/refused outcomes discard the intent; there is no
   automatic retry or dispatcher backlog. The selected source rewrite now
   implements that release boundary with a real contact gate, but does not change
   the installed gesture behavior or complete adoption of other producers.

Saved-mode reload (1513, 1559–1560), uinput replacement (226–237, 417–421),
swallowed release failures (1768–1790) and cleanup ordering (2521–2543) still
require corresponding source rewrites. A complete profile cannot be claimed by
binding today's legacy functions to the new hooks or setting readiness flags.
The next whole-driver implementation must name its pointer behavior and gesture
change explicitly; its acceptance is a new profile trial, not a repetition of
already-confirmed basic NumberPad use.
