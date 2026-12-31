# X11 session identity: observation boundary

**Status: investigation, not a trusted session resolver.** This note records a read-only GX650RX/X11 investigation from 2026-10-31. It does not authorize an XInput setter, identify the physical panel, or prove that the current process owns the desktop session.

## Live guardian: recovery after subordinate supervisor loss (2026-11-15)

A separate [guardian fixture](../tests/fixtures/touch_owner_guardian_lab.py) and
[outer test](../tests/test_touch_owner_guardian_lab.py) now demonstrate actual
restoration by a new client after an operation supervisor dies, **provided the
original live recovery owner survives**. This is an explicit new hierarchy,
not a relabeling of the sole-owner failure in `306d244`. That earlier fixture,
its sixteen cases and its refusal contracts remain unchanged and are rerun.

```text
Disposable harness (fault injection and final cleanup, not recovered authority)
  guardian: original sole live owner + public private-Unix recovery endpoint
    Xvfb child + original private Xauthority
    original Rust evidence process holding the same OwnerLock
    operation supervisor: actual SIGKILL target
      setter worker -> real xinput setter/readback subprocesses
    one-shot recovery executors -> real xinput setter/readback subprocesses
```

The operation supervisor is not a dummy lifetime token: it creates and
supervises the actual apply worker, relays each requested step and its actual
completion/readback, and owns that worker's cleanup. Parent PIDs and separate
bootstrap/apply/recovery/drift put counters are checked. The guardian existed
before the first setter. It owns Xvfb, auth, endpoint, original Rust process,
and confirmed in-memory acknowledgement state throughout. It keeps its private
authentication material and owned server lifetime, and measures authenticated
Xlib `SO_PEERCRED` against that child again at action boundaries; this is not
a permanently held unified Xlib transaction or a host logind binding.

After **fully acknowledged apply**, the operation supervisor is actually killed
with `SIGKILL`; the guardian reaps it with that signal status and adopts/reaps
the orphan setter worker only after clean EOF exit 0. A new independent client
still reaches the same guardian socket/PID. It can restore both actual virtual
properties through fixed one-shot executors directly supervised by that live
guardian, without restarting the operation supervisor. The guardian PID, auth
inode, socket inode, Xvfb PID, history inode and original Rust PID stay unchanged.
A fresh Rust inspector cannot acquire the original lock while it remains held,
both before and after the successful restoration.

This authority is the guardian's **retained, fully acknowledged live state**,
not matching bytes or an inspected restarted history. A recovery executor only
performs one fixed commanded return step; it reads the fixed intent but never
replays history, reconstructs a checkpoint or acquires ownership. Apply/restore commands have no caller-supplied
argv, display, matrices, target or device IDs. The endpoint retains the bounded
newline JSON, same-UID `SO_PEERCRED`, `0700` parent and `0600` socket rules.

For every individual apply/return setter (not bootstrap or deliberate drift),
the same original Rust process appends, syncs and
verifies its intent before the guardian sends/releases the step. The executor
also reads the exact canonical Rust intent file and checks both current
properties against its fixed expected pre-step pair **before** attempting a put.
Explicit successful subprocess completion and independent child reads are not
enough alone: the guardian also takes fresh two-property readbacks, and a
one-shot recovery process must exit 0 before Rust receives its acknowledgement.
Only then may the next step begin. This is still sequential checking, not
atomic compare-and-set; concurrent ABA changes are not excluded.

The twelve real-server cases are:

| Case | Actual result / retained history | Recovery admission |
|---|---|---|
| `recover` | New client restores both saved values; 8 steps / `Returned`; two recovery puts | Same live guardian, independent endpoint and original Rust lock survived subordinate supervisor SIGKILL |
| `drift` | External synthetic drift remains; 4 / `BothConfirmed`; zero return puts | Uncertain; refuses before a return intent |
| `revoke` | Both proposed values remain; 4 / `BothConfirmed`; zero return puts | Explicit revoke remains terminal |
| `apply-first-cut` | First real write/readback, then supervisor SIGKILL; mixed pair; 1 / `Uncertain` | No completion acknowledgement, no recovery puts |
| `apply-second-cut` | Both proposed values match after SIGKILL, but only 3 / `Uncertain` | Matching bytes cannot replace the missing acknowledgement |
| `return-partial` | Recovery executor dies after first return write/readback; mixed pair; 5 / `Uncertain` | No retry or partial-return adoption |
| `return-final` | Executor dies before final acknowledgement; both saved values; 7 / `Uncertain` | Saved readbacks alone do not confirm completion |
| `return-reply-nonzero` | Valid reply/readbacks but executor exits nonzero; mixed pair; 5 / `Uncertain` | Explicit process failure cannot be rescued by bytes or reply |
| `server-death` | Original Xvfb is killed; 4 / `BothConfirmed`; no return put | Endpoint remains reachable but retired |
| `guardian-loss` | Guardian itself is actually SIGKILLed; endpoint is lost; fresh read-only processes still see proposed values; 4 / `BothConfirmed` | **No recovery**: child EOF/reaping, advisory inspection and replacement refusal only |

The last case preserves the actual remaining failure boundary. Killing the
sole live guardian is not reclassified as successful recovery. No guardian is
restarted and no persisted history is adopted. At final teardown, after writes
are over, a fresh Rust process inspects each retained history and another `new`
attempt refuses without changing its bytes. This teardown inspection never
authorizes an action. The original Rust library/format, synthetic identity and
two-output model labels, and all earlier unknown-acknowledgement refusals remain
unchanged. Revocation is serialized at the endpoint; it does not claim to abort
an already released setter or attest actual host logind revocation.

Use an existing supported Rust toolchain and built evidence example from the
next sections, plus system Xvfb or the restricted private `DUO_TEST_XVFB` override:

```sh
DUO_TEST_TOUCH_EVIDENCE=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest tests.test_touch_owner_lab tests.test_touch_owner_guardian_lab -v
```

The new test adds only its fixed source file under `/lab` to the approved
empty-root allowlist, before the root is remounted read-only. It does not bind
an entire repository/home, install anything, expose a host display/device/bus,
or widen the executable override. Its lab has the same 45-second internal and
52-second outer limits. Default execution honestly skips the new experiment
without its opt-in and skips old real-server acceptance when Xvfb is missing.

**Observed validation:** the initial new success case failed after subordinate
SIGKILL and unchanged-owner/held-lock checks because guardian restoration was
not implemented. Implementing the fixed return path made it pass. After the
write-boundary/intent checks, the final combined run passed **6 tests, zero
skips, in 16.648 seconds**, asserting all **16 old + 10 new real-server cases**.
The default run completed **6 tests, 2 explicit acceptance skips, in 2.038
seconds**. The unchanged Rust evidence fixture passed **5 tests on Rust 1.89**;
no Rust production behavior or format changed and no new Rust TDD cycle is
claimed. The later review and corrected evidence below supersede this initial
validation checkpoint.

**Descriptor review follow-up (2026-11-15):** independent review reported the
previous 26 scenarios / 6 tests passing in 16.966 seconds, but found a real
inherited accepted-client socket defect; that run was not approval. The guardian
now explicitly closes its active connection in the recovery fork and clears the
tracking field in `finally`. The setter-free actual-fork regression failed before
the fix with client `TimeoutError` (0.520 seconds); it now observes EOF while the
executor is alive.

Two additional real-server cases extend the table above:

- `guardian-inflight-loss`: stop executor before its first return put, kill the
  guardian, observe actual client EOF while `/proc` still reports the executor
  stopped, then kill/reap it without resuming. Both applied values remain;
  5 steps / `Uncertain`, zero recovery puts. This is **not recovery**.
- `return-late-reply`: first return write/readback completes, but reply stalls
  beyond RPC deadline; guardian kills/reaps executor. Mixed values remain;
  5 / `Uncertain`. Subsequent commands cannot write. This tests stalled-reply
  timeout and child cleanup, **not delivery of a late reply after timeout**.
  An abrupt client and serialized audit barrier avoid confusing the GUI frame
  deadline with the guardian RPC deadline plus cleanup. All completed recovery
  executor PIDs are checked absent after reaping.

