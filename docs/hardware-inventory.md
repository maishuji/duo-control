# Phase 0 hardware inventory: GX650RX

Status: **unverified**, read-only inventory begun 2026-10-07 and updated 2026-10-09. The owner confirmed that this is the target machine. This record does not establish working brightness writes or model-wide support.

## Target configuration

| Item | Observed value | Read-only source |
| --- | --- | --- |
| Product / board | ROG Zephyrus Duo 16 GX650RX_GX650RX / GX650RX | DMI `product_name` and `board_name` (no serial number collected) |
| BIOS | GX650RX.319 | DMI `bios_version` |
| OS | Debian GNU/Linux 12 (bookworm) | `/etc/os-release` |
| Kernel | 6.14.0; installed `linux-image-6.14.0` package version 6.14.0-3 | `uname -r`; `dpkg-query` |
| ASUS tooling | `asusctl` 6.1.12 and `asusd` 6.1.12 from `/usr/local/bin`; `asusd.service` active, one daemon process | `command -v`, `asusctl --version`, `systemctl is-active`, `pgrep`; daemon version printed during a failed `asusd --version` probe |
| Desktop / session | KDE Plasma / X11 | Zed terminal environment variables `XDG_CURRENT_DESKTOP`, `XDG_SESSION_DESKTOP`, and `XDG_SESSION_TYPE` read on 2026-10-08; this records the current shell session only |

The target is **Debian 12**, not the Debian 13 assumed by the original plan. Treat Debian 12 on this exact configuration as the first development and hardware-validation target; Debian 13 packaging and compatibility remain separate gates. The running 6.14.0 kernel is not the Debian 12 `linux-image-amd64` meta-package's observed 6.1-series version, so do not infer behavior from the distribution name alone.

## Keyboard LED observations

| Attribute | Observed value | Source |
| --- | --- | --- |
| Candidate | `asus::kbd_backlight` under `/sys/class/leds/` | LED-class directory listing |
| Parent / driver | USB HID device; `/sys/bus/hid/drivers/asus` | LED symlink target and `device/driver` symlink |
| USB identity | Vendor/product `0b05:19b6`; interface class/subclass/protocol `03/01/01` (HID boot-keyboard interface) | Read-only attributes on the resolved HID and USB interface ancestors; no serial number read |
| `brightness` | `2` at time of read | LED-class attribute |
| `max_brightness` | `3` | LED-class attribute |
| `trigger` | `[none]` selected; other triggers listed | LED-class attribute |
| `brightness_hw_changed` | Not present in the listed attributes | LED-class directory listing |

Other LED-class entries include network, lock-key and storage LEDs; no second `kbd_backlight` candidate was observed. The observed range suggests native levels `0..=3`, but no writing or visible-level check has been performed. Do not hard-code this candidate or range for other machines.

A further read-only ancestry check on 2026-10-08 confirmed that the LED's resolved HID device is bound to the `asus` driver and belongs to USB vendor/product `0b05:19b6`. Its USB interface reports class/subclass/protocol `03/01/01`, consistent with a HID boot-keyboard interface. A udev property query restricted to non-serial fields returned USB topology properties (`ID_PATH` and `ID_PATH_TAG`) but no `ID_INPUT_KEYBOARD` property. The topology does not distinguish an internal device from an external ASUS keyboard. These observations strengthen the keyboard-interface evidence but do not establish a writer-safe allowlist.

A new read-only snapshot on 2026-10-09 found the USB parent descriptors `ASUSTeK Computer Inc.` / `N-KEY Device`, and the associated Linux input device is named `Asus Keyboard`. It appears on USB topology path `pci-0000:06:00.3-usb-0:3`; no serial number was read. The machine also has a separate Logitech `USB Receiver` (`046d:c548`) and a corresponding `Logitech USB Receiver` input device on a different USB controller/path. This distinguishes the observed ASUS device from that Logitech receiver, but does not prove that the ASUS `N-KEY Device` is physically built into the chassis rather than an external ASUS device.

Upstream Linux v6.14 source identifies USB product ID `0x19b6` as `USB_DEVICE_ID_ASUSTEK_ROG_NKEY_KEYBOARD2`. The `hid-asus` table applies ROG N-Key keyboard quirks to that ID, including HID keyboard-backlight support. Its probe code assigns the generic input name `Asus Keyboard` to ASUS non-touchpad devices; that name is not evidence of chassis location. These source mappings corroborate the device class and driver behavior, but do not map this USB ID to the GX650RX specifically or distinguish its built-in keyboard from an external ASUS device. The installed Debian kernel package source has not been compared byte-for-byte with upstream v6.14.

Relevant upstream sources: [Linux v6.14 `hid-ids.h`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-ids.h) and [`hid-asus.c`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-asus.c).

`asusd` was already running during the original inventory. Do not choose a production write route merely because sysfs appears writable to some caller. The follow-up read-only D-Bus inspection below adds evidence about the installed daemon, but does not establish a safe writer.

