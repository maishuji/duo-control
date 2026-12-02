# NumberPad implementation plan

This is the ordered implementation path from the current source-adoption slice to
a usable experimental NumberPad control. It is **not a claim that the feature is
finished**. Keep the working installed driver unchanged during implementation and
isolated acceptance. Do not replace it or enable a second hardware writer as a
routine test.

## Fixed target and baseline

- Retain the owner's chosen mode 3: tap-to-click OFF before enable, ON after
  successful disable, without a new exclusive pointer grab.
- Keep one owning driver, the shared mutation lock, acknowledged owned-key
  releases, authoritative contact recovery and one bounded command worker.
- Successful transport means driver bookkeeping, not physical device readback.
  Failed/uncertain mutations never cause a fallback writer or automatic retry.
- Saved `enabled`, `idled` and brightness preferences are not live observations.
  The GUI never controls the pad by rewriting the legacy configuration file.
- Preserve the independent CLI and default read-only application/package builds.
- Do not repeat the owner's already-accepted basic keyboard, display or NumberPad
  usability checks merely because another software layer was added.

Baseline at `a36db41`: 422 pure Python tests passed. Selected real input/reset,
gesture, transport, idle/wake and brightness paths have fake acceptance; complete
owner coverage, lifecycle and a live endpoint do not. See the
[source-adoption evidence](numberpad-source-adoption.md) and
[integration workbench](numberpad-driver-integration.md).

## Execution rules

For each completed logical step: observe a relevant failing regression where
possible, implement the smallest complete behavior, run focused then broader
checks, review the diff, and create one focused local Conventional Commit using
the verified repository-local identity. Do not push. Keep related documentation
with its implementation and distinguish fakes, isolated runtime and hardware
acceptance.

Parallel work is allowed only with disjoint write scopes. Integration of shared
runtime files is serialized. A count of passing tests is evidence for those
paths, not permission to set production readiness to `True`.

## 1. Configuration snapshots and safe reload

**Implement**

1. Parse bounded legacy INI bytes into an immutable, versioned policy snapshot,
   using the pinned source's actual key names and documented defaults.
2. Validate booleans, finite numeric ranges, mode 3 and model-supplied brightness
   data before changing runtime memory. Report unsupported settings explicitly.
3. Ignore saved operational flags as commands/readback. Keep source-file reads
   explicit and read-only; no implicit configuration writer or persistence claim.
4. Apply a complete snapshot under the existing owner lock only at a safe,
   quiescent boundary. Reject stale revisions, active work/contacts/owned keys,
   closing and faulted lifetimes without partial publication.
5. Advance policy identity and invalidate stale eligibility consistently. Do not
   infer that applying a preference applied a hardware change.

**Gate:** malformed or concurrently changed input cannot partially update memory;
reload never emits input, changes tapping, sends I²C or starts a service. Source
reload/save paths must be redirected or made unreachable before this owner is
considered adopted. Writable preference persistence is not needed for the first
on/off API; any later writer needs its own external-edit preservation contract.

**Checks:** synthetic INI and temporary-file tests; byte/hash sentinels; reload
versus pending command, contact and shutdown races; exact-source rewrites.

**Implementation progress (2026-10-26, 100% of this milestone):**
`ConfigurationReloadOwner` is admitted only after the selected bootstrap completes.
It performs caller-triggered reads of one explicit bounded regular file, rechecks the
same runtime instance/lifetime after the read, and delegates the revision-checked
application to the sole `ControlledDriver`. It intentionally exposes no watcher,
save, persistence, or implicit host-path behavior. Retirement rejects late reloads.
The owner/bootstrap focused tests and the full 693-test Python 3.11 suite pass.
External writable persistence remains deliberately out of scope for the first action
API and would require a separate external-edit preservation contract.

## 2. Observations, mode policy and inactivity producer

**Implement**

1. Collect bounded read-only NumLock/touchpad observations outside the mutation
   lock. Unknown, denied, error and stale knowledge are distinct from OFF.
2. Evaluate a single immutable observation against its captured runtime instance,
   generation, policy revision and monotonic activity time.
3. Give disable conditions priority over idle. Idle requires acknowledged awake
   mode, authoritative all-up contacts and resolved owned keys. Polling does not
   refresh activity time or optimistically commit requested state.
