# GTK runtime smoke test with isolated fixtures

A private D-Bus fixture reports both enabled and disabled NumberPad states. The test checks that the inspection GUI displays each state, exposes neither mode-change button and sends no mutation request. It does not test the alpha’s X11 Num Lock fallback. See the [build comparison](../README.md#overview).

This optional test drives the real GTK NumberPad view using accessibility
actions on an X11 desktop. It does not repeat the physical NumberPad tests.
Ordinary `cargo test` does not run it or require a graphical session.

## Run

Prerequisites are an existing X11 session, the normal GUI build dependencies,
`dbus-run-session`, AT-SPI services, and Python 3 with GI and `pyatspi` available.
On Debian these are provided by packages including `dbus-daemon`,
`python3-gi`, `python3-pyatspi`, and `at-spi2-core`. The target does not install
anything or change accessibility settings.

```sh
make gui-smoke
```

The harness builds `duo-control-gui` with `--no-default-features --features gui`,
not experimental-write or packaged-helper features. It obtains the exact
executable from Cargo JSON artifacts, honoring custom target directories rather
than guessing a path to a possibly stale binary. Only this freshly requested
build is a supported launch path. `GUI_CARGO` can be overridden as for
`make gui`. The test also requires the read-only window title before invoking
any widget actions.

A temporary test window appears on the desktop and closes at the end; any
existing application window is left alone.

## Isolation and checks

- A fresh private session bus prevents app registration or service queries from
  reaching an already-running app or the real user service manager.
- A fake systemd manager serves only `ListUnitsByPatterns`. Refresh transitions
  through running, stopped, failed, no loaded instance, access denied, multiple
  instances, and recovery to running.
- A held fake reply verifies that other observations finish and Refresh remains
  available, while repeated refreshes do not accumulate service queries.
- A temporary `kscreen-doctor` fixture permits only `--json` and returns an empty
  inventory. Its invocation log must show a valid `--json` query for every
  completed core refresh, so a skipped/failed fixture cannot silently pass.
  Existing keyboard/touchpad/backlight sysfs reads remain read-only.
- The test reserves the portal name on its private bus so GTK does not launch
  unrelated private-session desktop portals or probe document mounts/keyrings.
  Settings changes are redirected to an in-memory backend in the child process.
- The accessibility tree is restricted to the PID of the owned test app. The
  script checks named controls and advertised focusability, expands/collapses
  touchpad evidence, and closes the window normally through its Close action.
- No keyboard-event listener, injected typing, device control, service restart,
  hardware toggle, or host settings write is used.

Pure harness checks for artifact selection, process-group cleanup, and late
callback verification can run without GTK or a display:

```sh
python3 -B tests/test_gui_smoke_harness.py
```

Expected runtime output contains `PASS` lines for each Refresh state, pending-query
coalescing, focusable named evidence controls, expansion/collapse, and normal
Close. A failure produces a nonzero exit and the owned GUI's diagnostic log.
The parent supervises the private test process group with a 90-second timeout;
cleanup runs on success, failure, timeout, or interruption, and terminates only
owned read-only test processes. Escalation covers the private process group
even if its leader has already exited. It never terminates an existing user
application or a real service. If the desktop is too slow to finish the held
reply check before the production method timeout, the test reports
`INCONCLUSIVE` and exits `77`, rather than claiming a coalescing regression
or a fully passing smoke test.

## Installed-package variant

`make gui-installed-smoke` reuses these checks against the validated, installed
read-only GUI inside disposable Debian 12 with Xvfb, without an existing host
X11 session. It also verifies Gio desktop-entry discovery, launch of the installed
executable, and accessible Close. See the [package test guide](gui-debian-package.md#installed-runtime-in-disposable-debianxvfb)
for the fixed artifact path, Docker/network prerequisites, isolation and cleanup.
The ordinary `make gui-smoke` still builds a fresh `gui`-only Cargo artifact;
there is no public option to substitute an arbitrary executable.

## Recorded evidence and limits

On 2026-10-20, the test ran against the target Debian 12 KDE/X11 desktop
(GTK 4.8.3/libadwaita 1.2.2), using a Rust 1.89 read-only build of `c98884b`
plus the explicit expander accessible-label fix in this change. Refresh state
transitions, pending-query coalescing, evidence expansion/collapse, control
focusability, and normal Close passed.

The runtime regression first failed because the evidence expander was exposed
as `GtkExpander` rather than its visible title. `details()` now supplies an
explicit accessible label, and the regression passes.

GTK 4.8's AT-SPI focus-grab call returned an error in this environment. The test
therefore checks **advertised focusability**, not actual Tab order, focus appearance, or screen-reader speech. It also does not establish
contrast quality, Wayland behavior, physical NumberPad activation/key mapping,
writer safety, suspend/resume, or session persistence. Those are separate checks.
An existing `gtk-modules` settings warning was observed; no user setting was
changed to silence it.

See the [GUI roadmap](zephyrus-duo-plan.md#phase-5a--build-a-capability-driven-duo-desktop-foundation)
and [hardware evidence](hardware-inventory.md#numberpad-read-only-preflight-2026-10-20)
for the boundaries between interface tests and owner-observed hardware behavior.
