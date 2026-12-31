# Duo Control

Duo Control is an independent Linux utility for ASUS dual-screen laptops. Use the command line to inspect hardware or the desktop alpha to adjust the keyboard, lower display, touchscreen and NumberPad.

## Getting Started

**Start with the read-only CLI.** With Rust 1.89 or newer and Cargo installed, run these commands from the repository root:

```sh
cargo run --locked --bin duo-control -- --help
cargo run --locked --bin duo-control -- devices
```

`devices` lists keyboard LED candidates. An empty list means no matching interface was found, not that the laptop lacks a backlight. The CLI does not require GTK or administrator privileges.

For the desktop app, see [Installation](#installation). The alpha targets the **ROG Zephyrus Duo 16 GX650RX on Debian 12 with KDE Plasma and X11**. It is not a stable release. Other models and Wayland are not validated.

## Overview

Choose a build based on the changes you want to allow. The default CLI and the desktop app have different capabilities.

| Command | What it does | Possible changes |
| --- | --- | --- |
| `cargo run --locked --bin duo-control -- status` | Inspect keyboard brightness | None |
| `make gui` or the GUI Debian package | Inspect hardware and driver status | No hardware changes |
| `make gui-keyboard` | Test keyboard brightness through `asusd` | Each change requires confirmation and **Apply brightness** |
| `make gui-timed` | Test the lower display | Three-second off trial with a restoration attempt; no persistent toggle |
| `make run` or `make install` | Run or install the full desktop alpha | All desktop controls, including ScreenPad brightness, touch routing and a system Num Lock fallback |

The default CLI and inspection GUI can read a compatible NumberPad service without requesting a mode change. Building or installing the alpha does not itself change hardware settings.

## Installation

### Desktop alpha

On Debian 12, install Rust 1.89 or newer, GNU Make, a C build toolchain, `pkg-config`, `libgtk-4-dev` and `libadwaita-1-dev`. Run as your normal desktop user, **without `sudo`**:

```sh
make install
```

Open **Duo Control (Alpha)** from the application menu or launch `~/.local/bin/duo-control-alpha`. To try it from the checkout instead, run `make run`.

Close the app and repeat `make install` to update. `make uninstall` removes the alpha executable, desktop entry and icon. It keeps preferences in `$XDG_CONFIG_HOME/duo-control/preferences.json` (normally `~/.config/duo-control/preferences.json`). Uninstalling does not undo desktop or hardware changes.

The installer does not install drivers, start services or grant permissions. Each control depends on the corresponding interface:

| Control | Runtime requirement |
| --- | --- |
| Keyboard backlight | Compatible `asusd` service and a recognized keyboard LED |
| Lower display power | KDE `kscreen-doctor` and a supported panel layout |
| Lower display brightness | ASUS ScreenPad backlight interface and existing, narrowly scoped non-interactive write permission |
| Touch destination | X11, `xinput`, `xrandr`, `timeout` and the recognized ELAN finger touchscreen |
| NumberPad | Compatible control service or a supported X11 driver configured to follow Num Lock |

If a control is unavailable, inspect its diagnostics first. Do not run the GUI as root or grant unrestricted passwordless access to system commands.

### Debian development packages

The [GUI packaging guide](docs/gui-debian-package.md) covers a separate development package, not the desktop alpha. For the default CLI package, see [CLI packaging](docs/cli-packaging.md).

## Usage

### Inspect hardware

Run `cargo run --locked --bin duo-control --` followed by one of these commands. Add `--json` for machine-readable output.

| Command | Result |
| --- | --- |
| `devices` | Keyboard LED candidates and driver evidence |
| `status` | Observed keyboard brightness and trigger state |
| `displays` | KScreen output inventory, when available |
| `touchpads` | Touchpad metadata, not touch events |

For example, `cargo run --locked --bin duo-control -- displays --json` reports the current layout without changing it.

### Use the desktop alpha

- **Keyboard:** Choose a level from 0 to 3. The switch restores the last observed nonzero level. Both brightness sliders apply changes after a short pause, including changes made with the mouse wheel. There is no Apply button.
- **Lower screen:** Confirm the target before turning it off. **Turn off** leaves it disabled until you turn it back on. The separate three-second action attempts automatic restoration. If the panel stays dark, use KDE **System Settings → Display Configuration** to re-enable it from the upper display.
- **Touch destination:** Choose an active display and select **Try mapping**. Check finger positioning, then choose **Keep** or **Revert**. After 15 seconds without confirmation the worker attempts to restore the previous mapping. Keep a mouse available: if verification fails, reopen the chooser and check the mapping before retrying. Changes apply to the current X11 session, not the stylus or touchpad.
- **NumberPad:** If the dedicated service is unavailable, the legacy X11 backend requires you to select **Also change system Num Lock** for each request. This affects external keyboards too. Check numeric input rather than relying on illumination. The light may stay off until the first touch.
- **[Drawing](docs/draw-canvas-prototype.md) (local checkout only):** Run `make run`, open **Drawing** and select **Start drawing**. Drag inside the frame and press `Esc` to stop. This simulation is not installed and does not switch the physical NumberPad or save ink.
- **Settings:** Select the theme, text size, keyboard focus outline, startup page and window-size behavior. Preferences are saved on normal close.

If a change is not confirmed, inspect the actual device state before repeating it. See [hardware evidence and known limits](docs/README.md#hardware-and-recovery).

**[ScreenPad shortcuts (Alpha 2 preview)](docs/prd/desktop-alpha-2.md):** On KDE Plasma X11, check `~/.local/bin/duo-control-alpha --screenpad-brightness --help` before assigning keys. This prints usage without device access. The `up` and `down` commands request brightness changes without opening the GUI. Installation does not change KDE shortcuts.

## Development / Testing

```sh
cargo test --locked
make test
make gui-smoke
```

The first command runs the default Rust suite. `make test` runs unit and integration tests with the `desktop-alpha` feature. `make test-install` checks installation, upgrade and removal in a temporary directory using `desktop-file-validate` from `desktop-file-utils`. `make gui-smoke` requires X11 and accessibility dependencies; it uses [isolated fixtures](docs/gui-smoke-tests.md), not live hardware acceptance tests.

Use `make help` for everyday targets. See the [documentation index](docs/README.md) for architecture decisions, integration tests and historical investigations.

## Contributing

Include the laptop model, distribution, kernel, session type, build command, expected behavior and observed result. Remove serial numbers, UUIDs, personal paths and private logs. For hardware changes, include a fixture-based regression test, failure behavior and a recovery plan. Do not assume observations from one laptop apply to a whole model family.

## License

Duo Control uses the [MIT License](LICENSE), retaining the original template notice. The [NumberPad configuration module](integrations/numberpad/configuration.py) and derived upstream driver definitions are separately licensed under [GPL-2.0-only](integrations/numberpad/COPYING). See [source provenance and redistribution boundaries](docs/numberpad-source-adoption.md).