4. Consume one decision only after freshness/lifetime/admission revalidation;
   discard busy/stale/refused decisions without a retry queue.
5. Replace legacy polling/inactivity mutation bodies. Run periodic scheduling in
   an owned, stoppable producer; never hold the hardware lock during reads, sleep
   or joins.

**Gate:** a late reader or configuration change cannot submit an action against a
new lifetime. No synthetic NumLock or other hidden input is added by polling.
The existing known-on NumLock activation prerequisite must remain visible; parity
with the original driver's NumLock effects must be assessed explicitly before
claiming full behavioral compatibility, not silently changed.

**Checks:** fake clocks/readers; OFF/unknown/error matrices; stale/out-of-order
observations; disable-versus-idle priority; activity during delayed reads; stopping
with a reader or command pending; exact-source producer coverage.

## 3. Layout, recognizer helpers and input lifetime

**Implement**

1. Inventory the remaining reachable recognizer and mapping helpers from the
   pinned source. Adopt their needed paths or explicitly disable unsupported
   optional features before those paths become reachable.
2. Validate layout/geometry/keymap inputs without executing arbitrary layout
   configuration. Preserve actual slot capability separately from a recognition
   preference such as `multitouch`.
3. Release and acknowledge the old owned ledger before replacing input resources;
   quiesce producers outside the lock and revalidate lifetime at publication.
4. Cancel stale gestures and require coherent contact resynchronization after a
   layout, selected device or stream lifetime change. Preserve the old resource
   and unresolved ownership on failed replacement.

**Gate:** no direct legacy send, foreign release, untracked chord or silent keymap
swap bypasses the selected input boundary. Unsupported branches are explained,
not represented as working. No global keyboard recorder is introduced.

**Checks:** layout change while pressed, repeated/chord input, partial release,
replacement failure, device-ID reuse, unsupported helper reachability and actual
rewritten definitions with fake inputs.

**Current resume point (2026-10-25):** a pinned upstream source review identified
GX650RX profile `04F3:31F7` → `gx551` at commit
`0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2`; its 5×4 grid and left/right 20-unit
offsets are a bounded immutable profile. `LinuxTouchpadGeometryProvider` now reads
`EVIOCGABS_X/Y` through a read-only fd, checks character-device/dev_t and the exact
selected identity before and after the ioctls, then calculates the grid bounds and
cell dimensions. Five fake-backed tests cover success, identity drift, error paths
and refusal when offsets consume the axis. `SelectedLayoutRuntime` now binds this
geometry and the active X11 keymap to the selected `ControlledDriver` lifetime.
Publication requires disabled, authoritative all-up state and an empty acknowledged
owned-key ledger. The profile remains unpublished to an input writer, and icon/slide
paths remain refused. No host axis ioctl, installed settings or upstream code
execution was performed. Wayland keymap ownership remains optional milestone 8, separate from the X11 core gate.

**X11 keymap mapping progress (2026-10-25):** pinned source review confirms the
Xlib lookup, keycode-minus-eight conversion and levels 0–3 modifier rules. A bounded
xmodmap capture repeats key and modifier queries around one another, rejects differing
output, and fingerprints content into a local generation. An isolated Xlib child
accepts the core `MappingNotify` fallback and explicitly selects only XKB
`XkbMapNotify`; it selects no keypress, state, control, LED or window events. A
network-isolated Debian 12/Xvfb probe changed one keycode only inside the disposable
server and received the expected fixed `MAPPING` marker. `SelectedLayoutRuntime`
composes this monitor with selected touchpad geometry, checks runtime/device/profile/
display identities, resolves every GX650RX profile symbol, and publishes one immutable
composite generation. It rechecks geometry on refresh and retires both sources on
mismatch or capture failure. `prepare_refresh()` stages changed evidence without
replacing `current`; no immediate publish shortcut is exposed. `ControlledDriver`
commits a staged generation only while disabled, all-up, not dirty, and with an empty
acknowledged owned-key ledger. The published resolver rejects stale, retired, NumLock
or unowned mappings and is authoritative for symbolic recognizer lookup. A regression
proves a staged generation cannot retarget a live contact. Both full 670-test suites
pass under Python 3.11/3.13. The listener's successful `XOpenDisplay` handshake and
the provider's exact-display xmodmap calls establish authenticated live connections;
the display string is not a cryptographic persistent server identity, and separate
X11 requests remain non-atomic. Connection loss retires the monitor rather than
falling back to stale evidence. No input writer is enabled and no keypresses are
captured. Wayland is excluded from the core gate and tracked in optional milestone 8; it requires compositor-client keymap and keymap-event ownership.