The combined command above, with the fixed private Xvfb override, passed
**7 tests, zero skips, 28 scenarios (16 old + 12 new), in 19.777 seconds**.
Default execution passed **7 tests in 2.272 seconds with 2 explicit acceptance
skips**. These supersede the earlier counts above. No Rust behavior changed;
raw private diagnostics remained suppressed. Follow-up independent review
approved the scoped changes with no blockers: default 7 tests / 2 skips in
2.268 seconds, opt-in 7 passing tests / 28 scenarios in 19.658 seconds, and
`git diff --check` passed. These are attributed independent results, not another
implementation run.

**Remaining critical path:** a living guardian is a required precondition, not
an answer to loss of every owner. Host session launch/revocation authority,
real libinput/physical input acceptance, durable authenticated identity, arbitrary
in-flight child/guardian failure and ambiguous server-side timeouts remain open.
A host deployment or restart-adoption policy requires separate review/authorization;
none is inferred from this disposable experiment. Safely autonomous next work
can extend disposable hung-child/late-reply/guardian-loss cut acceptance and
cleanup failure coverage without adopting evidence. **J10 stays 50% → 50%; J9
stays 75% → 75%** until the actual milestone gates pass.

## Supervisor-loss and interrupted-return refusal acceptance (2026-11-13)

The [owner lab](../tests/fixtures/touch_owner_lab.py) now contains the earlier
eight scenarios, seven actual crash-cut scenarios, and one held-peer negative
control: **16 scenarios**. This is **refusal/readback acceptance, not recovered
ownership or automatic restoration**. Rust code, the history format and the
no-adoption rule are unchanged.

For supervisor loss, the sandbox harness sends actual `SIGKILL` at three
controlled points. The supervisor's `finally` cannot restore anything. The
surviving Xvfb is retained solely so new read-only processes can authenticate,
measure `SO_PEERCRED` against its original PID, and read both properties before
and after fresh history inspection and a refused `new` attempt. The original
server lifetime remains pinned as an unreaped adopted child; liveness is
checked before and after each observation. No replacement endpoint is created.
The old Unix socket refuses connection, which is **loss of recovery access**,
not a successful recovery operation.

The harness is a Linux child subreaper **inside the isolated PID namespace**.
Before killing the supervisor, it verifies that the reported server, worker and
evidence PIDs are actually that supervisor's children. After `SIGKILL`, the
worker and evidence process must exit naturally on EOF with status 0 and be
reaped. The held-peer negative control instead requires worker timeout status
**41**, explicitly not an EOF success. A forced orphan kill is failure cleanup
only, never counted as passing EOF behavior. The retained server is then explicitly killed/reaped during
nested-finally cleanup. The shared pre-launch put counter survives supervisor
loss and must not increase during inspection/refused replacement attempts.

This test found a real fork-descriptor failure: the worker retained the
supervisor end of its own socket and a copy of Rust's stdin pipe. The first
new acceptance run completed all 12 worker scenarios but failed when the orphan
worker did not exit. The worker now closes its inherited supervisor/control,
server-pipe and Rust-pipe copies before processing requests. EOF can therefore
retire both children instead of keeping them alive through leaked descriptors.
This was an observed Python/process regression red and green; no Rust behavior
was changed, and the unchanged Rust evidence fixture's five tests passed.

**Independent-review correction:** the first exit-status check did not prove
EOF: a two-second `receive()` timeout was swallowed by the worker's blanket
exception handler, which returned status 0 inside a three-second reap window.
Those earlier 15-scenario runs are therefore **not evidence of EOF-only
retirement**. The receiver now raises a distinct `CleanPeerEOF` only for an
actual zero-byte read at a frame boundary. EOF after partial bytes is invalid.
The worker returns 0 only on that clean EOF; deadline expiry exits **41** and
protocol/unexpected-data failures exit **42**. The cut barrier always rejects
received continuation data, including otherwise valid JSON. Its success path
is exclusively the observed EOF exception. These rules also apply to ordinary
idle-worker frame reception; idle readiness polling still has no frame timeout.
Exit 0 describes channel retirement only, never acknowledgement of an operation.

A real-server regression intentionally retains the supervisor peer descriptor
in the worker after its first real setter/readback and supervisor `SIGKILL`.
EOF cannot occur while that descriptor remains open. The worker must exit
**41**, and treating that as normal EOF retirement would fail the acceptance
check. Fresh history/readback/no-extra-put assertions still run. Focused actual
worker/socketpair regressions also reject partial-frame EOF, held-peer timeout,
malformed JSON and an unexpected idle command; the exact cut-barrier function
rejects two valid-but-unexpected continuation frames. The invalid/empty local
regression frames cannot invoke an XInput operation. Before the fix these tests
observed false status-0 exits (and an idle unexpected-command hang), while the
real held-peer negative scenario failed its required nonzero-timeout assertion.

The additional histories and **actual observed** virtual-property pairs are:

| Cut | Steps / advisory state | Readback after interruption | Admission result |
|---|---|---|---|
| `supervisor-after-apply` | 4 / `BothConfirmed` | Both proposed values | Endpoint lost; replacement ownership refused |
| `supervisor-first-write` | 1 / `Uncertain` | Proposed CTM, saved synthetic value | Endpoint lost; no second apply put or replay |
| `supervisor-return-write` | 5 / `Uncertain` | Proposed CTM, saved synthetic value | Endpoint lost; mixed return remains uncompleted |
| `supervisor-held-peer` | 1 / `Uncertain` | Proposed CTM, saved synthetic value | Negative control requires timeout 41, never EOF success 0 |
| `return-pre-ack` | 5 / `Uncertain` | Proposed CTM, saved synthetic value | Surviving endpoint refuses apply/restore |
| `return-post-ack` | 6 / `PartialReturn` | Proposed CTM, saved synthetic value | Surviving endpoint refuses continuation/replay |
| `return-final-pre-ack` | 7 / `Uncertain` | Both saved values | Matching saved bytes do not supply the absent acknowledgement |
| `return-command-loss` | 8 / `Returned` | Both saved values | Missing final worker reply keeps endpoint uncertain |

The four return cuts abruptly exit the actual worker after real setters and
independent two-property reads, either before an acknowledgement, after its
Rust durable acknowledgement, or before the final worker command reply. New
clients must observe uncertainty and cannot resume even the acknowledged
partial return. Fresh Rust processes inspect every retained history and refuse
replacement ownership without changing any history bytes. For the two cases
where both saved values are observed, this proves the readback and refusal,
**not** an admitted recovery owner. Bootstrap contributes two counted puts;
apply adds one or two, and interrupted return adds one or two. No post-cut
inspection/retry may add another attempted put.

Validation uses the existing build and opt-in command in the next section.
After the review correction, the expanded run asserts **all 16 scenario
markers**, including the negative control, with the same 45-second internal
alarm and 52-second lab limit. The integrated run passed **5 tests, zero skips,
in 12.183 seconds**. The two focused EOF/barrier regression tests passed in
**2.043 seconds**. The original non-Rust mode passed **5 tests in 5.888 seconds**.
The default run, without system Xvfb or overrides, completed **5 tests with one
explicit acceptance skip in 2.047 seconds**; local protocol regressions still
execute without Xvfb. The earlier unchanged Rust evidence baseline passed
5 tests on Rust 1.89; this correction changes no Rust code and does not claim a
new Rust TDD cycle. No tools were installed and no host input/display or
service/authentication state was changed. Independent follow-up review approved
the scoped diff, with the earlier EOF/timeout blocker resolved and no remaining
concrete blockers identified. The reviewer independently ran the two focused
tests successfully in **2.036 seconds**, but did **not** rerun the full integrated
lab; the 16-scenario result above is implementation validation, not an independent
full-lab run.

**Coverage boundary:** these are controlled, post-readback cut points. They do
not prove behavior for every instruction-level crash, an already released or
hung XInput subprocess, a server-side ambiguous timeout, power loss, or durable
host-session identity. They explicitly do not restore an independently
reachable endpoint after supervisor loss. Synthetic metadata, non-atomic
property operations and the absence of host logind authority remain unchanged.
**J10 stays 50% → 50%; J9 stays 75% → 75%.**

