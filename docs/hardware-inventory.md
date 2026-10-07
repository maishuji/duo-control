# Phase 0 hardware inventory: GX650RX

Status: **unverified**, read-only snapshot on 2026-10-07. The owner confirmed that this is the target machine. This record does not establish working brightness writes or model-wide support.

## Target configuration

| Item | Observed value | Read-only source |
| --- | --- | --- |
| Product / board | ROG Zephyrus Duo 16 GX650RX_GX650RX / GX650RX | DMI `product_name` and `board_name` (no serial number collected) |
| BIOS | GX650RX.319 | DMI `bios_version` |
| OS | Debian GNU/Linux 12 (bookworm) | `/etc/os-release` |
| Kernel | 6.14.0; installed `linux-image-6.14.0` package version 6.14.0-3 | `uname -r`; `dpkg-query` |
| ASUS tooling | `asusctl` 6.1.12 and `asusd` 6.1.12 from `/usr/local/bin`; `asusd.service` active, one daemon process | `command -v`, `asusctl --version`, `systemctl is-active`, `pgrep`; daemon version printed during a failed `asusd --version` probe |
| Desktop / session | Not yet verified | No reliable session evidence collected |

The target is **Debian 12**, not the Debian 13 assumed by the original plan. Treat Debian 12 on this exact configuration as the first development and hardware-validation target; Debian 13 packaging and compatibility remain separate gates. The running 6.14.0 kernel is not the Debian 12 `linux-image-amd64` meta-package's observed 6.1-series version, so do not infer behavior from the distribution name alone.

## Keyboard LED observations

| Attribute | Observed value | Source |
| --- | --- | --- |
| Candidate | `asus::kbd_backlight` under `/sys/class/leds/` | LED-class directory listing |
| Parent / driver | USB HID device; `/sys/bus/hid/drivers/asus` | LED symlink target and `device/driver` symlink |
| `brightness` | `2` at time of read | LED-class attribute |
| `max_brightness` | `3` | LED-class attribute |
| `trigger` | `[none]` selected; other triggers listed | LED-class attribute |
| `brightness_hw_changed` | Not present in the listed attributes | LED-class directory listing |

Other LED-class entries include network, lock-key and storage LEDs; no second `kbd_backlight` candidate was observed. The observed range suggests native levels `0..=3`, but no writing or visible-level check has been performed. Do not hard-code this candidate or range for other machines.

`asusd` is already running, so the production write route must not be chosen merely because sysfs appears writable to some caller. Investigate the **installed** daemon's read-only D-Bus API and ownership/coexistence before choosing between its existing service and a narrow helper. No D-Bus methods were invoked in this inventory.

## Evidence limits and next gates

- No brightness, trigger, D-Bus write, driver, permission, firmware, or display setting was changed. Hardware status remains **unverified**; the owner must observe actual keyboard response during a separately approved, reversible write trial after authorization and coexistence review.
- `asusctl --version` reported version 6.1.12 but also printed CLI help. `asusd --version` unexpectedly attempted to read `/etc/asusd/asusd.ron`, received permission denied, and panicked. Do not rerun that command as a version probe or infer daemon API compatibility from it.
- At the time of this inventory, Zed resolved `/usr/bin/cargo` 1.65 and `/usr/bin/rustc` 1.63 because `~/.cargo/bin` was absent from its `PATH`. With the owner's rustup stable toolchain (Cargo/Rust 1.99) first on a temporary `PATH`, the then-current brightness-range slice passed four tests. This is a dated snapshot, not the current test count; see the [project README](../README.md#development--testing) for development checks. A tested minimum Rust version remains to be established. No physical hardware acceptance is implied by the tests.
- Still to confirm: desktop/session, installed daemon API and permissions without activating a service, first-release naming and whether to retire the practice `lsblk` command, and the owner-approved write-test procedure. Debian 13 compatibility and packaging require their own validation.

See the [implementation plan](zephyrus-duo-plan.md) for the staged safety and acceptance gates. Fixture-based software inventory added after this hardware snapshot does not change the **unverified** support status.