## 4. Complete bootstrap, resynchronization and shutdown

**Implement**

1. Assemble a candidate whose enabled producers all use the adopted paths. Audit
   every reachable transport, input, preference and mode mutation against the
   pinned source; no uncontrolled legacy worker may run alongside it.
2. Acquire actual selected-device metadata and coherent type-B recovery state,
   including current slot and supported touch state. Never fabricate all-up from
   recognizer reset arrays or saved flags.
3. Define explicit startup mode establishment and lost-acknowledgment recovery.
   Unknown state cannot be promoted by a saved Boolean or a new instance ID.
4. Stop admission first, quiesce producers, finish or report pending operations,
   release owned keys, and retire resources in that order. Timeouts do not mean
   cancellation; no unsafe resource teardown follows a timed-out wait.
5. Derive readiness from the real selected lifetime and verified producer wiring,
   rather than a caller-supplied checklist or test-only observer override.

**Gate:** complete candidate acceptance finds zero reachable bypass writers and no
injected `ready=True` shortcut. Every missing owner is either implemented or made
unreachable by the actual bootstrap with its unsupported feature documented.

**Checks:** startup failures at each stage, lost streams and hotplug, partial
transport/input errors, blocked readers/writers, shutdown interruption, repeated
close and restart identity. Isolated fake-backed full-candidate execution belongs
to step 7; do not import the full installed module on the host for convenience.

**Implementation progress (2026-10-26, 100% of this milestone):** an identity-bound
`LinuxTypeBContactProvider` now brackets current-slot and optional BTN_TOUCH reads
with repeated full tracking-ID vectors, rejects observed concurrent change and
commits through `ControlledDriver.recover_contacts()` only after selected-lifetime
validation. Production controller state starts UNKNOWN. Initial preferences can load
without inventing mode, and DISABLED is reconciled only after acknowledged release,
disable transport, tapping-ON readback and memory commit; any attempted failure is
terminally uncertain. `SelectedLifecycleOwner` stops admission, waits for bounded
quiescence, releases owned keys once, retains uinput after failure for explicit
recovery, and retires input last. Layout teardown now waits for producer/dispatcher
quiescence. `SelectedRuntimeBootstrap` sequences configuration, coherent all-up
recovery, mode establishment, layout, monitored observations and legacy-poller
exclusion, then derives readiness from the completed owner instead of a Boolean.
Six hundred eighty-nine tests pass on Python 3.11/3.13. The recovery boundary
requires an owner-confirmed complete drain before consuming a type-B snapshot; the
bootstrap failure matrix covers layout, observation and producer-start failures; and
replacement coverage proves a retired runtime cannot restart and a new lifetime gets
a new dispatcher identity. Full selected-source execution belongs to milestone 7,
while config reload/persistence ownership belongs to milestone 1; neither is
silently counted here.
The bootstrap remains nondeployable and does not authorize host or hardware use.

## 5. Acknowledged endpoint, independent CLI and GUI

**Implement**

1. Export the versioned snapshot/desired-state API **inside the owning driver**,
   only after step 4. No client-triggered autostart or separate raw writer.
2. Bind requests to the selected unique bus owner and runtime instance; enforce
   the peer/user boundary, bounded admission and explicit generation conflicts.
   Expose no arbitrary configuration, input or I²C method.
3. Add read-only CLI status and explicitly opt-in writes with typed results. Use
   the existing Rust dependencies and Rust TDD; no GTK dependency in the CLI.
4. Add GUI observations and the experimental action with fresh eligibility,
   per-action confirmation, stale-result rejection and normal-close semantics.
   Service-running status remains separate from mode/control readiness.
5. Cover absent/old/ambiguous endpoints, busy, unknown and uncertain outcomes.
   Neither client retries a timed-out mutation automatically.

**Gate:** a private-bus full-stack test exercises the actual server dispatcher and
client, not just equivalent mocks. Default builds and read-only Debian packages
cannot acquire a NumberPad writer through feature unification or injected cfg.