**Next work without host authorization:** complete independent review and local
commit gates, then add disposable intent-before-put/ack-before-reply cut and
stalled-worker/evidence/server deadline tests, keeping uncertainty and no
adoption. Failure cleanup/reaping can also be tested at additional sandbox
startup/error boundaries. A host trial, physical input/uinput, disruptive host
session switching, service/PAM/SDDM integration, or enabling a new restart
adoption/recovery policy requires a separate reviewed contract and explicit
operation-specific authorization; none follows from these refusal tests.

## Rust evidence integrated with the disposable owner (2026-11-13)

The next executable integration now connects the independent owner lab to the
existing Rust `LockedHistory` implementation. It does **not** add a production
setter or reopen persisted histories as authority. The evidence-only Cargo
example [`touch-owner-evidence`](../tests/fixtures/touch_owner_evidence.rs) is
started and owned by the sandbox supervisor, independently of the GUI clients
and worker. Only this fixed executable is additionally mounted read-only at
`/lab/evidence`; host homes, sockets, devices and session bus remain hidden.

For each individual apply/return property, the actual protocol is:

1. The worker asks the supervisor to persist the fixed intent. Rust appends,
   syncs and verifies the entry while retaining the original owner lock.
2. Only after a complete flushed Rust reply does the supervisor release that
   worker step. The worker also checks the actual Rust step file before its
   attempted `xinput set-prop` call; no Python shadow journal is substituted.
3. A successful setter subprocess is followed by independent reads of **both**
   matrices. The worker sends explicit completion plus those actual readbacks.
4. Rust validates and syncs the acknowledgement before the supervisor releases
   the next step. The supervisor remains uncertain until the entire worker
   command replies successfully, even if complete durable bytes are present.

Apply writes CTM first, then the synthetic property. Return follows the existing
Rust schema: the synthetic calibration **slot** first, then CTM. No real libinput
calibration is involved. The prepared record uses explicitly synthetic virtual
identity/two-output model labels and fixed matrices, not measured physical
identity, real two-output geometry, or logind evidence. The independent owner
of Xvfb is still the separately checked supervisor; journal labels do not prove
that ownership. No library authority contract or persisted format was widened.

Each enabled run asserts these real-server histories before deleting its private
scratch data:

| Case | Persisted steps / advisory state | Live endpoint result |
|---|---|---|
| Successful apply and independent-client return | 8 / `Returned` | Saved, both real virtual properties restored |
| Worker crash after first write/readback, before acknowledgement | 1 / `Uncertain` | Uncertain; no second write or blind return |
| Worker crash after second write/readback, before acknowledgement | 3 / `Uncertain` | Uncertain despite both proposed values matching |
| Worker crash after both durable acknowledgements, before command reply | 4 / `BothConfirmed` | Still uncertain; bytes cannot replace the missing worker reply |
| Evidence process killed before first intent | 0 / `Prepared` | Uncertain; zero apply setter attempts |
| External drift, server death or explicit revoke | 4 / `BothConfirmed` | Respectively uncertain, retired or revoked; no additional put attempt |

The original duplicate-apply and idle-worker checks also run. In every scenario,
a **new process** inspects the retained evidence after the original evidence
process is stopped. A second `new` attempt must refuse with no initial reply,
while all history bytes remain unchanged. Inspection never re-admits the live
endpoint or writes a property. Advisory `BothConfirmed` after drift/revocation
is deliberately **not** a current-state claim: those terminal runtime events
are not represented in the existing transition schema and cannot justify
continuation or restart. Bootstrap and deliberate drift puts are fixture setup,
not part of the eight-step transaction; the attempt counter includes them.

With an already installed Rust toolchain satisfying the manifest's minimum
Rust 1.89 and the isolated-server prerequisites below:

```sh
cargo test --locked --offline --example touch-owner-evidence
cargo build --locked --offline --example touch-owner-evidence
DUO_TEST_TOUCH_EVIDENCE=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest tests.test_touch_owner_lab -v
```

Use the existing restricted `DUO_TEST_XVFB` override if system Xvfb is absent.
`DUO_TEST_TOUCH_EVIDENCE=1` selects only
`target/debug/examples/touch-owner-evidence`; a missing or redirected executable
fails the opt-in check rather than silently running the Python-only lab. The
test does not build/download/install tools or expose the repository directory.
The helper's bounded newline protocol is private supervision plumbing, not an
installed service or public recovery interface. Its potentially blocking reads
are bounded by the supervisor/session and outer test deadlines.

**Executed evidence:** the existing 27 history-store tests passed on Rust 1.89.
The first new filesystem intent-gate test compiled and failed behaviorally
because transition processing was not implemented; after implementation all
**5 Rust example tests passed**, covering synced intent, complete return,
missing completion, invalid/drifted frames and refusal to reopen. Default
`cargo test --locked --offline --all-targets` and doctests passed on 1.89.
Formatting passed with installed 1.90 tools. Strict 1.90 Clippy encountered an
unchanged `collapsible_if` warning in `history_store.rs:232`; scoped Clippy
passed with only that lint allowed, without changing unrelated library code.
The initial system Cargo 1.65 could not parse edition 2024; no tool was installed
or edition lowered. These environment limits are not a TDD red result.

Real Rust-integrated lab runs passed **3 tests, zero skips, in 5.390 and 5.712
seconds**, asserting all eight scenario markers. The original isolated mode
still passed in **3.783 seconds**. With system Xvfb absent and no overrides,
3 tests completed in **0.013 seconds**, including one explicit acceptance skip.
The existing 45-second internal / 52-second lab wall limits remain unchanged.

**Still blocked:** this is live new-trial evidence integration in an owned
**disposable** environment, not durable production recovery. It does not test
power loss/fsync failure on this filesystem, a hung server-side setter,
arbitrary supervisor loss/recovery, authenticated persisted identity, or host logind
revocation/launch authority. No restored checkpoint is adopted, even when
all bytes/readbacks match. Session/device authority, real libinput/contact
acceptance and production GUI/rescue integration remain separate gates.
**J10 remains 50% → 50%; J9 remains 75% → 75%.** The controlled
supervisor-loss/partial-return refusal slice above now adds evidence without
recovered authority. A host action still requires a separately reviewed trusted
launch/revocation contract, not a shortcut through this test helper.

## Disposable recovery-owner acceptance lab (2026-11-13)

The concrete lab in [`tests/test_touch_owner_lab.py`](../tests/test_touch_owner_lab.py)
and its [runner](../tests/fixtures/touch_owner_lab.py) now demonstrates an
**owned disposable session**, not authority over the existing desktop. A
supervisor starts and owns Xvfb, creates private per-scenario Xauthority, and
checks that the Unix `SO_PEERCRED` PID on its authenticated Xlib connection
matches that live child. An owner worker serializes two-property operations;
short-lived GUI clients use an independently reachable private Unix socket.
The second nine-float property is synthetic, **not libinput calibration**.

The outer test builds an empty bubblewrap root using read-only `/usr`, existing
`/bin`, `/lib`, `/lib64` paths, `ldconfig`, selected loader/account files, fonts
and X11 configuration. On this Debian system one exact GL alternatives file is
also needed. Only the fixture and validated Xvfb executable are mounted under
`/lab`; no repository directory or host home is exposed. Root is remounted
read-only. `/tmp` is private; `/dev`, `/proc`, `/sys` and `/run` are replaced;
all namespaces are unshared, the environment is cleared and inherited file
descriptors are closed. A real host-side Unix-socket sentinel remains invisible
and unconnected, an intentionally inheritable socket is not inherited, and the
initial process asserts that `/home`, `/root`, host input/DRM paths and inherited
socket descriptors are absent. A read-only bind of the entire host root was
rejected in review because filesystem sockets remain connectable through it.

The fixed protocol has bounded newline JSON, same-UID peer checks, a `0700`
parent and `0600` socket. Before work the supervisor marks uncertainty; only a
complete worker acknowledgement after successful setters and independent reads
of both matrices clears it. Five real-server cases assert:

- A client sends apply and exits abruptly; a new client can inspect confirmed
  state and restore both properties, including after 2.2 seconds of idle time.
- Duplicate apply makes no additional lab `put()` attempt.
- Deliberate external drift refuses restore without an additional put attempt.
- The worker exits after successful writes/readbacks but before acknowledgement;
  the endpoint remains reachable, reports uncertainty, and refuses apply/restore
  despite matching values. No worker restart or blind recovery is attempted.
