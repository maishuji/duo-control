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
**not** implement the preserve-tapping controller profile.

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

## Remaining in-driver integration boundary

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

A deployable preserve profile must remove tapping and synthetic NumLock writes
from **all** these paths, establish numeric behavior with system NumLock off or
refuse activation unless it is known on, release owned keys before losing their
bookkeeping, and serialize shutdown with any still-running transport operation.
No watched-config edit, restart-as-toggle or competing device writer is an
acceptable replacement for this integration.

Keeping tapping enabled can produce normal desktop taps alongside numeric
input. Conversely, grabbing the touchpad changes pointer behavior. Choosing and
accepting that interaction is a real behavior gate; a green fake suite must not
silently replace the owner's already-working driver profile. The transport
candidate is intentionally not offered as an installer or live GUI backend.