**Checks:** private-bus peer/owner/restart tests; CLI regression tests; GTK fixture
acceptance; default/feature build guards; client disconnect/timeout and late reply.

**Implementation progress (2026-10-26, 100% of this milestone):**
`NumberPadEndpoint` is admitted only after the selected bootstrap and is bound to
the sole driver's lifecycle and dispatcher. `NumberPadBusAdapter` now exposes the
fixed `GetSnapshot`/`SetEnabled` contract without owning or starting a bus, and
refuses unadmitted or retired owners. The Rust CLI has a typed no-auto-start
D-Bus client, read-only `duo-control numberpad status`, and explicit
`numberpad enable/disable --experimental-numberpad-write` actions that submit the
observed instance/generation and return typed outcomes without automatic retry.
The GUI now offers a confirmation-gated enable/disable action, refreshes the
instance/generation immediately before each request, rejects stale action replies,
and displays busy/conflict/uncertain/unavailable outcomes without retrying. The
bus adapter requires an explicit fail-closed peer authorization callback, fixed
service/object/interface names, and never auto-starts the owner. The actual
owner-bound adapter was exercised by a GI client on a disposable private bus for
status, unchanged request, stale-instance conflict and no-auto-start behavior.
Default CLI builds expose status only; write commands require the dedicated
`experimental-numberpad-writes` feature plus the explicit flag. Python's 700-test
suite, Rust library/GUI tests, CLI checks and private-bus smoke pass. Full Rust
doctests remain limited only by the installed rustdoc check-cfg/toolchain mismatch.

## 6. Candidate assembly and packaging

**Implement**

1. Produce a fresh, inspectable candidate bundle with exact input/output hashes,
   upstream GPL text, modification notices and original module licenses.
2. Keep the CLI/GUI development packages separate from any modified-driver
   package. No implicit service replacement, restart, permissions or policy edit.
3. Validate install/upgrade/remove behavior and preservation of unrelated owner
   settings in a disposable root/container; document compatibility differences.
4. Prepare an exact backup/rollback manifest and refusal on source/version drift.

**Gate:** artifacts are reproducible from reviewed inputs and cannot silently
replace the installed working driver. Package testing uses owned disposable
resources, never the host package database as a sandbox.

**Implementation progress (2026-10-26, approximately 50% of this milestone):**
The CLI and read-only GUI Debian builders now emit a deterministic sidecar
manifest beside each package. It records the clean source revision, Cargo
version, Rust compiler, exact read-only feature set, artifact size and SHA-256,
pinned NumberPad GPL provenance and license hashes. The manifest explicitly
states that the candidate has no NumberPad writer, does not replace or restart
the installed driver, and does not mutate host keymap or NumLock state. The
The manifest is a provenance gate only. The unprivileged GUI package smoke now
verifies the sidecar and exercises isolated unpack, metadata-only upgrade,
remove, purge and preservation of an unrelated configuration file without
running package maintainer scripts. Both read-only CLI and GUI package lifecycles now pass in private dpkg roots:
sidecars are checked, payloads are unpacked, metadata-only upgrades preserve the
payload, remove/purge remove owned files, and unrelated configuration remains
unchanged. A separate rollback manifest builder now records exact relative paths,
modes, sizes and SHA-256 values for
owner-selected files, binds them to the candidate source revision and package
version, and verifies drift without performing any restore. It refuses path
escape, symlink, identity and content changes; authorized recovery execution is
still intentionally out of scope. A deterministic candidate bundle now verifies
both read-only package identities and includes only the two packages, their
sidecars and a bundle manifest with fixed ownership and timestamps. Writer
artifacts, mixed source revisions and mixed package versions are refused.

**Packaging gate status (2026-10-26): 100% complete for the isolated software
candidate.** The release-boundary policy is documented in
[`numberpad-candidate-release-policy.md`](numberpad-candidate-release-policy.md).
The remaining broader distribution matrix, external publication decision and
hardware/installed-driver acceptance are explicitly outside this packaging gate
and do not authorize writer activation.

## 7. Isolated runtime, then bounded target acceptance

**Implement and verify**

1. Run the complete candidate with fake input/I²C and a private bus/display in a
   disposable environment. No host device, display, session-bus, home or Docker
   socket mount. Bound time/output/resources and clean only owned resources.