## ASUS daemon D-Bus inspection

Read-only inspection on 2026-10-08 confirmed this was the recorded GX650RX on Debian 12 with kernel 6.14.0 and BIOS GX650RX.319. The `xyz.ljones.Asusd` system-bus service was owned by the running `asusd` process. Its object tree exposed an `xyz.ljones.Aura` interface. `asusctl --version` reported v6.1.12. The earlier `asusd --version` probe printed v6.1.12 but then failed while opening `/etc/asusd/asusd.ron`; do not repeat it.

| Observation | Result | Limit |
| --- | --- | --- |
| Aura `Brightness` property | `2` | Read-only `Get`; no setter called. |
| Aura `SupportedBrightness` property | `0, 1, 2, 3` | Read-only `Get`; not proof that setting each level changes visible lighting. |
| Aura `DeviceType` / `LedMode` | `0` / `2` | Values recorded without assuming their meaning. |
| Introspection flags | `Brightness`, `LedMode`, and other properties are marked writable | Writable D-Bus properties are a capability, not an authorization or safety decision. No `Set` operation or other mutating method was called. |
| Current service name and owner | `xyz.ljones.Asusd`, owned by `asusd` | Confirmed by system-bus listing. The service is started as `/usr/bin/asusd`; `/usr/local/bin/asusd` has the same SHA-256, but is not the systemd `ExecStart`. |
| Sysfs brightness permissions | Mode `0666`; `/sys` mounted read-write; current user passes a permission-only write check | Observed with `ls -l`, `findmnt`, and `test -w`; no write was attempted. A process that can traverse the path can bypass an app-level helper under current permissions. |
| Installed D-Bus policy | `/etc/dbus-1/system.d/asusd.conf` allows default users to send to the service; `/usr/share/dbus-1/system.d/asusd.conf` also grants destination access to groups including `users` and `sudo` | The current account is in both groups. This is broad service access, not a property-specific brightness permission. No setter was called. |
| Package/source status | `dpkg-query` found no package owning `/usr/bin/asusd` | The local installation is not registered as a Debian package; do not infer package-managed upgrade or support behavior. |

The Aura brightness read matched the earlier sysfs snapshot's value of `2`, but those observations were not atomic and do not prove which component owns or applies state. The command-resolved and systemd daemon binaries have the same SHA-256. Upstream v6.1.12 source documents Aura `set_brightness` as calling the daemon's `KeyboardBacklight::set_brightness`, which writes through the kernel LED path; it does not validate this local binary beyond the version probes above.

The v6.1.12 daemon source also restores brightness during lifecycle handling. Its D-Bus policy grants broad access to the `xyz.ljones.Asusd` destination for configured users/groups, not just the brightness property. Upstream's v6.1.12 README labels Debian unsupported. These facts make the service a plausible way to avoid a competing sysfs writer, but its broad D-Bus surface, local configuration, Debian support status, and trigger behavior require an explicit security/compatibility decision before implementation. A helper also cannot enforce narrow access while the underlying sysfs brightness file remains mode `0666`; that would require a separately authorized system permission-policy change. Relevant pinned sources: [`Aura` D-Bus implementation](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/asusd/src/aura_laptop/trait_impls.rs), [`Aura` proxy contract](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/rog-dbus/src/zbus_aura.rs), [`D-Bus policy`](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/data/asusd.conf), [`systemd unit`](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/data/asusd.service), and [v6.1.12 project README](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/README.md).

## Evidence limits and next gates

- No brightness, trigger, D-Bus write, driver, permission, firmware, or display setting was changed. Hardware status remains **unverified**; the owner must observe actual keyboard response during a separately approved, reversible write trial after authorization and coexistence review.
- `asusctl --version` reported version 6.1.12 but also printed CLI help. `asusd --version` unexpectedly attempted to read `/etc/asusd/asusd.ron`, received permission denied, and panicked. Do not rerun that command as a version probe or infer daemon API compatibility from it.
- A previous Zed terminal snapshot resolved `/usr/bin/cargo` 1.65 and `/usr/bin/rustc` 1.63 because `~/.cargo/bin` was absent from `PATH`; this is not the project's supported build toolchain. The project now declares Rust 1.89 as its minimum and documents the validated development checks in the [project README](../README.md#development--testing). Software tests do not imply physical hardware acceptance.
- The target configuration, installed `asusd` version (6.1.12), current KDE/X11 session, product name (`Duo Control`), and Rust 1.89 minimum are recorded elsewhere in this inventory or the [project README](../README.md). The remaining Phase 2 question is whether the ASUS `N-KEY Device` is demonstrably the built-in keyboard; this read-only evidence does not resolve that. The owner-selected policy remains read-only: any future write-path investigation or hardware test requires a new explicit authorization decision. GUI acceptance and Debian 13 packaging remain separate validation gates.

See the [implementation plan](zephyrus-duo-plan.md) for the staged safety and acceptance gates. Fixture-based software inventory added after this hardware snapshot does not change the **unverified** support status.
