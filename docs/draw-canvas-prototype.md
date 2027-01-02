# Try the local Drawing simulation

The `desktop-alpha` checkout includes a **Drawing** page separate from the inspection GUI’s **Sketch demo**. This change is not installed. Drawing uses ordinary GTK gestures, not raw NumberPad contacts. It does not change the driver, suppress pointer input, save ink, recognize handwriting or insert text.

## Try it without installing

With the [desktop alpha prerequisites](../README.md#desktop-alpha), run `make run` from the repository root. Open **Drawing**, not **NumberPad**.

1. On an empty canvas, choose **Show example** to see two crossing strokes, or choose **Start drawing** to practise.
2. Drag or use one finger inside the frame. Lift between strokes. Watch the contact marker and completed stroke count. **Square guide** and **Ink width** change the rendering, not the input mapping.
3. After lifting, use **Undo (Ctrl+Z)** to remove one stroke. **Clear drawing…** offers **Cancel** or **Clear all**. Confirmed clearing cannot be undone. If the drawing fills up, undo or clear before continuing.
4. Between characters, choose **Next character** or press `Ctrl+Enter`. Drawing stays on and the canvas empties. Only the last character is kept: on an empty canvas, **Undo** brings it back. Moving on again replaces it. **Clear all** also removes the kept character.
5. Choose **Exit drawing (Esc)** or press `Esc`. Leaving the frame mid-stroke, resizing the surface, changing pages, losing window focus or cancelling a gesture also stops drawing. Completed strokes remain in memory; unfinished ink is discarded. Choose **Start drawing** to resume.

## What the simulation demonstrates

The [GTK workspace](../src/gui_drawing.rs) feeds synthetic events to the offline session. The [surface](../src/gui_drawing/surface.rs) fits a 1500 × 1000 coordinate frame uniformly, excluding the margins. These are simulated units, not measured pad dimensions. The [canvas](../src/draw.rs) normalizes positions to `(0, 0)` through `(1, 1)` and bounds storage to 256 completed strokes and 8,192 points per stroke.

Run `cargo test --locked --offline --lib draw::` with dependencies cached for model tests. These do not validate GTK interaction, screen-reader output or hardware. The [Sketch demo smoke check](gui-smoke-tests.md) is not acceptance evidence for Drawing.

To test the offline driver adapter separately, run `python3 -B -m unittest discover -s tests -p test_numberpad_draw_owner.py` from the repository root. The fixture simulates a client that stops responding during a stroke. A manual watchdog tick revokes the lease. A held contact prevents restoration; a fresh all-up snapshot and explicit recovery acknowledgements allow it.

## Replay handwriting offline

From the repository root, with Python 3 and the desktop alpha build prerequisites available, run:

```sh
cargo test --locked --offline --features desktop-alpha --bin duo-control-gui gui_drawing::replay
```

The tests send [synthetic strokes](../tests/drawing_paths.py) for 十, 口, が, 永 and 學 through the Python listener and compare all 31 decoded strokes point by point. A separate interruption check drops the final lift of 十 and verifies that the unfinished stroke is discarded. To capture the GTK page, run `cargo test --locked --offline --features desktop-alpha --bin duo-control-gui render_workspace -- --ignored` on an isolated GTK display. Inspect `target/drawing/` for the PNGs. These are replay tests, not recognition or live input.

## Exercise the private channel on Linux

```sh
cargo test --locked --offline --features desktop-alpha --bin duo-control-gui gui_drawing::ipc
```

The harness launches its own Rust test clients, including one it kills and others it suspends and resumes. Do not start the ignored `inherited_client` test directly: the parent supplies its private socket. The filter includes both the two-process checks and the combined trial below. No GTK display, D-Bus service or input device is required. The child uses the workspace’s drawing session, not a running GTK window. `rustix` is a Linux test dependency only.

## Exercise recovery after driver loss

On Linux, run these offline checks from the repository root:

```sh
python3 -B -m unittest discover -s tests -p 'test_numberpad_draw*.py'
```

The [device model tests](../tests/test_numberpad_draw_guardian.py) exercise competing grabs, dropped reports, held buttons, stale snapshots and failed release. The [process tests](../tests/test_numberpad_draw_process.py) suspend, resume and kill only disposable test children. They use a simulated pad, not your NumberPad. A healthy guardian can restore the simulated pointer after driver loss, but losing the guardian itself must produce an unknown result. The separate [keeper tests](../tests/test_numberpad_draw_keeper.py) check that a standby process keeps input blocked after that loss. These tests do not run the GTK application or connect to its input devices.

## Check guardian loss on a virtual touchpad

You need `/dev/kvm` access, `bwrap`, `busybox`, `cpio`, a readable kernel image in `/boot` with matching modules, and an unpacked QEMU tree containing its libraries and firmware. Run:

```sh
python3 -B tests/draw_evdev_vm.py PATH_TO_QEMU_TREE
python3 -B tests/draw_evdev_vm.py PATH_TO_QEMU_TREE services
```

Expect `DUO-EVDEV-RESULT PASS 9` from the first command. The second copies the host's systemd into the guest, runs the guardian and keeper as [separate services](../tests/draw_services_guest.py) and ends with `PASS 20` after about a minute. Nothing is installed on the host. The [launcher](../tests/draw_evdev_vm.py) boots a temporary VM with no disk, network, display or host input. The [guest tests](../tests/draw_evdev_guest.py) create a virtual touchpad and refuse to run outside that VM. CI does not run these tests.

## Exercise the three-process runtime

On Linux with Python 3.11, `/proc` and PID file descriptor support, run:

```sh
cargo test --locked --offline --features desktop-alpha --bin duo-control-gui integrated_drawing_runtime -- --nocapture
```

The [supervisor](../tests/drawing_runtime.py) runs thirteen default scenarios and skips three [opt-in X11 tests](draw-rescue.md#run-the-isolated-x11-rescue-test). It launches a simulated guardian, its standby keeper, a Python driver and the Rust test client, then compares each of the 31 decoded strokes with its original path. Failure tests suspend or kill fixture processes, interrupt a queued lift, inject a lost report and exercise cleanup after an interrupted test. The supervisor adopts orphaned test children. It never opens the physical pad. The default run is headless; the X11 option also exercises a minimal GTK canvas and the actual Rust Drawing page. Expect 16 Python tests (three skipped by default) and one Rust wrapper test.

## Stream synthetic reports into GTK

With an isolated GTK Broadway display already running and `GDK_BACKEND=broadway` and `BROADWAY_DISPLAY` set for that fixture, run:

```sh
cargo test --locked --offline --features desktop-alpha --bin duo-control-gui live_workspace -- --ignored --nocapture
```

This opt-in test runs the five successful paths in the three-process harness. The Rust client processes reports on the GTK main loop, compares the blank, mid-stroke and final canvas pixels, then checks every completed point. Inspect the ten synthetic PNGs in the printed `target/live-drawing-<pid>/` directory. The page snapshots have transparent backgrounds; view them on a light background. The cancellation checks call the workspace handlers directly. They do not inject desktop keyboard input or measure latency on X11.

The runtime uses the same injected device and service as the [handoff unit tests](../tests/test_numberpad_draw_trial.py). The headless suite sends Escape through a [private terminal](draw-rescue.md) while both drawing processes are suspended. It verifies that the mock service stays stopped after release until the supervisor reaps both processes. Failed restarts and stale replies leave restoration unknown.

A [physical trial](draw-physical-trial.md) requires separate approval and the [single-owner recovery safeguards](architecture/decisions/0006-numberpad-draw.md). Verify device identity, calibration, suppression of pointer and numeric output, and independent restoration before relying on physical drawing. See the [acceptance criteria](prd/numberpad-draw.md) and [support matrix](support-matrix.md).