- Server death retires admission; explicit session revoke refuses further
  writes. Neither path makes another lab put attempt.

A shared counter increments **before every lab `put()` invocation**, including
bootstrap, deliberate drift and unacknowledged writes. It is not an audit of
arbitrary third-party X11 requests or proof of atomicity. Cleanup uses nested
`finally` blocks so an earlier cleanup error does not skip later resources;
a focused failure regression verifies this behavior. The lab has a 45-second
internal alarm and 52-second outer limit, with PID-namespace teardown as the
last containment boundary, not a replacement for child reaping.

Run from the repository root with system `Xvfb`, `bwrap`, `xinput`, and `xauth`:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_touch_owner_lab -v
```

Without Xvfb the acceptance test explicitly skips. For local validation only,
`DUO_TEST_XVFB` may name the **absolute** repository-local
`.private/owner-lab-tools/xvfb-root/usr/bin/Xvfb`; other executables, arguments
and symlink redirection are rejected. No download or installation is performed
by the test. The locally supplied Debian `xvfb` package
`2:21.1.7-3+deb12u13` (amd64) was verified before extraction with SHA256
`975440b40f6d44cbc806134c624a22ef1cd9a4ba9f7ad2706faf9ae96185eac3`.
All dynamic libraries resolved. Installed `xserver-common` is `deb12u11`, below
the package's declared `deb12u13` minimum: successful narrow execution is not
Debian package dependency compatibility or supported deployment evidence.

After allowlist correction, the real run passed **3 tests, zero skips, in
3.823 seconds**, asserting all five `owner-lab:<case>:OK` markers (`restore`,
`drift`, `crash`, `death`, `revoke`). A repeat passed all three tests without
skips in **3.796 seconds**. With the private override unset, the default run
passed the two local regressions and explicitly skipped the acceptance test
because system Xvfb is absent (3 tests, 1 skip, 0.012 seconds).
The first allowlist run failed before
display allocation because the GL alternatives target was missing; no host
root fallback was used. Earlier broad-root runs are superseded as isolation
evidence. No host display/device writes, uinput, root privileges, service
installation or authentication changes were used for this lab.

**Limits:** sequential two-property reads/writes are not atomic and can miss
concurrent ABA changes. This does not test physical input streams, real libinput
calibration, ambiguous server-side setter timeouts, actual logind revocation,
logout/login authority, owner-crash recovery, or production GUI/rescue integration.
The initial checkpoint did not integrate Rust evidence; the optional integration
above now closes that narrow disposable sequencing gap only. It establishes only isolated owned-session
bootstrap and GUI-independent endpoint behavior. **J10 stays 50% → 50%; J9
stays 75% → 75%**, not a 90% milestone or permission to enable a host writer.

## Observed session and process evidence

The environment exposed `XDG_SESSION_TYPE=x11`, `XDG_SESSION_ID=3`, and `DISPLAY=:0`. A bounded read-only `loginctl show-session 3` query reported:

```text
Id=3
Seat=seat0
Display=:0
Remote=no
Leader=5427
Type=x11
Class=user
Active=yes
```

`xinput --list --short` and `xinput --list-props 22` succeeded against the current X11 display; the latter identified the ELAN finger candidate as XInput ID 22, `/dev/input/event10`, VID:PID `04f3:2a5a`, with captured matrices. A separate read-only sysfs check found event10 character-device major:minor `13:74`, matching `/sys/class/input/event10/dev`, and the ELAN input name. These are captures from this session, not stable IDs.

However, a bounded system-bus `org.freedesktop.login1.Manager.GetSessionByPID` query for the probing process failed:

```text
Call failed: PID ... does not belong to any known session
```

The process cgroup was under `user@1000.service/.../plasma-plasmashell.service`, while logind reported the X11 session leader under `session-3.scope`. The environment's `XDG_SESSION_ID` can resolve a valid active session independently of whether the probing PID belongs to it. `/proc/self/sessionid` returned audit session ID `4`; it is not logind session ID `3`. Do not equate these values or treat the inherited environment as proof of process/session membership. This execution environment therefore did **not** demonstrate a reliable PID-to-logind-session binding.

A follow-up read-only check on 2026-11-01 found that `GetSessionByPID` also rejects the already-running KDE user-service processes `plasmashell`, `kwin_x11` and `kded5`. Meanwhile, `loginctl show-session 3` still reported the local X11 session active on seat0 and `:0`. These PIDs are ephemeral. A normally packaged Duo Control GUI was not running, so its exact launch-path behavior remains unknown. On this KDE desktop, requiring `GetSessionByPID` to succeed for every GUI PID would exclude even core desktop processes; this cannot be the sole admission gate.

## Authenticated X11 transport peer (2026-11-01)

On the same active X11 workstation, an Xlib `XOpenDisplay(NULL)` connection
succeeded. `XConnectionNumber` returned the connection's Unix-domain socket
file descriptor. Read-only `SO_PEERCRED` on **that authenticated connection**
identified a root-owned Xorg process (PID 1030 at capture time), matching the
peer of `/tmp/.X11-unix/X0`. The active `loginctl` session was X11 session 3,
user 1000, local on `seat0`, with `Display=:0`; the seat had one listed active
session. The Xorg process's cgroup was `/system.slice/sddm.service`, **not**
`session-3.scope`; a filtered inspection of its launch arguments found
`-seat seat0` and an `-auth` flag. The authorization path and cookie were
neither printed nor stored. PIDs, session IDs and socket names are ephemeral.
No input events or XInput setters were used. The optional, read-only
`tests/test_touch_routing_x11_peer.py` makes this check repeatable: its default
tests reject non-UNIX transport and verify local peer extraction with an
in-process socket pair; its host probe runs only when explicitly requested:

```sh
DUO_TEST_X11_PEER=READ_ONLY_LOCAL_X11 python3 -B -m unittest tests.test_touch_routing_x11_peer -v
```

It opens two authenticated Xlib connections, checks that both are Unix-domain
and have the same peer credentials, then closes both. It does not print an
Xauthority cookie, invoke KScreen/XInput or change any server property. It
passed on this X11 workstation on 2026-11-01; equal credentials across two
connections do not establish a persistent server identity or user-session
membership.

This binds the authenticated Xlib **transport** to one local server process
and independently corroborates that Xorg advertises seat0. It does **not**
prove that the separately launched KScreen query, XInput subprocess or
installed GUI connects to the *same process*, that a particular output is a
physical panel, or that the Xorg process can be mapped to logind session 3 by
PID membership. `sddm.service` may manage multiple X servers; a matching
`DISPLAY`, seat string or Xorg PID observed at different times is not a
race-free authorization. A malicious or stale server may expose an X11 socket
under a matching path; successful Xlib authentication establishes access to
that server, not its authorization to change this particular laptop.

A prospective **read-only** collector can capture peer credentials from the
actual authenticated connection, reject non-local transports and changed
server lifetimes, and cross-check a second connection immediately before use.
That is only one ingredient of an admission policy: KScreen and XInput would
need to be bound to the same server and active local session, with device
lifetime, geometry and independent recovery verified separately. Until those
gates are implemented and tested, it must not enable routing writes.

## Consequence for a read-only collector

A collector can safely gather an **untrusted snapshot** by querying the X server it can connect to, resolving its device node through sysfs, and reading KScreen geometry. A successful XInput query proves only that the request reached an X server using the process's current display/authentication environment. It does not prove that this is the intended logind seat/session or that the named output is the physical lower panel. A successful `loginctl show-session "$XDG_SESSION_ID"` proves that the supplied session ID exists, not that the caller belongs to it. An `XDG_SESSION_ID`, `DISPLAY`, connector name, XInput ID, `/dev/input/eventN`, inode or EDID field alone is not a sufficient identity contract.

Keep any collector explicitly observational: label provenance as unverified, fail closed on missing/ambiguous/disagreeing captures, and do not expose it as write authorization. Before using session identity to authorize routing changes, identify the X server reached by the installed GUI's authenticated connection and establish a trustworthy relationship between that server, the active local seat/session, the KScreen inventory and the physical input. Do not substitute inherited labels or a matching XInput ID for that proof. `GetSessionByPID` success is one possible signal, **not** a universal requirement or fallback to `GetSession(XDG_SESSION_ID)` on failure. If an alternative binding cannot be demonstrated, keep live routing unavailable.

## Concrete read-only connection boundaries (2026-11-02)

The packaged desktop entry starts the GUI executable. Its GTK application
currently calls `inventory_displays()` for display refresh, not the touch
adapter. An explicitly opt-in GTK activation probe can now query
`SO_PEERCRED` on **that live GDK X11 display's Xlib socket** using
`gdk_x11_display_get_xdisplay` and `XConnectionNumber`; it opens no companion
X11 display and is designed to refuse non-X11 backends or missing socket
evidence; a live Wayland refusal has not been exercised. Set
`DUO_TEST_GUI_X11_PEER=READ_ONLY_LOCAL_X11` before launching a GUI instance
to print only PID/UID/GID and an explicit `session unbound` label to stderr.
A bounded, opt-in run of the locally built GUI on 2026-11-08 (not the packaged
installation) reached activation and reported a root-owned Unix-socket peer
(PID 1050 at the time); it was stopped by a seven-second timeout. A first
private-bus run did **not** reach activation before its timeout because portal
startup stalled, so it provides no connection evidence. Neither test binds
XInput/KScreen to that peer, proves the installed GUI launch path, or enables
routing admission. PID values are ephemeral.

The read-only touch adapter in `src/touch_routing/host.rs` separately launches
`/usr/bin/xinput` for its
list and property queries, then calls `display::inventory_displays()`; the
latter launches `kscreen-doctor --json`. The adapter's `UnixStream::pair` is
only for captured child stdout/stderr, **not** the child's X11 connection.
Captured text contains no actual connection peer. An extra Xlib probe
connection is **not** evidence about those existing GUI, XInput or KScreen
connections. KScreen may also query a backend outside the helper process.
On this workstation, a read-only
2026-11-08 session-bus inspection assigned `org.kde.KScreen` to
`kscreen_backend_launcher` (PID 221283 at the time). Inspection of that
process found the `KSC_XRandR` backend and X11 socket descriptors. This
supports a doctor → D-Bus → KScreen backend → XRandR path, **not** proof of the
peer of the backend's actual X connection during the JSON request. Looking at
an unrelated socket in `kscreen-doctor` would not establish it either.

The next safe integration slice is a **read-only opt-in** test that obtains the
peer from each *actual* connection that supplies an observation, rather than
from a companion connection. Refuse nonlocal transports, unavailable peers or
mismatched server lifetimes while the connections are open. First establish
which GDK socket and KScreen backend provide those reads; if an actual peer
cannot be observed, report `unbound`, not `verified`. Test fake peer mismatch,
missing peer and non-Unix transport before a host run. The Rust application
now exposes only the opt-in GUI hook; the XInput and KScreen actual-connection
hooks remain plans, not a passing end-to-end test. Even a same-server result
would still need active-seat, physical-device and independent-recovery proof
before any setter.

The existing `/usr/bin/xinput` calls are separate short-lived connections. A
future read-only XInput collector could own **one** Xlib `Display*` for discovery
and property reads, capture `SO_PEERCRED` on that display's actual socket, then
close it once. XI2 offers `XIQueryDevice` and `XIGetProperty` for this path, with
unique exact-name pointer selection and strict property type/length checks;
the installed Xi 1.8 and X11 1.8.4 development headers expose these APIs.
Crucially, a synchronous Xlib query can block: replacing the existing
five-second, kill-and-reap `xinput` subprocess with an unbounded in-process
call would **weaken** the safety gate. A separately supervised, read-only
helper with an enforceable timeout is the preferred next prototype; it must
report the peer of its own query connection, not a side-channel probe. Do not
report it as the peer of today's `HostObservationSource` until that source
actually uses it. An independent KDE backend connection-to-D-Bus-owner proof
remains necessary, or a reviewed redesign that obtains geometry from the
same owned X server connection and checks KDE's effective layout separately.
An explicitly gated standalone prototype now lives at
`src/probes/xinput_connection_probe.rs` (`xinput-connection-probe` Cargo feature).
Its parent supervises a separate read-only Xlib/XI2 worker with a five-second
kill-and-reap deadline, a small output cap and a 512 MiB Linux `RLIMIT_AS`
virtual-address-space cap on the worker before opening Xlib; this does not
bound the X server's or system-wide memory usage. The worker reads the actual
connection peer, selects one enabled exact-name slave pointer and queries its
`Device Node`, `Coordinate Transformation Matrix` and
`libinput Calibration Matrix` properties on that connection. It requires two nine-item `FLOAT`
affine matrices and rejects missing, non-finite, singular or non-affine values.
A first implementation incorrectly expected six calibration items and read
format-32 XI2 data at a 64-bit word stride; a bounded host run failed closed.
The corrected read uses the host's observed nine-item property and packed
32-bit values. The worker now reads **each matrix twice** on that same
connection and refuses any observed bitwise drift or read failure. These are
still sequential queries: a change-and-revert between reads (ABA) can escape
notice, and no atomic pair is proven. A bounded read-only X11 run on
2026-11-09 returned root peer PID 1064, XInput ID 22, `/dev/input/event15`,
identity CTM, and calibration scale Y ≈ 0.485830 / offset Y ≈ 0.291498
across those reads. Earlier reads saw peer PID 1050 and event16; these
numbers are ephemeral. Fifteen isolated probe tests passed, including a
regression where a parent-held stdout descriptor had previously masked
worker exit until timeout. This is not a production collector: the
existing adapter still uses independent `xinput` subprocesses, the installed
GUI and KScreen backend are not jointly bound to this peer, the internal worker
protocol is not a malicious-local-caller security boundary, and an event
number can change. Neither the prototype nor the proposed KDE redesign is a
reason to enable an ELAN setter.

## Matching-version KScreen API audit (2026-11-11)

The installed KScreen packages are Debian `4:5.27.5-2` (`kscreen`,
`libkf5screen8`, and its backend binaries/data). A bounded introspection of the
already-owned **unique** session-bus name exposed `/backend` interface
`org.kde.kscreen.Backend`: `getConfig`, `setConfig`, `getEdid` and
`configChanged`. Only introspection was invoked; no setter, backend request,
quit method or service restart was called. Using the unique owner avoided
auto-activating a missing well-known service.

The matching Debian source was downloaded into an ignored disposable directory
with `apt source libkscreen=4:5.27.5-2`; no package was installed or built. Its
hashes matched the APT source metadata:

| Archive | SHA-256 |
|---|---|
| `libkscreen_5.27.5-2.dsc` | `384e7f99e1d19c9fdc1c5e1fc3462aed7ebd3d7d610613eb102ea26ede54b468` |
| `libkscreen_5.27.5.orig.tar.xz` | `29aff3f28d8706e864b914dea4ab59e5518ed0381bb1c6625f454f08196deb65` |
| `libkscreen_5.27.5-2.debian.tar.xz` | `b9cd2d20a21b234b43855a4e32d7078d33863fae576f306603e9f5fcb26fa1ad` |

In the [matching-version source](https://sources.debian.org/src/libkscreen/4%3A5.27.5-2/):

- `interfaces/org.kde.KScreen.Backend.xml` matches the observed interface.
- `src/backendlauncher/backenddbuswrapper.cpp::getConfig` serializes
  `mBackend->config()`; `src/configserializer.cpp` returns configuration,
  output and screen fields, not an X connection descriptor, peer, server
  lifetime or session association.
- `backends/xrandr/xrandr.cpp::config` returns the internal configuration model.
  It uses the separate connection in `backends/xcbwrapper.cpp`, opened by
  `xcb_connect(nullptr, nullptr)`, deliberately distinct from Qt's connection.

**Conclusion for this examined interface/version:** the current D-Bus/JSON path
cannot supply the required actual-connection binding to an application-only
collector. Merely reading another socket from the backend or opening another
connection does not repair this. This is not a claim about all future KScreen
interfaces, proof that a particular installed binary matches the source, or
authorization to instrument/restart KDE.

## Same-owned-connection raw RandR prototype (2026-11-11)

The existing supervised probe has a second explicit mode:

```sh
timeout 8s target/debug/xinput-connection-probe READ_ONLY_LOCAL_X11_RANDR
```

Build the opt-in binary with the `xinput-connection-probe` Cargo feature. This
mode additionally links the existing native XrandR library; it does not install
anything. `src/probes/xrandr_geometry.rs` receives the **same owned `Display*`**
used for peer credentials, XI2 device selection and both matrices. It opens no
additional display and issues no setters or input-event subscription.

The worker reads the root size, resources and generation timestamps, up to 32
output records with names bounded to 128 UTF-8 bytes, active CRTC geometry and
current/pending raw signed 16.16 transforms. It rereads resource timestamps and
requires two validated equal geometry captures. The parent requires canonical,
strict-schema JSON and refuses a missing geometry field instead of silently
accepting old-mode evidence. Geometry mode has a 64 KiB output cap; the original
mode retains its 512-byte cap. Both retain the five-second kill/reap deadline
and worker-only 512 MiB address-space cap. Compiled local C-header size/offset
measurements match the Rust LP64 FFI layouts; 22 isolated probe tests passed.

**This is not a complete geometry/admission backend.** Panning and transform
filter metadata are omitted and explicitly labelled in the schema. Raw values
are not an interpretation of KDE logical scale. The input matrix pair is read
before the geometry pair; neither pair nor their combination is atomic, and
ABA can evade repeated reads. `HostObservationSource` is unchanged.

A bounded host run succeeded on 2026-11-11. The connection peer was root PID
1011; the ephemeral ELAN candidate was XInput ID 15, `/dev/input/event6`. The
raw framebuffer was `3840 × 3500`, with two connected active outputs:

| Output | Position | Raw CRTC size | Raw transforms |
|---|---|---|---|
| `eDP` | `(0, 0)` | `3840 × 2400` | Current/pending identity |
| `DisplayPort-0` | `(0, 2400)` | `3840 × 1100` | Current/pending identity |

Ten additional outputs were disconnected. A separate read-only
`kscreen-doctor --json` query reported matching positions/sizes, scale `1` and
rotation `1` for those two outputs. This numerical agreement does **not** bind
KScreen's actual connection, establish general logical-geometry equivalence or
verify physical touch. The probe retained its `unverified; read-only` label.

## Remaining admission block and action boundary

The current active local logind session was X11 session `3`, `seat0`,
`Display=:0`, leader PID 6530. `GetSessionByPID(1011)` returned
`NoSessionForPID`. These are ephemeral observations. That failure alone is
**not** a universal refusal rule: display-manager servers and KDE user services
may legitimately live outside a logind session scope.

A final bounded read-only inspection checked the already-owned system-bus
`org.freedesktop.DisplayManager` service. Its manager exposes `Seats` and
`Sessions`; the seat exposes switching/locking methods and a `Sessions`
property. No switching or locking method was invoked. Both the manager's
`Sessions` and `Seat0.Sessions` reads returned empty object-path arrays while
logind session 3 was active. Thus this exposed runtime interface supplies no
session object through which this collector can establish the missing bridge.
The cause of the empty lists was not established; do not generalize this result
to every SDDM version or invent a configuration repair.

What remains missing is a trusted, lifecycle-aware association between the
particular authenticated server and the intended active session, followed by
an independently reachable **host-session** recovery owner. The disposable
owned-server lab above does not supply that desktop association. A matching display/seat label,
prospective VT/argv match, or second connection to the same PID is corroboration,
not that association. A retained server across logout/login or a session switch
can preserve those endpoint facts. No VT-based fallback admission was added.

The next critical-path decision is a reviewed owner/launch contract providing
that association and its revocation behavior, not another evidence envelope.
A trusted integration/broker could provide it, but no such contract or endpoint
has been demonstrated for the host desktop here. The disposable lab demonstrates
only its own server/owner lifetime. Adding privilege alone would not prove it. Keep
routing actions unavailable; do not install services, change KDE/authentication
or write the ELAN merely to make a PID query succeed. The raw-geometry prototype
can be extended read-only, but cannot by itself close this action-admission gate.

### Architecture decision before deployment

The recommended direction is a **trusted session-launch/owner contract**, not
an application-side fallback from labels. Before installing or enabling it,
review which trusted component supplies the server/session lifetime association
and how the association is revoked. The proposed contract must identify:

1. The actual authenticated X server peer and its kernel process lifetime,
   the intended logind session lifetime, seat and user—not just display names.
2. A startup and supervision path independent of GUI survival. Spawning another
   GUI child or running an ordinary user service is not proof of that path.
3. Admission retirement before session/server/device/owner loss, with explicitly
   uncertain handling of unacknowledged operations and no restart adoption.
4. An upper-screen rescue route reachable independently of the GUI and failed
   input mapping, validated first in the disposable server.

This is a proposal requiring an authoritative integration, not an implemented
broker or a claim that privilege supplies identity. Installing a service,
changing session startup/authentication or instrumenting KDE goes beyond the
read-only checks performed here. A separately approved operator-confirmed,
bounded experiment would be a different, narrower contract—not an automatic
fallback and not completion of the general application milestone. Neither
choice grants permission for an ELAN write before its own recovery/identity
gates and specific trial authorization are met.

## Attested-launch experiment preparation (2026-11-15)

**Design and source research only; no provider implemented or attestation
issued.** Permission to prepare this experiment is not permission to edit host
SDDM/PAM/services/authentication, log out, restart anything or run setters.
The existing desktop remains unverified and preview-only.

### Version-matched provenance and the actual launch boundary

The installed package is **SDDM 0.19.0-5**. `apt-get source --download-only
sddm=0.19.0-5` retrieved its Debian source, then SHA256 checks against
`apt-cache showsrc sddm` passed before `dpkg-source -x` extraction in the private
research directory. Nothing was built or installed. The source archives were:

| Artifact | SHA256 |
|---|---|
| `sddm_0.19.0-5.dsc` | `39cfd2a1695af304ac44164090b6e02e419051abee021efb28929b3ddea2ab44` |
| `sddm_0.19.0.orig.tar.gz` | `e76da1f13d5ad5e0179e3fec57543126044339405ef19c397e105e0807bd4e41` |
| `sddm_0.19.0-5.debian.tar.xz` | `e0460c9eafb5f1825ddf5069dac01c22e26243dddea8bdac2ccf943c71742569` |

`dpkg-source` could not verify the maintainer signature because its public key
was unavailable. These are digest checks against local APT source metadata,
not independent signature verification or proof of binary reproducibility.
The installed `/etc/sddm/Xsession` matches the extracted `debian/Xsession`
byte-for-byte (SHA256 `9bdbde965c5b5ad98939e3541e4c64133b6a34589d8083fcf26e4606fbe103e0`).
The inspected `/etc/sddm.conf` and `/etc/sddm.conf.d/kde_settings.conf` contain
no overrides of the inspected X11 executable-hook keys. Debian's build selects
`/etc/sddm/Xsession` as `SessionCommand`.

Version-specific source findings, not claims about every SDDM release:

- [`Display.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/daemon/Display.cpp/)
  constructs one `Auth` and `XorgDisplayServer` under each `Display`. It assigns
  that display's name/seat to the login helper; it also has a reuse-session
  branch. That branch must be rejected by the first experiment, not silently
  treated as a fresh authenticated launch.