2. Exercise the complete startup → interaction → policy → close path, including
   injected failures. Validate software behavior separately from hardware.
3. Only after the software gates pass, prepare a bounded trial that switches the
   sole driver owner, preserves the original and has an independently usable
   recovery path. Stop on uncertainty instead of retrying or launching a second
   writer.
4. Record target observations for the new integration, without demanding repeats
   of previously accepted basic operation.

**Real stop conditions:** unavailable identity/permissions or isolation, changed
source/version, missing recovery, a failing security/lifecycle gate, or a risky
host-driver replacement not covered by explicit trial authorization. These are
not reasons to stop safe implementation and fake-backed tests earlier in the plan.

**Implementation progress (2026-10-26, approximately 80% of this milestone):**
`IsolatedRuntimeCandidate` now composes one injected selected bootstrap and owns
only the candidate's start/readiness/shutdown boundary. It refuses restart, runs
nominal startup through the real dependency-ordered bootstrap, exposes the
admitted owner-bound endpoint, and advances bounded ordered shutdown without
forcing cancellation or tearing down resources after a timeout. Candidate tests
cover nominal endpoint access, terminal bootstrap failure, retirement and restart
refusal. Stream-loss recovery now requires an owner-confirmed complete drain
before consuming a coherent snapshot, and hotplug retirement stops endpoint
admission before shutdown. The full Python suite now passes 709 tests. The selected gesture path is exercised
inside the candidate and refuses numeric emission while the acknowledged runtime
is disabled, emitting no key event. The core software candidate gate is complete;
separate target/hardware acceptance remains open.

## 8. Optional Wayland backend

Wayland is intentionally excluded from the core NumberPad milestones and grouped
here as an optional backend. It must be implemented only for a compositor session
that the owner explicitly provides.

**Implement and verify**

1. Bind one compositor client to the selected Wayland seat and receive only its
   keymap and input events; never inspect a global recorder or another client.
2. Use compositor-delivered keymap generations and identity-bound touchpad/layout
   evidence; refuse stale generation publication while contacts or owned keys are
   unresolved.
3. Reuse the core endpoint, lifecycle, contact recovery and no-auto-start policy;
   do not create a Wayland-specific writer or bypass the selected owner.
4. Validate in a disposable Wayland session with a fake compositor/input source,
   then separately record target observations. X11 evidence cannot close this gate.

**Gate:** compositor ownership, keymap event handling, input lifetime, recovery and
shutdown all pass in an isolated session. No Wayland support is inferred from the
X11 candidate or from native library discoverability.

**Implementation progress (2026-10-27, approximately 85%):**
`WaylandKeymapMonitor` defines a fake-backed compositor boundary. It binds
immutable keymap snapshots to one selected client, seat and runtime lifetime,
requires monotonic generations, and retires permanently on malformed evidence,
cross-seat data, startup failure or session loss. `NativeWaylandRegistry` now
uses only the public `libwayland-client` registry/marshal ABI to enumerate the
active compositor and bind the single advertised seat long enough to receive
its initial XKB keymap blob. The native smoke captured 48 globals, one seat and
an XKB format-1 keymap of 66,278 bytes, then disconnected. No surface, pointer,
key-event consumer or global recorder is used. The captured blob is parsed in
memory with `libxkbcommon`; the active session resolved named keys `AE01`,
`AE02`, `KP1`, `KP2` and `KP5`.
`WaylandHybridRuntime` composes the selected keymap monitor with the
identity-bound Linux type-B contact provider. It requires authoritative all-up
contacts and an injected owner quiescence gate before publishing a new coherent
snapshot. A received keymap generation remains staged across a busy-contact or
non-quiescent refresh refusal and is retried on subsequent refreshes rather than
being silently consumed. Session-loss recovery requires a complete drain and a
fresh selected monitor. Input/contact integration and recovery are covered in
fake-backed runtime tests. An explicit active-session smoke combines the real compositor
keymap/XKB evidence with private contacts and confirms epoch `1 -> 2` after
owner-confirmed recovery. Full real contact/session acceptance remains open. A
normal Wayland GUI cannot observe global touchpad contacts through its own
surface/focus events. **This does not require a compositor-specific contact
protocol for the selected-driver design:** the pinned installed driver already
opens its selected Linux `/dev/input/eventN` touchpad and includes Wayland keymap
and KWin tap-to-click paths. The actual target blocker observed on 2026-10-27 is
that `asus_numberpad_driver@maishuji.service` is failed: its unit forces
`XDG_SESSION_TYPE=x11` and its local drop-in sets `DISPLAY=:0` in an active KDE
Wayland session (`WAYLAND_DISPLAY=wayland-0`). The journal reports an X11
connection failure. The manager already has `XDG_SESSION_TYPE=wayland` and
`WAYLAND_DISPLAY=wayland-0`, but the unit overrides the session type and the
instance drop-in overrides `DISPLAY`. The current `04F3:31F7` touchpad has moved
to `event3` (KWin `tapToClick=false`); `event8` now belongs to a distinct
`04F3:2A5A` device. Event numbers must not be reused from X11-era evidence.
An isolated `KWinTappingAdapter` now checks KWin's selected `sysName`, name,
vendor/product, touchpad and enabled properties against a live Linux
`DeviceIdentity`; it makes a single property-set request and leaves strict
Boolean readback to the serialized Mode 3 owner. Fake tests pass and a
read-only active-session property smoke matches the current touchpad. The
adapter is not yet wired into `ControlledDriver`, and no live KWin write was
attempted. The pinned driver itself still has fallback tapping behavior and
lacks the owner-bound guarantees required here. Before any host change, follow
the [Wayland service investigation and recovery plan](numberpad-wayland-service-recovery.md):
preserve the exact unit/drop-in and recovery path, confirm one writer and
review Wayland startup/tapping semantics. A bounded sole-owner restart/trial
requires separate authorization. No exclusive grab or global recorder is an
acceptable workaround.

