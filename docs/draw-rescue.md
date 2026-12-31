# Draw rescue console: Linux test candidate

Run from the repository root with Python 3:

```sh
python3 -B -m unittest discover -s tests -p test_numberpad_draw_rescue.py -v
```

The [console fixture](../tests/draw_rescue.py) models a **focused** terminal with a private pseudoterminal (PTY). It never reads the operator's keyboard, opens input devices, connects to X11 or KDE, or installs anything. It does not satisfy the [physical trial gates](draw-physical-trial.md).

## Connect the inherited pipe

Use `guard, abort = spawn_guardian(endpoint, link)` from the [process fixture](../tests/test_numberpad_draw_process.py). Enter `with rescue_console(abort) as (keys, child, saved):` for the protected interval. The guardian already inherited the read end. The helper inherits only the write end via `pass_fds` in addition to standard streams. The launcher closes its copy immediately; never duplicate it into GTK or the driver. Wait for context entry (raw mode ready) before relying on the channel.

`keys.write(b'\x1b')` needs no newline. Any ESC byte, including an arrow-key prefix or pasted ESC, causes a single Escape token. Other bytes are discarded, not logged. Closing `keys`, helper death or the absolute deadline (default 10 seconds) closes the writer without a token. EOF means `failure`, not normal completion. Either reason revokes Draw; the guardian still owns quarantine, lift/report recovery and refusal to rearm. Context exit also ends the channel.

The helper restores terminal attributes immediately without draining output. The parent backs it up on forced cleanup, with two-second readiness and reap limits. A disconnected PTY may reject restoration and is discarded. A frozen helper cannot enforce its own deadline; retain the independent guardian lease.

## KDE X11 limits and next experiment

Focus loss is not a disconnect. If GTK takes focus, the console may receive nothing. KDE, KWin, terminal bindings or another X client may intercept keys. The [KGlobalAccel inventory](hardware-inventory.md#kde-configured-shortcuts-versus-current-registrations) distinguishes configured bindings from runtime registrations; neither proves delivery. Do not reserve global Escape or replace an existing binding.

## Run the isolated X11 rescue test

From the repository root on Linux, use the desktop-alpha build dependencies, `/usr/bin/python3` with PyGObject and GTK 4 (including GdkX11), `xauth`, `xdotool`, `dbus-daemon` and Xvfb. The test uses `/usr/bin/Xvfb` or the existing private lab copy at `.private/owner-lab-tools/xvfb-root/usr/bin/Xvfb`. It does not install dependencies.

```sh
DUO_DRAW_X11_LAB=1 cargo test --locked --offline --features desktop-alpha --bin duo-control-gui integrated_drawing_runtime -- --nocapture
```

Expect 15 Python tests inside one Rust test. Without the flag, 12 run and three X11 tests are skipped. The private bus has no service activation directories.

### Minimal GTK fixture

The [fixture](../tests/draw_x11_rescue.py) starts a cookie-protected Xvfb and private session bus in a clean environment. It checks the server peer and confirms focus before mock acquisition. A minimal GTK 4 window contains a drawing area and an **Exit drawing (Esc)** button. A second window only simulates focus theft. No observer reads desktop keys. The Rust client in this test is headless; this is not the complete Rust Drawing page.

The GTK main loop sends a monotonic timestamp every 40 ms on the private pipe. The guardian rejects a pulse aged 200 ms or more, even if it just arrived. It checks queued cancellation before processing driver messages. Invalid data, a backlog that cannot be drained within the bound, or pipe closure stops the session. These are fixture deadlines, not guarantees about desktop latency.

| Fault during a held stroke | Required result |
| --- | --- |
| Escape | Cancel through the window’s own key handler. |
| Focus moves away and back | Cancel without automatic reactivation. |
| GTK process killed or Xvfb stopped | Treat channel loss as a failure. |
| Local shortcut consumes Escape | Prove drawing is still active with the drawing area focused. Tab then Space must activate the exit button. |
| GTK process suspended | Stop on pulse expiry even with a responsive driver. |

Except for the suspended GTK case, the driver and Rust client are both stopped during injection. All six cases require quarantine before the original driver grant expires. A complete lift and report allow release, never automatic reactivation.

A live pulse does not prove that Escape will arrive. The interception test uses a GTK capture controller, not a KDE binding. This single-screen fixture tests neither KWin nor device restoration. No global Escape reservation or keyboard grab is authorized.

### Rust Drawing workspace

The second X11 test mounts the [actual Drawing page](../src/gui_drawing.rs) in a standalone window. The [Rust test client](../src/gui_drawing/live.rs) drives the heartbeat from the GTK thread. The supervisor confirms focus and guardian readiness before mock acquisition, then sends one finished stroke and starts a second.

Each run interrupts the second stroke differently: Escape, keyboard activation of **Cancel stream**, focus loss, or suspension of the Rust process. For keyboard activation, two Tab presses move from Cancel past Next character to Square guide; two Shift+Tab presses return to Cancel and Space activates it. The guardian must enter quarantine because of the expected rescue signal before the driver grant expires. A later signal after driver disconnection does not count.

A third X11 test draws 十, presses `Ctrl+Enter` and draws 口 in the same window, process and stream. Escape then ends drawing. Rust checks every point of both characters, using Undo to bring 十 back.

After cancellation or resumption, Rust compares the finished stroke with its saved coordinates, checks that the partial stroke is gone and verifies Undo and Clear are enabled. The mock pad still requires a lift and report before release. This is not a test of the installed application shell, KDE, or physical input.
