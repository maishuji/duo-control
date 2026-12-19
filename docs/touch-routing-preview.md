# GX650RX X11 touchscreen routing preview

**Scope:** This report covers the original two-panel planner and its observation adapters. The [desktop alpha](../README.md#use-the-desktop-alpha) uses a separate session-only worker in `src/gui_touch.rs`. It can change the finger device’s libinput calibration matrix and supports external destinations. The planner tests below do not validate that worker.

`src/touch_routing.rs` is an **inert geometry planner and captured-output
parser**, not a touchscreen control. Its separate host observation adapter
executes only read-only XInput listings; there is no XInput setter, CLI
command, GUI switch, authenticated session reader, or persistent profile.
The default binary does not invoke it. It does not open input event streams
or change any desktop setting.

## Scope and geometry

The initial target is the owner's observed GX650RX X11 layout: `eDP` is the
upper 3840×2400 output, `DisplayPort-0` the lower 3840×1100 output. The
physical finger touchscreen `ELAN9009:00 04F3:2A5A` is **not** the separate
ASUE140F NumberPad touchpad. The owner observed three lower-to-upper finger
positions (centre, top-left, top-right) corresponding to the same positions on
the upper screen in the current X11 session. This does not identify the cause
of the mapping or establish click, stylus, multi-finger or Wayland behavior.

The planner requires exactly one matching physical finger candidate and exactly
two connected, enabled, unscaled, unrotated outputs named as above. It refuses
other layouts, overlapping/side-by-side outputs, missing/ambiguous devices and
malformed XInput matrix readback. A bounded parser accepts both XInput matrix
lines from one captured `xinput --list-props` response, rejecting missing,
duplicate, malformed and nonfinite values; it ignores XInput's separate
`libinput Calibration Matrix Default` line. A bounded XInput-list parser
selects only the unique ELAN finger slave pointer ID, not the stylus entry; that
numeric ID is ephemeral. Another bounded parser reads the captured `Device Node`
and decimal `Device Product ID` (VID:PID), refusing
missing/duplicate/malformed properties and non-event nodes. A read-only X11
observation on 2026-10-31 found ELAN finger XInput ID 22, event10 and
1267:10842 (`04f3:2a5a`); these IDs can change. Neither parser is a live
reader or proof that two properties form an atomic snapshot. A `System` profile
returns no plan; a `Relative` profile is refused because it cannot be derived
from an absolute coordinate transformation. Upper/lower absolute previews derive a normalized
rectangle from the **observed** output positions and sizes, not the fixed
fractions in the owner's script. They propose resetting the libinput calibration
matrix to identity and applying a target-region XInput coordinate transformation
matrix, while retaining both observed matrices in the preview. The exact
planner-generated matrices and their interaction on the physical ELAN have
**not** been validated. A separate disposable libinput touchscreen
trial below confirms only that two properties can be changed and restored on
an isolated X server.

The additional pure `preview_observed_touch_route` compares two *caller-supplied*
X11 session labels, XInput IDs, device nodes, physical lifetime labels, device
metadata, full layouts and matrix readbacks before producing the same inert
preview. It rejects empty provenance and any changed value; equality is not
a trusted read-only adapter. There is still no source that obtains, validates or
binds these values to the real X server, sysfs lifetime or an independent
recovery owner. Fake tests cover replacement with a reused XInput ID, session,
node, property, device and layout drift; none is a host read or write.

The separate read-only `touch_routing::sysfs` binder checks that a captured
`/dev/input/eventN` is a character node with the same major/minor reported by
`/sys/class/input/eventN/dev`, the expected ELAN input name, and a resolved
sysfs path under an allowed root; it records filesystem/inode evidence and
refuses changed evidence on a later call. Six fixture/metadata tests cover
missing or replaced paths, mismatch and symlink escape. It **stats**, but never
opens or reads, the event node. Neither these stat/path checks nor the captured
parser authenticate the X server, the session, an HID report stream, or the
physical display; concurrent replacement can still race these reads. No live
reader has been wired to the application. An injectable
`touch_routing::observe::ObservationSource` assembles read-only outputs into
an owned **unverified** snapshot and inert upper/lower previews. The separate
`touch_routing::host::HostObservationSource` reads KScreen and sysfs, and runs
pinned `/usr/bin/xinput --list --short` and `--list-props <numeric-id>` with a
five-second timeout and a 64-KiB limit per output stream. The assembler ignores
disconnected KScreen connectors when selecting the two active surfaces, but
refuses any third connected connector or a disconnected connector marked enabled.
Its full KScreen inventory remains part of the drift comparison. Fake tests check
command arguments, failures, timeout/reaping and size limits; observation
fixtures refuse stylus/duplicate candidates, mismatched VID:PID or sysfs
binding, malformed matrices, changed outputs and missing/non-X11 session
labels. The host adapter has no setter, session authentication or write
authorization. Even two matching snapshots do not eliminate races. The
[logind/X11 session investigation](x11-session-observation.md) documents PID
membership checks that failed for the tool and existing KDE user services; it
does not establish the installed GUI's exact launch-path behavior. Its
[matching-version KScreen audit](x11-session-observation.md#matching-version-kscreen-api-audit-2026-11-11)
now confirms that the examined 5.27.5 backend API supplies no connection-bound
server/session evidence. A separate opt-in `READ_ONLY_LOCAL_X11_RANDR` worker
mode reads raw geometry and both XI2 matrices through its own measured Display;
a bounded host read passed. This does not replace the production adapter or
prove KDE logical geometry, panning/filter handling, session authority or
independent recovery. See the linked investigation for the remaining action gate.

A caller-supplied device name, VID:PID, physical flag and output names are only
**snapshot evidence**. They do not authenticate the live server, the physical
panel, a mutable XInput ID, or a unique sysfs lifetime; **do not feed the
preview directly to `xinput set-prop`**. A device may be replaced and KDE or
another script may change either property between inspection and use. The
pure `conditional_return` check suggests the saved matrices only if the
caller-supplied device/layout snapshot still matches, a separately confirmed
post-trial readback is close to the proposed matrices, and both current
properties exactly match that post-trial readback. It refuses drift of either
property. **This is not a rollback:** it has no writer, independent process,
trusted device lifetime, timeout or protection against a change after the
check. `conditional_partial_return` handles only the narrower case where one
property has a confirmed post-write readback and the other is exactly its
pre-trial value. It refuses a missing readback, changed other property or
external drift; if a timed-out second setter took effect, there is no safe
partial-return suggestion. Neither method proves ownership or writes anything.
They must not be used as live rescue implementations.

## Read-only X11 observation smoke

On 2026-11-01, the active GX650RX X11 KScreen inventory contained two
connected enabled outputs (`eDP` and `DisplayPort-0`) and ten disconnected
connectors. Initially the assembler refused the full inventory as an
unsupported layout; a regression test now covers disconnected connectors,
while still refusing a third connected output. An explicit, normally ignored
Rust test then captured two equal **unverified** snapshots through the real
read-only host adapter. Run only on the intended X11 host with access to the
existing KScreen service:

```sh
cargo +1.89.0 test --locked --lib touch_routing::host::tests::reads_unverified_snapshot_on_current_x11_session -- --ignored
```

This does not establish PID-to-logind session membership, the physical display
behind either connector, or a race-free snapshot; it makes no routing changes.
The test does not run in the default suite or on a different host by design.

## Isolated headless Xorg test environment

An **optional** `tests/test_touch_routing_isolated_xorg.py` smoke starts the
real Xorg server with a dummy video module inside bubblewrap: read-only host
filesystem, isolated `/dev`, empty `/sys`, separate `/tmp` and `/run`, no
inherited desktop display or Xauthority, no network and no host input/DRM
device nodes. It creates temporary X11 authorization and checks only a virtual
pointer; it never creates a kernel uinput device or loads the ELAN. The normal
Python suite skips this test unless `DUO_TEST_DUMMY_DRIVER` names an existing,
locally verified `dummy_drv.so`. It never installs or downloads a package.

On the 2026-11-01 Debian host, `xserver-xorg-video-dummy` version
`1:0.4.0-1` was downloaded **only** into ignored `.private/` and checked
against apt metadata SHA256
`4a91e5851e872a0de4ea0137d835d97c68191c760053ddfc0c5809370d8568dc`.
No system package was installed. The following optional local setup needs
Debian apt network access and writes only to the ignored lab directory:

```sh
mkdir -p .private/x11-isolated-lab/package
cd .private/x11-isolated-lab
apt download xserver-xorg-video-dummy=1:0.4.0-1
sha256sum 'xserver-xorg-video-dummy_1%3a0.4.0-1_amd64.deb'
dpkg-deb --extract 'xserver-xorg-video-dummy_1%3a0.4.0-1_amd64.deb' package
```

Verify the checksum against the **current trusted apt metadata** before
extracting; the above digest is evidence from this host, not a promise that a
future repository version has the same archive. From the repository root:

```sh
DUO_TEST_DUMMY_DRIVER=.private/x11-isolated-lab/package/usr/lib/xorg/modules/drivers/dummy_drv.so python3 -m unittest tests.test_touch_routing_isolated_xorg -v
```

This optional test passed here with the isolated dummy driver, including an
Xorg log check for `AutoAddDevices=false` and no DRM/udev device additions.
Earlier, hiding only `/dev` did **not** prevent Xorg from discovering host GPU
metadata through `/sys`; the test now hides both. This is an environment gate,
not a two-property libinput test: connecting a synthetic uinput touchscreen
would still create a **kernel-global** input device visible to the active host
session. Do not add it to this default smoke: the separately authorized local
trial below accepts that bounded side effect and proves Xorg sees only the
intended event node.

### Authorized, bounded local uinput experiment (2026-11-01)

With the owner's explicit permission for a limited test on this workstation,
we first built a local **no-event** uinput touchscreen in ignored `.private/`
(not an installed service). The same bounded experiment now has an explicitly
opt-in regression fixture in `tests/test_touch_routing_uinput_opt_in.py` and
`tests/fixtures/`. The helper has a 10-second alarm,
parent-death termination and a distinct device name. A bubblewrap-contained
Xorg dummy server received **only that event node** under `/dev/input`;
`/dev/dri`, host X sockets, Xauthority and other input nodes were absent. For
libinput to resolve the node, this experiment exposed host `/sys` **read-only**
in the sandbox: Xorg could enumerate PCI GPU metadata, but had no access to the
GPU device nodes. This differs from the optional, fully sysfs-hidden smoke
above. uinput itself remains kernel-global: the host X server briefly listed
the disposable device, even though it was never touched or configured there.

The isolated server loaded `SyntheticTouch` as a libinput touchscreen and
exposed both the actual `Coordinate Transformation Matrix` and `libinput
Calibration Matrix`. Two bounded `xinput set-prop` commands targeted **only
that isolated name and display**, with readback after each write. A second
readback confirmed both original values after their return. No touch events
were emitted. After each experiment, the synthetic sysfs entry and host
XInput listing were checked: the disposable device was gone and the ELAN
remained. The ignored exploratory lab logs are never committed. The opt-in
fixture compiles its helper into a temporary directory, checks the exact
host ELAN before and after, enforces an explicit acknowledgement, and refuses
absent or ambiguous isolated XInput properties. It is **not** a default CI
gate and must never be run by substituting the host `DISPLAY`.

For the owner-authorized GX650RX X11 workstation only, with a locally verified
Debian dummy video module extracted without system installation as described
above, run this bounded optional test from the repository root:

```sh
DUO_TEST_UINPUT_TOUCH=I_ACCEPT_TEMPORARY_HOST_DEVICE \
DUO_TEST_DUMMY_DRIVER=.private/x11-isolated-lab/package/usr/lib/xorg/modules/drivers/dummy_drv.so \
python3 -B -m unittest tests.test_touch_routing_uinput_opt_in -v
```

This briefly creates a kernel-global touchscreen. It does not generate contacts
or write to the host ELAN. The test skips without the opt-in variable and
validates return readback both in-process and with separate, short-lived
writer/returner clients in the sandbox. The writer deliberately exits
abruptly after both acknowledged writes; the returner starts afterward. The fixture disappearance is checked
in host sysfs and XInput; if cleanup fails, stop testing and inspect the host
before retrying. The client returner is manually invoked while its Xorg/uinput
owner is still alive: this **tests a writer-client crash**, not a durable,
independently supervised rescue service, an owner/GUI crash, an ambiguous
server-side setter timeout or physical routing. A separate injected calibration
change on the same synthetic device makes the returner refuse without changing
either property; the disposable Xorg is then stopped, not used as a recipe for
restoring externally changed physical state. A separate first-only trial
confirms that when the CTM setter completed but the calibration setter was
never started, another short-lived client restores **only the CTM**, provided
the calibration still equals its saved value. These controlled cases do not
model a second setter that times out after applying or the loss of the Xorg
owner. An additional test-only watcher subprocess starts its own writer child,
waits for that client's abrupt exit, rechecks both real libinput matrices, and
restores calibration then CTM with readback after each write. This watcher does
not depend on the GUI writer remaining alive, but **the fixture still owns the
Xorg server and starts the watcher**. It has no durable record, session or
device-lifetime authentication, independent supervision after fixture death,
or safe policy for a **server-side** setter with ambiguous completion. A
separate failure injection makes the writer exit nonzero *after* both setter
subprocesses and readbacks completed. The watcher observes both proposed
values but refuses to restore automatically without the writer's success
acknowledgement; the disposable server is discarded. This tests a lost
**client** acknowledgement, not a setter that timed out inside Xorg. It is
not a production recovery owner.

This proves a two-property setter/readback path exists with a real libinput
virtual touchscreen, **not** that the application's proposed matrices route
contacts correctly, that a timeout or crash can be recovered, that real ELAN
properties are safe to change, or that X11 GUI/session identity is trusted.
Next, exercise interrupted return with an independent recovery owner inside
the sandbox. Only after that and the separate installed-GUI/session gate should a
specifically authorized, reversible physical trial be considered.

## Disposable X11 smoke

`tests/test_touch_routing_nested_x11.py` starts its own Xephyr server using
`-displayfd` and creates a **virtual master pointer inside that server only**.
It reads its original XInput coordinate transformation matrix, sets a
half-height matrix, reads it back, restores the original only if the value
still matches its own write, verifies the return, and terminates the nested
server. A separate nested client then changes the matrix and verifies that
the return check refuses to overwrite it. The server does not disable X11
access control; it has no TCP listener. It skips if no
authenticated X11 host session or Xephyr/xinput tools are available. Run it
with `python3 -m unittest tests.test_touch_routing_nested_x11 -v`.

A second isolated test, `tests/test_touch_routing_nested_two_property.py`,
creates an explicitly **synthetic** nine-float property on Xephyr's virtual
pointer alongside its real coordinate transformation matrix. It exercises
acknowledged two-property writes/readbacks/conditional return, a missing
second setter, a client-process timeout *after* the second write, and
external drift that stops return. A separate test-only subprocess also reads
both properties from the nested server, refuses changed evidence, and restores
and verifies both saved values after the writing processes have exited. An
injected interruption after restoring only the first property leaves a mixed
state; retrying the original contract refuses rather than guessing a return.
The test then explicitly selects a second-only continuation from known
readbacks; it refuses drift and restores the remaining property on the nested
pointer when its expected values still match. Run it with
`python3 -m unittest tests.test_touch_routing_nested_two_property -v`.

The first test remains a **one-property virtual-pointer smoke**. The second
has two XInput properties but its added one is **not** the actual
`libinput Calibration Matrix`: Xephyr's synthetic master lacks the physical
ELAN touchscreen, libinput calibration and finger/stylus events. The second
test really times out and reaps a wrapper process **after** its XInput setter
returns; it does not simulate a server-side setter that hangs or applies after
a timeout. Neither test proves GX650RX routing, server-side write ordering
under failure, survival after GUI loss, or an independently deployable rescue.
The test-only rescue subprocess has no authenticated session/identity owner,
atomic compare-and-set, persistent lifetime or GUI-loss supervision. The
mixed-state case still needs a durable, independently supervised checkpoint
and authenticated identity policy; passing this test does not make an
interrupted two-property restore safe on a real device. Readback followed by a setter is
not atomic, even in these nested tests. Never substitute the host display
for the nested display in either test.

## Recovery-owner design to prove (not implemented)

A prospective X11 routing owner must remain reachable after the GUI closes,
with a recovery route usable from the still-working upper screen. The GUI
cannot be the sole keeper of saved XInput properties or the only way to
restore those saved values. The inert `System` profile performs no write and
is **not** a restoration command. A detached writer subprocess or an on-disk JSON file alone
is not such an owner. `src/touch_routing/journal.rs` can prepare a single,
opaque, file-and-directory-synced record. Its `initialize` function creates a
new private directory under an already durably established, caller-controlled
`0700` parent and syncs that parent; it never adopts an existing entry. A
restrictive `umask` may initially create the child without access, so the
initializer sets its mode through the pinned parent path before opening it.
This requires exclusive control of the parent throughout initialization: a
same-user replacer could redirect that path between checks. It neither
serializes a writer after preparation nor stores a full typed checkpoint.
`src/touch_routing/typed_record.rs` can now validate and encode a versioned,
bounded **prepared-only** payload and place it in that one-shot lock-held journal.
Focused tests cover round trips, truncated/trailing/unknown-version refusal,
non-affine/singular matrices, mismatched caller baselines and no blind retry
after reopen. Typed version **2** retains the target output name, every field
of the model's device snapshot and both output snapshots (including geometry,
scale, rotation and flags). Labels are limited to 256 bytes each; the complete
typed payload is limited to 4096 bytes. Invalid boolean bytes, duplicate output
names, an absent target, empty geometry, overflowing bounds and invalid scales
are refused. Version **1** is rejected as `UnknownVersion`; there is no migration,
journal replacement or automatic retry. Snapshots remain caller-supplied,
non-atomic observation data, not a persistent hardware identity or proof of
support for a captured configuration. No setter/return transition is stored.
A restarted `LockedJournal` can now borrow a bounded payload validated under its advisory
owner lock; incomplete, extra, linked or malformed entries expose no payload
and refuse retry. The accessor provides a snapshot of **advisory bytes**, not
an authenticated device or a fresh read after another process changes the
file. `PreparedRecord::read_recovered` can now decode those borrowed bytes
into an **untrusted, prepared-only** record after a real process restart; an
unknown version or malformed typed payload is an error even if the outer
journal envelope is structurally valid. Empty/uncertain trials yield no record,
and neither outcome permits retry or return. Process-exit and malformed-entry
tests cover the read path; same-UID actors that disregard the lock remain
outside its exclusive-parent assumption. This is evidence
only, never a recovery instruction.
There is still **no durable recovery checkpoint**, independent service,
whole-transaction owner or production setter for touch routing. A separate
inert Linux-only `src/touch_routing/owner_lock.rs` primitive holds an advisory,
nonblocking exclusive `flock` on a persistent private `0600` file. Tests
cover contention, cross-process refusal, same-inode acquisition after the
owner exits, stranded creation and rejection of unsafe entries. Normal drop
explicitly unlocks in the acquiring process before closing descriptors;
an inherited child must not unlock on the parent's behalf. The guard is armed
immediately after successful acquisition, before fallible sync and validation.
A deterministic fork fixture reproduces the old close-only `WouldBlock` and
checks that an inherited descriptor cannot extend the parent's normal guard
lifetime or release its lock prematurely. `CLOEXEC` alone cannot prevent this:
children retain descriptors between fork and exec. Continuing a transaction
across fork is unsupported. Explicit unlock is best-effort; a crash, `_exit`
or unlock failure can still defer release until inherited descriptors close.
This is not an independently supervised recovery mechanism. An inert
`src/touch_routing/journal_owner.rs` wrapper now holds this lock while it
inspects and prepares one opaque trial. Its tests cover one preparation,
process restart, uncertain empty/partial/malformed records and refused
retry. Neither the wrapper nor the lock is wired to GUI/CLI actions; neither
is an independent
recovery service or write authority. Each acquirer syncs the file and
directory under the lock, even when a second process wins a race with the
creator. A crash during creation under a restrictive
`umask` can strand an inaccessible entry: acquisition then refuses and never
repairs or unlinks it automatically. A future independent owner needs a
separately reviewed, authenticated procedure to resolve that uncertain state.

`src/touch_routing/checkpoint.rs` now models an **in-memory, inert checkpoint**
from a caller-supplied preview and baseline observation. Preparation refuses
missing session, XInput ID, event-node or lifetime labels, a changed device,
full output layout or saved matrices; a later suggestion compares those same
caller-supplied labels and snapshots again (including reused numeric IDs with
a changed lifetime). These comparisons do **not** authenticate the labels.
The checkpoint tracks whether the first and second setters were started and
separately acknowledged with exact full-matrix readbacks.
Until acknowledgement, even matching current values remain uncertain. Its
first-only or two-value return *suggestions* refuse changed caller-supplied
device, layout and property snapshots. The first-only return must also be
marked uncertain before its setter and separately acknowledged with a full
baseline readback; a missing, failed or mismatched acknowledgement forbids a
blind retry. Twenty fake tests cover missing or whitespace-only provenance,
timeout after an applied second value, transitions, interrupted first-only and
two-value returns, and cloned pending/partial records.
It has **no session identity or physical lifetime proof, durable storage,
authenticated reader, writer or independent owner**.
Neither cloning it nor calling a suggestion is permission to change XInput.
The writer and any rescue process must eventually be serialized by one owner.
Before any production setter, bind an authenticated owner to a typed
checkpoint with a per-user record directory, the same exclusive lock held
across the entire transaction, atomic and ordered fsyncs for every state
transition, permissions and tested recovery after restart, before allowing
even the first setter.
The opaque journal's exclusive creation and one-time sync prove only one
prepared-file primitive: a read-only, **byte-bounded (not time-bounded)**
inspection classifies empty, structurally complete and uncertain entries;
a lock-held restarted reader may borrow the validated opaque payload, but
never a restoration instruction. An `umask`-restricted record is made `0600`
through its open descriptor before sync. The dedicated
private directory can be initialized and synced through the journal API, but
its parent must already be durably established and exclusively controlled; the
API does not persist ancestors of that parent or provision a recovery owner.
Classifications are advisory snapshots, not atomic with concurrent changes;
exclusive ownership for the entire transaction remains unimplemented. A
disposable subprocess test verifies that after writer-process exit a complete
record can be inspected as advisory bytes only and a partial record refuses
a blind retry.
This is **not** a power-loss, independent supervisor or live rollback test. A
crash can leave an incomplete entry, which must remain a refusal, not trigger
automatic replay. Its caller-supplied path and payload are not verified
session/device identity or a recovery channel. A
persisted record is evidence for investigation, not authorization to replay a
mapping in a new session.

### Proposed durable transition history (not implemented)

The next disposable-only slice is an inert, lock-held, append-only history for
**one** prepared trial. Its prepared-only record stays versioned and immutable.
Any later entry needs a bounded typed stage, a consecutive sequence number and
an exclusive create; the owner must sync the entry file and then its directory
before returning success. Hold the same advisory owner lock from preparation
through every entry, rather than reopening it for each transition. A failed
create, write, sync, or validation poisons the **live owner**; never replace,
remove or blindly retry the entry. If failure occurs before any marker exists,
a later process may see only the prepared record and classify its bytes as
`EvidenceOnly`, not as durable proof that an append was attempted. No setter
is invoked by this prototype. A future transaction owner must close this
gap before any external operation can follow an intent. Until a reader
validates a complete, contiguous sequence, today's sole-record reader treats
extra entries as uncertain. A narrow **inert** `BeginFirst` marker can now be
created exclusively and synced by the live lock holder after preparation.
It consumes its one append opportunity even on failure. Reopening a trial
**with that marker** exposes no recovered payload or retry path; an attempted
append that left no marker is not durably distinguishable from preparation.
Disposable fixture tests inject failures before marker creation and after
creation and writing, and after successful file and directory sync. These
are injected errors at those boundaries, **not** simulated failed `sync_all`
syscalls or power loss. A fake callback runs only after the marker append
completes, while the lock is held; none of the injected failure paths invoke
it. The live owner is poisoned on every failure. On restart, a pre-create
failure still looks prepared-only (`EvidenceOnly`), while a created marker
is classified uncertain. These injection points and the callback are not a
production transaction API, do not simulate power failure or establish safe
host write authority. A separate disposable child-process test exits during
each marker phase and confirms that a reopened owner cannot append again:
pre-create exits expose prepared-only advisory bytes; exits after creation
remain uncertain. This is process termination, not filesystem power-loss
simulation. There is no host setter or restart-based restoration. The
versioned evidence store described below is separate from this frozen marker
protocol.

A separate test-only I/O adapter now returns `ENOSPC` before writing or after
writing a marker prefix, and `EIO` instead of file or directory `sync_all`.
These are simulated operation errors, not kernel fault injection or power-loss
experiments. The production path still calls the real file operations and
propagates their errors. Tests check the operation trace stops at the failure,
no fake action follows it, the prepared record is unchanged, and the created
empty, partial or complete marker remains uncertain after restart. Success
requires write, file sync and directory sync in order before the fake callback
runs under the same owner lock. Only the test build admits an injected adapter;
this is not a transaction writer or authority to restore.

`src/touch_routing/transition_record.rs` now provides a **pure**, separate
transition codec and caller-supplied history inspector. It performs no file
reads/writes. Inspection validates the prepared v2 data, builds a temporary
inert checkpoint internally and uses its existing transition rules; no
checkpoint or action capability is returned. Every valid prefix is inspectable:
an intent without acknowledgement reports `Uncertain`. Malformed evidence,
false completion, mismatched full readback, gaps, duplicates, wrong order or
an event after return reject the whole supplied history, not just its last
entry. Inspection cannot prove the caller supplied the complete history, fresh
readbacks or durable bytes. All results remain untrusted advisory states,
never permission to append, resume, restore or write.

The independent wire format is exactly `TOUCH-STEP` plus a NUL byte, version
`1`, a one-byte sequence number and one-byte tag. Intent entries are 14 bytes;
acknowledgements are 159 bytes and append a strict `0`/`1` completion byte,
then calibration and transformation matrices (nine little-endian `f64` values
each). False completion is structurally representable but rejected by history
inspection. Matrices use the existing validity checks and exact numeric
comparisons, not an epsilon or bitwise equality contract. Unknown versions,
tags, noncanonical booleans, truncation and trailing bytes are refused.

| Intent tag | Acknowledgement tag | Stage |
|---:|---:|---|
| 1 | 2 | First property |
| 3 | 4 | Second property |
| 5 | 6 | First-only return |
| 7 | 8 | Calibration return |
| 9 | 10 | Transformation return |

Sequence numbers start at 1, are contiguous and are limited to eight entries.
The first-only return branch has four entries; the full branch has eight,
returning calibration before transformation regardless of which property was
applied first. Empty supplied history reports `Prepared`. The existing fixed
`TOUCH-J10-BEGIN-FIRST` filesystem marker remains unchanged and is **not** a
transition-codec record; golden tests explicitly distinguish their bytes.
The filesystem reader uses an explicit, separate namespace instead of
reinterpreting or migrating existing markers.

#### Versioned filesystem inspection (evidence only)

`history_store::inspect_persisted_history` now inspects this fixed layout while
holding the same nonblocking owner lock for the entire validation:

```text
parent/
  owner.lock
  history-v1/
    format
    prepared/
      record
    step-01
    ...
    step-08
```

`format` is exactly `b"TOUCH-HISTORY\0\x01"` (15 bytes). The `prepared/record`
uses the existing single-record journal envelope containing typed prepared
version 2. Zero through eight raw transition-codec version-1 entries must be
named consecutively, and each internal sequence must match its filename.
The history root permits exactly 2–10 entries. The existing parent-level
`trial` entry conflicts even if it is an empty directory or dangling symlink;
no recursive search, adoption, migration or deletion occurs. Production
inspection never calls journal initialization or preparation. The separate
new-trial-only evidence writer below can construct this layout; neither path
adopts an existing trial.

Directories must be caller-owned `0700`; files must be caller-owned regular
`0600` files with one link. The reader pins parent, root and prepared directories,
rejects links, special files, unexpected names and oversize data, and rechecks
path identities, metadata, listings and the prepared payload before returning.
Format and step reads are bounded to 15 and 159 bytes; the reused outer journal
reader remains bounded to its 64 KiB payload limit, while typed decoding refuses
payloads above 4096 bytes. It does not expose those payloads or a recovered
checkpoint to its caller.

| Result | Meaning, never action authority |
|---|---|
| `Absent` | Namespace is absent, with no reserved legacy conflict and unchanged parent identity at the checks |
| `Uncertain` | Existing evidence or its paths fail validation |
| `Advisory(state)` | The observed supplied sequence is internally consistent; a pending intent yields `Advisory(Uncertain)` |
| I/O error | Owner-lock acquisition failed; never interpreted as absence |

This is not filesystem-side-effect-free: acquiring the lock may create and sync
`owner.lock`, and reads may update access times. History bytes, names, permissions
and inodes are not intentionally modified. Inspection is **not atomic** and does
not prove durability, readback freshness, authenticated writer/device/session
identity or protection against same-UID actors ignoring advisory locks. The
caller must control the private parent and trust its ancestors. Even
`Advisory(Returned)` grants no permission to append, resume or restore.

Disposable tests cover all valid prefixes of both branches and first-property
choices, malformed layouts and data, linked/unsafe/special files, deterministic
path replacement and late mutation, cross-process exclusion, and unchanged
history bytes/names/modes/inodes after process inspection. Foreign-owner UID
refusal is checked in code but has not been exercised with privileged fixtures;
no privileged operation or physical touchscreen write is part of these tests.

#### New-trial-only evidence writer (no host action or recovery service)

`history_store::LockedHistory::create` accepts an **absolute**, durably
established private parent with trusted ancestors and a validated prepared
record. It holds the owner lock throughout the live object's lifetime and
creates only a previously absent namespace. Any existing legacy or versioned
entry, including incomplete data or a dangling link, refuses creation. There
is no reopen, migration, overwrite, deletion or resume operation.

`append_evidence` assigns the next sequence number and validates the entire
candidate history before exclusively creating its step file. It writes the
entry, syncs its file, syncs the history directory, then requires an exact
lock-held reader match before returning success. Existing prepared/step bytes
are compared byte-for-byte, including numeric-equality cases such as signed
zero. Immutable inode/ownership/mode/timestamp fingerprints are checked before
and after each append; only the root metadata changes expected from the writer's
own step creation can advance. Old file fingerprints are never refreshed to
accept drift. Parent and root bindings are checked against retained descriptors.

Any invalid request, PID mismatch, I/O error or verification refusal **poisons
the live object before it can be retried**. The lock remains held until drop.
The object is not cloneable and is bound to the process that created it;
continuing or transferring it across fork is unsupported. All states and
acknowledgements remain caller-supplied evidence, not authenticated setter
completion or permission to write a device. No host callback or device setter
is exposed, and the CLI/GUI does not invoke this store.

A complete step can remain structurally readable after a failed write or sync.
For example, inspection may report `Advisory(FirstConfirmed)` after an injected
acknowledgement-sync error even though no successful append returned. This does
**not** establish durability, live eligibility or permission to continue. Failed
creation before root creation may leave only `owner.lock`, indistinguishable
from a reader visit; `Absent` is not durable proof that creation was never
attempted. No external operation is permitted to follow failed creation.

Tests cover both branches for both first properties, invalid/terminal/PID
refusals, pre/post-append drift and same-byte replacement, format/step errors,
and prepared-envelope failures inside the constructor. Test-only adapters
simulate `ENOSPC`/`EIO` before or after partial/complete writes and instead of
sync calls; real production operations and the prepared envelope's three-write
ordering are unchanged. Subprocess cuts cover creation plus format, prepared
and step write/sync boundaries. Restart permits inspection only, never adoption.
A separate subprocess with `umask 0777` still produces `0700` directories and
`0600` files. These are operation-error and process-exit tests, not kernel fault
injection, power-loss tests, independent recovery or physical-device acceptance.

An intent to start a hypothetical setter must be durably recorded **before**
the call. Its acknowledgement requires separate successful completion and an
exact full two-property readback, durably recorded **before** the next intent.
A crash after an intent but before acknowledgement remains uncertain even if a
later readback matches the proposed values: the setter may or may not have run.
The same rule applies to each first-only or partial return step. A reopened
history is advisory, never permission to append an acknowledgement or to
restore. Test process exit at every boundary, partial entries, gaps, linked or
extra files, and lock contention in disposable fixtures before considering a
live owner. The prepared record now retains the model's device/output
snapshots and bounded transition evidence, but independently checked
server/session/device lifetime and recovery ownership are still absent. It
cannot be used as a safe recovered `TouchCheckpoint`.
An independently reachable owner and an upper-screen rescue route remain
separate gates, as do server-side ambiguous timeouts and non-atomic readbacks.

The remaining transitions to prove with fakes, then in the explicitly opt-in
synthetic libinput session, are:

1. Persist a narrowly scoped checkpoint before any write, serialize a single
   writer and reject a GUI closure that loses the recovery path. The current
   evidence store persists inert transitions under one lock, but does not
   serialize a device writer, supervise recovery or handle GUI closure.
2. Treat a second setter that might have applied before a client or **server**
   timeout as `uncertain`, even if readback equals the proposed values. Do not
   treat matching bytes as proof of ownership or perform a blind return.
3. The inert checkpoint now marks each proposed return step (including a
   first-only return) uncertain before it would be issued, and only suggests
   the remaining transformation from a separately confirmed calibration-only
   return with matching fresh evidence.
   It refuses a blind retry after either missing acknowledgement. This is a
   *fake-only state model*, not a crash-tested, durably retained return record
   or an atomic two-property rollback.
4. Refuse if the authenticated server, active seat, XInput/sysfs device
   lifetime, output geometry, or either property drifts. Do not turn a refused
   automatic return into a silent success; preserve a primary-screen rescue
   route and a clear operator-facing uncertain state.

A complete application gate additionally needs the installed GUI, KScreen and
XInput readers tied to the **same authenticated local X server and session**;
[the transport-peer check](x11-session-observation.md) proves only one Xlib
connection. Only after an independent recovery route and failure ordering
survive GUI death in the disposable setup should a new, narrowly authorized
physical ELAN trial be considered. A two-property readback is not an atomic
compare-and-set against KDE or another XInput writer, so any unresolved
interleaving keeps the application control unavailable.

## Required before any live setter

The read-only host adapter is **not** an application action and its snapshots
are not capabilities. A live GX650RX setter remains blocked by two independent
gates:

- **Server/session binding:** run the normally installed GUI and identify the
  authenticated X server it reaches, then establish a trustworthy link between
  that server, active local seat/session, KScreen and physical input. A logind
  PID query failed for the editor process **and** for existing KWin, Plasma and
  KDED user-service processes, although inherited `XDG_SESSION_ID` names an
  active X11 session. Neither PID failure nor a matching environment label
  authorizes a setter; an alternative binding is not yet verified. Refuse
  logout, a changed server, missing/ambiguous ELAN node or changed output
  geometry rather than guessing from an earlier capture.
- **Independent recovery:** first prove both XInput properties and every
  failure ordering on an isolated *synthetic touchscreen*, including a setter
  that may have applied despite a timeout, partial readback, GUI termination,
  external changes, loss of the nested server, and a rescue path that does not
  depend on the GUI or the remapped finger surface. The existing Xephyr test
  exposes only a virtual pointer CTM, **not** the ELAN's libinput calibration
  property; repeating that one-property test cannot satisfy this gate.

Until both gates are established, keep the GUI/CLI routing choice unavailable
rather than offering an unsafe best-effort restore. The relative mode also
remains unavailable pending separate pointer/click/gesture validation.

1. Authenticate the current X11 session and recheck stable physical device
   identity, input type, output connection/geometry, both XInput properties and
   independent rescue input immediately before an action. Refuse ambiguous or
   changed evidence. Never treat the script's cache as actual readback.
2. Test a two-property transaction and failure/timeout handling on a disposable
   X server with a synthetic touchscreen. Read back the **effective** values
   after each setter. An independently usable recovery owner must survive GUI
   closure and restore only the values that still belong to that transaction;
   do not overwrite external changes or assume an atomic XInput rollback.
3. Only then consider a separately authorized, bounded GX650RX session trial
   with visible user confirmation for direct lower, crossed upper, system
   restore and disconnection/hotplug behavior. A Wayland backend needs its own
   KDE API and recovery proof. Relative pointer movement needs separate click
   and gesture acceptance rather than a matrix.

Run the safe pure planner tests with an installed compatible Rust toolchain:

```sh
cargo +1.89.0 test --locked --lib touch_routing
```

Passing these tests verifies calculation/refusal logic only. It does not claim
that XInput applies the preview, that live rollback works, or that any touch
routing feature is available in the app. See the [model/surface evidence
matrix](support-matrix.md) and the [Duo development gates](zephyrus-duo-plan.md).