## Current checkpoint

Implemented slices: immutable parsing and quiescent runtime reload; detached
policy and stoppable scheduling; selected-owner observation consumption with
atomic command-reservation revalidation; required selected keyboard/touchpad
identity metadata and a reader factory that checks each evidence source; nine
pinned numeric movement/lookup helpers and a fake-backed X/Y listener path. The
suite had 624 passing tests on Python 3.11 and 3.13 at the last full run. `LinuxInputIdentityResolver`
resolves event/sysfs/dev_t/sysfs-inode identities read-only. The XInput/NumLock
providers were exercised read-only on the GX650RX: touchpad event8 reported ON
and keyboard event9's NumLock LED reported OFF. Physical `EV_KEY` inventory,
all-keyboard `EVIOCGKEY` reads and the explicit composed Linux-reader factory now
have fake-backed coverage; the conflict ioctl has not been run against host
keyboards. A static hash check verified the installed source still matches the pin.
The old source starts separate NumLock, touchpad and idle/inactivity threads; the
last can synthesize a NumLock toggle. Detected identity drift now permanently
closes selected observation/command admission. `LinuxInputLifetimeMonitor` now
subscribes to kernel input add/remove events; its worker starts before the
observation producer and retires the owner on matching events or monitor failure.
`ControlledDriver.install_observation_poller_hook()` binds the strict boolean
startup hook into rewritten source globals. Synthetic rewritten startup confirms
that a monitored owner starts before all three legacy threads are skipped; absent
owner preserves the original starts, and an invalid result fails before starting
any. The netlink monitor's live read-only bind/start/stop smoke passed without
receiving an event; input ioctls and the full upstream module were not run. The
rewritten derivative remains nondeployable until later candidate assembly and
acceptance.

Milestone 2 implementation is complete. For milestone 3, the pinned GX650RX→`gx551`
profile is represented as bounded inert data and an identity-revalidating read-only
ABS-axis geometry provider has fake-backed coverage. It is not yet composed into the
selected `ControlledDriver` lifetime. Active X11/Wayland keymap acquisition/change
and safe replacement with held contacts/owned keys remain. Keep icon/slide and other
unsupported paths refused until those owners and recovery are implemented. No host
axis ioctl, installed settings or upstream code execution was performed. Milestone 4
still needs a complete isolated candidate and proof of poller exclusion through
runtime, identity loss and shutdown. Preserve the known-NumLock activation
prerequisite and do not retain the unsafe legacy synthetic-toggle path. No complete
step gate or later deployment gate is closed merely by these slices. The final
feature remains the usable experimental control, not a set of individually green
helpers.