- [`XorgDisplayServer.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/daemon/XorgDisplayServer.cpp/)
  owns the server `QProcess`, starts it with `-displayfd` and the display's seat,
  and observes its termination. `DisplayCommand` runs during server setup,
  before a user session is established. `DisplayStopCommand` runs after server
  termination. Neither supplies the live user-session association or a timely
  session-switch revocation by itself. **Do not run these hooks for research:**
  the existing setup path also invokes `xsetroot`.
- [`PamBackend.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/helper/backend/PamBackend.cpp/)
  calls `pam_open_session`, imports PAM environment, then calls
  `Backend::openSession` to launch `UserSession`.
  [`UserSession.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/helper/UserSession.cpp/)
  drops groups/UID before executing `SessionCommand`. The installed Xsession
  script can source user profiles before `/etc/X11/Xsession`; a root-owned
  wrapper there is still user-context code, not a trusted issuer.
- [`HelperApp.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/helper/HelperApp.cpp/)
  reports a boolean session status and closes PAM when the session finishes.
  [`Auth.cpp`](https://sources.debian.org/src/sddm/0.19.0-5/src/auth/Auth.cpp/)
  relays that boolean, not an authenticated logind-session lifetime assertion.
  Its existing helper handshake must not be repurposed as an attestation
  protocol merely because it is local; a new issuer needs explicit peer and
  child-lifetime verification.
- In the extracted `src` tree, `DisplayManager::AddSession`/`RemoveSession`
  occur only as declarations/definitions, with no callers found. This is
  consistent with the observed empty manager/seat `Sessions` arrays; it does
  not prove the runtime cause. Even publishing those objects would not alone
  bind an authenticated X connection to a logind session lifetime.

### Proposed provider and exact source touchpoints

**Candidate provider: an instrumented SDDM daemon plus its original PAM helper,
not a shell wrapper, ordinary user service or new root process guessing labels.**
This is a proposed source change, not an available extension/API or a ready
host patch. The first implementation would be an observer only: no authorization
capability, X cookie export, input/display setter or production admission API.

The proposed changes are confined to a version-matched **disposable guest**:

1. In `XorgDisplayServer.{h,cpp}` and `Display.{h,cpp}`, retain the launched
   server's kernel lifetime and a fresh per-login generation associated with
   the existing `Display`/`Auth` objects. Keep it distinct from a reused server
   name or display number. Instrument server stop, helper finish and display
   stop. A pidfd is a lifetime pin, not the source of the association; acquisition
   must occur while the original direct child is still managed without a
   reap/PID-reuse gap, otherwise emit refusal.
2. In `Auth.{h,cpp}` and `HelperApp.{h,cpp}`, introduce a dedicated bounded local
   observer channel. Authenticate the original launched helper's actual kernel
   credentials against its pinned child lifetime, not a caller-provided PID,
   helper ID, environment variable or root UID alone. A daemon-created private
   listener (`0700` parent, `0600` socket) with helper-initiated connection is
   one candidate. Do not assume socketpair `SO_PEERCRED` identifies the forked
   sender: those credentials reflect connection creation. Descriptor ownership,
   exec inheritance and channel teardown need real tests before selecting the
   final transport. Never log the existing auth protocol or credentials.
3. In `PamBackend::openSession`, after successful `pam_open_session`, trigger
   a report from the original helper. The daemon must independently ask logind
   `GetSessionByPID` for that credential-verified helper, then read the returned
   session object's user, seat, type, service, active/state and leader. Reject
   missing/ambiguous lookup, greeter, remote, reused or non-X11 session. Do not
   substitute PAM/XDG environment labels when lookup fails. Whether this helper
   is attributable at that exact point is a **runtime hypothesis to test**.
4. Join those observations only inside the daemon's original display/login
   generation. Require successful actual `UserSession` launch as well as the
   PAM-open observation; a PAM success alone is not a launched user session.
   Preserve the mapping through this original helper, never reconstruct it by
   scanning existing sessions. The later read-only consumer must compare its
   actual authenticated X peer with this pinned server while both remain live;
   this preparation has not executed that join.
5. Subscribe to logind session/seat changes and system-bus owner loss, and
   retire the observation on inactive/closing/removed session, server/helper/
   provider death, channel loss, missing events or bounded liveness failure.
   Register watches before the initial snapshot and revalidate it. Use a
   proposed 2-second observation expiry checked by the consumer; expiry or
   uncertainty cannot be repaired by an old positive record. This bounds stale
   **observation**, not atomic revocation of an in-flight X request. No restart
   adoption or issuance from retained history is allowed.

Only a root-compromise-excluded threat model is plausible here: a malicious
privileged issuer can lie. Same-UID callers, mutable labels, PID reuse, inherited
FDs and stale/replayed messages must nevertheless fail the contract. Log only
bounded generation/sequence, relative monotonic timing, process/session lifetime
metadata, event source and refusal reason in guest-private storage. Do not log
cookies, passwords, full environment, auth file paths, user profiles or raw PAM
traffic. Export a sanitized result summary, not guest auth/debug logs.

### Execution, negative controls, rollback and stop gates

No executable prototype was added: without the real helper/PAM/logind join,
another synthetic issuer would only repeat the disconnected-model problem.
A complete SDDM build was not attempted: existing `pkg-config` finds Qt5Core,
DBus, Gui and Test 5.15.8 plus libsystemd 252, but Qt5Qml, Qt5Quick and PAM
metadata probes fail. This is missing build metadata, not proof their runtime
libraries are absent. No `qemu-system-x86_64` executable was found. Do not run
SDDM's `--test-mode` on the host as a substitute: its inspected path starts
Xephyr and is not a demonstrated isolation boundary for PAM/logind.

The proposed experiment must first have a named, disposable guest image and
runner with recorded digests, the matching source/build dependency manifest,
no shared host home/input/GPU/session bus, and a recoverable snapshot. None is
currently selected or validated. Inside that guest only:

1. Build the observer patch and review its executable/security diff before
   deployment. Record exact patch and binary hashes. Keep guest PAM policy and
   Xsession scripts unchanged; the proposed binary changes are the instrumented
   daemon and its helper as a matched pair. Exact install/restore commands depend
   on that guest's approved package layout and are deliberately **not invented**.
2. Start a fresh guest login under that pair. Capture prepare, PAM/logind join,
   actual session launch and observed-active events. Destroying a separate
   read-only observer client must not destroy the provider or lose revocation.
3. Mutate client `DISPLAY`/`XDG_SESSION_ID`, submit another process/session PID,
   replay a prior generation/sequence, reconnect after provider restart, keep
   inherited channel copies open and stall replies. Each must refuse/expire;
   no stale positive may survive by timeout being mistaken for EOF.
4. Exercise actual guest logout, a second guest session/seat activation,
   helper/server/provider termination and observer disconnection. Verify
   explicit retirement or expiry within the stated bound, without rebinding an
   old generation to a new login. A server retained across sessions is a
   mandatory negative control. Label-only mutations are not lifecycle tests.
5. If `GetSessionByPID` at the PAM boundary fails, any lifetime pin/channel
   check is ambiguous, dependencies differ, auth material appears in output,
   or isolation cannot be demonstrated, stop and record refusal. Do not move
   processes between scopes, change PAM, repair SDDM or restart the host to
   make the hypothesis pass. Even success remains read-only guest evidence,
   not production host authority or permission for physical input actions.

Rollback is guest snapshot destruction/reversion after all guest processes are
stopped, with the original matched SDDM package restored if the guest is reused.
A retained experimental binary or missing snapshot blocks further runs. No host
service/configuration was changed, so this design has no host rollback action.

**Smallest next authorization/resource:** supply or approve a specific throwaway
VM image/runner and guest-only dependency provisioning, source build/replacement
of the matched SDDM daemon/helper, plus guest login/logout/session-switch and
process-kill tests under the above controls. No host install, SDDM/PAM/service
edit, desktop disruption or setter is requested. Review the source patch before
any guest deployment. An alternative host experiment needs a separate exact
file/change/rollback proposal; no shell-hook edit can honestly stand in for the
missing provider identified here. **J10 50% → 50%; J9 75% → 75%**: this is a
concrete experiment design with a real resource/authorization gate, not solved
attestation or milestone completion.

## Read-only VM resource feasibility (2026-12-04)

**Feasibility inventory only.** No package/image was downloaded, installed,
extracted or booted during this check. No host configuration, service, group,
ACL, PAM/SDDM/authentication or desktop session was changed. The only device
operation was a bounded read-only KVM API query, not VM creation. This refines
the proposed experiment above; it does not demonstrate trusted launch.

### Observed resources, not an installed guest environment

| Item | Observed result | Boundary |
|---|---|---|
| CPU | x86-64, 16 logical CPUs available to this process, AMD `svm` flag; `kvm` and `kvm_amd` already loaded | No module loading or BIOS change; guest acceleration has not been exercised |
| KVM access | `/dev/kvm` has a named-user read/write ACL; `O_RDONLY` plus `KVM_GET_API_VERSION` returned `12` under a 2-second bound | No `KVM_CREATE_VM`, vCPU allocation or write; API access is not a successful QEMU/KVM boot, and the ACL may not persist across sessions |
| RAM | 62.08 GiB total; available-memory samples approximately 44.5–46.2 GiB | No finite `memory.max`/`cpu.max` found in the six visible current cgroup ancestors; no memory reservation or runtime allocation test |
| Storage | Repository, `.private` and `/tmp` share one filesystem with approximately **22.04 GiB free** at capture | `/tmp` is not additional capacity; no alternate filesystem identified in the shallow `/mnt`/`/media` check; nothing deleted |
| Runner | No QEMU system executable, `qemu-img`, libvirt/virt tools, VirtualBox/VMware runner or Boxes executable found in the checked system paths | A Docker client exists, but no daemon was contacted and no container/image inventory or VM runner is established |
| Guest images | No candidate image in the bounded project private/debian/validation search or the fixed standard libvirt/Boxes/VirtualBox image locations | Not a claim that no image exists elsewhere; no broad home scan, image mount/import or image-content read |
| Existing source | All three retained SDDM `0.19.0-5` source archives still match the previously recorded SHA256 values; extracted source exists | No new source download needed; the earlier missing maintainer-signature verification remains a limitation |
| Console/media tools | X11 environment labels present, `ssh` and `genisoimage` available; no VNC viewer, virt-viewer or QEMU GUI module installed via the checked packages | No window/viewer, SSH connection or media generation was attempted; labels are not GUI acceptance |

A read-only package simulation used:

```sh
apt-get --simulate --no-install-recommends install qemu-system-x86 qemu-utils qemu-system-gui
```

It proposed **21 new packages, zero upgrades and zero removals**. Cached metadata
selects QEMU `1:7.2+dfsg-7+deb12u18+b3` for those three packages; the complete
proposed set totals approximately **16.26 MiB of package downloads** and
**83.12 MiB of Installed-Size**. These are metadata estimates, not actual disk
allocation, a verified relocatable runtime or a current remote-availability
check. `apt-cache policy sddm` still selects `0.19.0-5`. No APT update, install,
autoremove or network download was performed.

### Smallest proposed guest, with explicit resource and version gates

Use **direct unprivileged QEMU**, not a new libvirt service or privileged
container. The first proposed guest is Debian **12 Bookworm amd64**, with real
systemd/logind, Xorg, SDDM **exactly `0.19.0-5`**, and a minimal X11 desktop/session
rather than full KDE. This tests the daemon/helper/PAM boundary; it is not KDE
or GX650RX hardware acceptance. A Bookworm label alone is insufficient: record
and check guest package/source versions before patching, and refuse a different
SDDM version instead of silently calling it matched.

Proposed starting allocation (not measured guest requirements):

- **2 vCPUs, 6 GiB RAM**, software-emulated display, no host GPU/USB/input device
  passthrough. Recheck host availability immediately before any approved boot.
- **16 GiB virtual qcow2 base plus one disposable overlay**, with a hashed,
  read-only prepared base. No simultaneous duplicate guests or accumulating
  overlay chain. Guest package/build caches count inside those disks.
- Require **48 GiB free** in the selected lab filesystem before provisioning:
  budget up to 16 GiB each for base and overlay, up to 1 GiB ISO, 0.5 GiB tools,
  1.5 GiB logs/export, 10 GiB untouched host reserve, plus headroom. This is a
  conservative planning gate, not a measured minimum. The observed 22 GiB does
  **not** meet it. Select owner-approved storage or have the owner free space;
  do not delete data or assume sparse files cannot fill the host filesystem.
- Proposed artifact root: ignored `.private/sddm-vm-lab/`, not created by this
  inventory. Keep disks/control sockets host-private; never expose their parent
  home or repository as a guest shared filesystem.

The candidate image source is an **official Debian 12 amd64 netinst ISO**,
not an unspecified `latest` cloud image or a newer Debian desktop. No exact
point-release filename, image digest or bootability has been selected/verified.
Before downloading the ISO, resolve the official Debian CD-image archive entry
and authenticate its checksum manifest with a trusted Debian CD-signing key;
the existing Debian package keyring alone is not proof of that CD-signing trust.
Record the exact ISO URL, size and signed digest, then compare the downloaded
bytes against that digest before extraction or boot. Stop if unavailable,
unverifiable or above the approved bound; do not substitute another OS/SDDM
version.

Prefer staging the small **Debian QEMU package set in a private tool root** over
host installation, subject to approval for downloads/extraction. First verify
fresh signed package metadata/digests, then inspect dynamic libraries, module
and SeaBIOS data lookup before executing that runner. Private extraction is
**not yet proven relocatable**; do not copy it into `/usr`, invoke maintainer
scripts, change library configuration or fall back to a host install on failure.
The simulated host installation above is an alternative requiring its own
explicit authorization, not the current recommendation or an action performed.

### Console, credentials, network and staged permission

A prospective local QEMU GTK software-rendered console avoids needing a new
VNC service, TCP listener or host display-configuration change. Its package
module and actual console accessibility remain untested. Opening that window
and interacting with a future guest requires separate boot/interaction approval.
Do not enable clipboard sharing, shared folders/9p/virtiofs, guest agents,
USB/PCI passthrough or host input-event access. Any control socket must remain
inside a `0700` private directory with `0600` permissions.

Guest accounts must be throwaway, with a unique guest-only credential supplied
or generated only when provisioning is approved. Never reuse host login/SSH
credentials, commit passwords or put them in process arguments, transcripts,
images exported for publication or raw console logs. A disposable credential
is not an attestation key. No guest account/password exists from this check.

Keep lifecycle acceptance **offline**, without a host session bus, network
bridge, port forwarding or access to host-local services. Provisioning needs
additional Debian guest packages and build dependencies; plan a separately
verified read-only offline package medium using the available media tool.
Do not assume default user-mode NAT excludes host-local services. An online
provisioning alternative needs a reviewed egress/isolation plan and its own
permission before use. Budget **up to 4 GiB total downloads** for a future
complete ISO/runner/offline-package preparation, as an explicit ceiling to
reassess rather than an observed requirement. No network test or contact with
image servers was performed here.

Permission terms are distinct: **download** transfers artifact/verification
bytes to private files; **private extraction** unpacks files there without
package registration or maintainer scripts; **host installation** changes host
package state/system paths and may run package scripts; **guest installation**
creates/modifies a VM disk, guest accounts and guest services. Neither extraction
nor any kind of installation occurred here. Approval of one stage does not
approve the others.

**Next narrow authorization, not blanket deployment approval:** allow only
verified artifact download/extraction into the proposed private root, capped at
**128 MiB of QEMU packages plus one Debian 12 ISO of at most 1 GiB**. This would
select/check the exact image and validate runner relocation without a host
install, VM disk creation or guest boot. Storage selection is still needed
before the larger base/overlay stage. Guest package-medium downloads, VM
creation/provisioning, local GUI interaction, guest-only daemon/helper replacement
and guest lifecycle faults require a later exact manifest/resource approval and
executable patch review. No such operation is implied by permission for this
read-only inventory. **J9 remains 75%; J10 remains 50%.**

## Safe next checks

1. On the normal desktop launch path, record the GUI PID, cgroup and relevant session labels without exposing Xauthority contents; check `GetSessionByPID` but treat failure as a documented outcome, not a reason to trust the labels instead.
2. The standalone worker now reads raw geometry and input properties on one authenticated connection, but is not the production collector. Define complete effective-geometry handling and a trusted session/owner contract before replacing the observation path. The examined KScreen interface cannot provide its actual connection binding; do not relabel numerical agreement as proof. Installed-GUI binding, remote/ambiguous-session refusal and an independent recovery endpoint remain **unverified**.
3. Repeat across logout/login and a second local session when available; changing only `DISPLAY` or `XDG_SESSION_ID` must never make a mismatched session appear verified.
4. Keep checks read-only. Do not move app or KDE services into different systemd scopes, alter authentication, or change input/display settings merely to make a PID query pass.

Related implementation: [inert touch-routing preview and device evidence](touch-routing-preview.md). The read-only result remains insufficient for the separate [independent recovery requirement](persistent-display-recovery-contract.md).
