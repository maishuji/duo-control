# Phase 0 hardware inventory: GX650RX

Status: **partial; evidence is surface-specific**, inventory begun 2026-10-07 and updated 2026-10-12. The owner confirmed that this is the target machine. The record documents narrowly tested keyboard-brightness and X11 display-output operations, including one corrected Duo Control timed restore, not model-wide or Wayland support.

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

Other LED-class entries include network, lock-key and storage LEDs; no second `kbd_backlight` candidate was observed. The observed range is `0..=3`. A separately authorized bounded `asusctl` brightness probe is recorded below and confirmed visible dimming on the owner's keyboard. Do not hard-code this candidate or range for other machines.

A further read-only ancestry check on 2026-10-08 confirmed that the LED's resolved HID device is bound to the `asus` driver and belongs to USB vendor/product `0b05:19b6`. Its USB interface reports class/subclass/protocol `03/01/01`, consistent with a HID boot-keyboard interface. A udev property query restricted to non-serial fields returned USB topology properties (`ID_PATH` and `ID_PATH_TAG`) but no `ID_INPUT_KEYBOARD` property. The topology does not distinguish an internal device from an external ASUS keyboard. These observations strengthen the keyboard-interface evidence but do not establish a writer-safe allowlist.

A new read-only snapshot on 2026-10-09 found the USB parent descriptors `ASUSTeK Computer Inc.` / `N-KEY Device`, and the associated Linux input device is named `Asus Keyboard`. It appears on USB topology path `pci-0000:06:00.3-usb-0:3`; no serial number was read. The machine also has a separate Logitech `USB Receiver` (`046d:c548`) and a corresponding `Logitech USB Receiver` input device on a different USB controller/path. The owner confirms that no external keyboard is connected; the only USB peripherals are a USB-C headset and a wireless optical mouse. This rules out an intentionally connected external keyboard according to the owner's current setup and, together with the hardwired-port metadata and ASUS N-Key identity, makes the built-in keyboard the strong working identification for a separately approved, bounded test. It is still owner-reported context rather than an authoritative platform mapping and does not establish a production writer-safe allowlist.

Upstream Linux v6.14 source identifies USB product ID `0x19b6` as `USB_DEVICE_ID_ASUSTEK_ROG_NKEY_KEYBOARD2`. The `hid-asus` table applies ROG N-Key keyboard quirks to that ID, including HID keyboard-backlight support. Its probe code assigns the generic input name `Asus Keyboard` to ASUS non-touchpad devices; that name is not evidence of chassis location. These source mappings corroborate the device class and driver behavior, but do not map this USB ID to the GX650RX specifically or distinguish its built-in keyboard from an external ASUS device. The installed Debian kernel package source has not been compared byte-for-byte with upstream v6.14.

A targeted port-metadata check on 2026-10-11 found `/sys/bus/usb/devices/1-3/removable` = `fixed`; the corresponding hub port `/sys/bus/usb/devices/1-0:1.0/usb1-port3/connect_type` = `hardwired`, with firmware location `0x80000003`. The device parent remains `ASUSTeK Computer Inc.` / `N-KEY Device` at the same topology path. Linux v6.14's [USB sysfs ABI](https://github.com/torvalds/linux/blob/v6.14/Documentation/ABI/testing/sysfs-bus-usb) describes `connect_type` as ACPI-provided port connection classification (`hotplug`, `hardwired`, `not used`, or `unknown`) and `location` as a raw firmware-provided physical-location value used for mapping logical ports to physical connectors. Thus `hardwired` is evidence that firmware classifies this port as non-hotpluggable, and `fixed` is consistent with a fixed/non-removable USB connection; neither attribute identifies the attached device as the laptop's built-in keyboard. The location is not decoded here, and no chassis-level mapping was established. Combined with the owner's report that no external keyboard is connected (only a USB-C headset and wireless optical mouse), these clues make the built-in keyboard the strong working identification for a separately approved, bounded brightness test. They remain insufficient on their own to establish an authoritative mapping or a production writer-safe allowlist.

Relevant upstream sources: [Linux v6.14 `hid-ids.h`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-ids.h), [`hid-asus.c`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-asus.c), and [USB sysfs ABI](https://github.com/torvalds/linux/blob/v6.14/Documentation/ABI/testing/sysfs-bus-usb).

### Authorized bounded keyboard-brightness probe

After the owner confirmed no external keyboard was connected, and explicitly approved the specific test, `asusctl -k low` was run through the installed ASUS control interface (v6.1.12). On the first attempt the visual effect was uncertain; following a second specifically approved attempt, the owner confirmed that keyboard brightness decreased at `low`. The original setting was restored with `asusctl -k med`; a subsequent read showed `brightness=2` and `trigger=[none]`. The trigger was not changed. This confirms visible brightness control on the owner's GX650RX configuration through the installed ASUS control path, and the owner-reported absence of an external keyboard ties the effect to the built-in keyboard with high confidence. It does not validate every brightness level, hotkey/daemon coexistence over time, another model, or a Duo Control production writer. Status: **Hardware-validated**, narrowly for this observed brightness decrease and restoration on this exact unit.

### Approved Duo Control adapter trial

On 2026-10-11, the owner separately approved a bounded Duo Control adapter trial after software gates. Read-only preflight confirmed the GX650RX identity, one `asus::kbd_backlight` candidate, USB `0b05:19b6`, HID `asus` driver, brightness `2/3`, and trigger `[none]`; `asusd` was active. Using the non-default `experimental-writes` build and explicit `--experimental-write` flag, Duo Control requested level `1`. Its JSON reported requested and observed level `1`, and sysfs readback showed `1` with trigger still `[none]`. At the owner's request, level `2` was restored before repeating the `2 -> 1` transition; the owner then confirmed visibly lower keyboard-backlight brightness. Duo Control restored level `2`; the final readback showed `2/3` and trigger `[none]`. No direct sysfs setter, trigger change, daemon restart, or permission change was used. This validates only the tested level-1 decrease and restoration through the recorded Duo Control code on this exact machine. A later report that the NumberPad appeared activated was corrected by the owner: this was a mistaken observation, and no NumberPad-specific command was issued during the trial. The NumberPad state before and after the trial was not verified as part of this test. On closer inspection, the owner noticed no visible change on the Duo secondary screen during this keyboard-brightness trial and noted that a future test would need a more clearly visible change than a small brightness adjustment. No Duo Control display operation was tested in this keyboard trial; RGB effects have not been reported. A later, separately authorized display-watchdog trial is recorded below and does not broaden the keyboard result. This 2026-10-11 CLI trial did not test other levels, hotkeys, lifecycle/coexistence, suspend/resume, or release readiness; a later GUI report covers visible levels `0..=3` only. The code revision under test was `a185412`.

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

## Duo secondary display

On 2026-10-11, after the owner explicitly authorized a brief X11 test, read-only preflight identified the current session as X11 on `:0`: `eDP` was primary at 3840×2400@120 at position `0,0`, and the only connected secondary output, `DisplayPort-0`, was 3840×1100@60.02 at `0,2400` (KScreen output 83; DRM `card0-DP-1` connected). The first test disabled only `DisplayPort-0` with XRandR, waited three seconds, then restored `eDP` and `DisplayPort-0` to their recorded modes, positions, and primary designation. The owner initially missed the change and requested one repeat; after the repeat, the owner confirmed that the lower Duo screen went dark for three seconds and came back. Final `xrandr` and `kscreen-doctor` readbacks confirmed both outputs enabled at the original modes and geometry.

After a separate explicit authorization, a KScreen CLI test disabled `DisplayPort-0`, waited three seconds, then restored its discovered mode (`3840×1100@60.02`), position (`0,2400`), and enabled state in one configuration command. The owner confirmed that the lower screen went dark for three seconds and returned. A final KScreen JSON read and `xrandr --query` both reported `eDP` still primary and `DisplayPort-0` enabled at the original mode and position. An intermediate KScreen command log showed the disabled output with priority `0`; the subsequent final readbacks showed priority `2` and the original geometry. The numeric output and mode identifiers were discovered for this session and are not stable identifiers.

These owner-observed tests confirm that `DisplayPort-0` drives the lower Duo screen on this exact X11 session and that both tested XRandR and manual KScreen off/restore sequences returned to the prior layout.

### Approved Duo Control display-watchdog trial

On 2026-10-12, the owner explicitly approved one three-second trial of the feature-gated `display-disable` command. Read-only preflight confirmed `DisplayPort-0` connected, enabled, non-primary, in session-specific mode `103` at `0,2400`, with `eDP` primary. The first attempt disabled the lower output, but the watchdog refused restoration because KScreen reported the disabled output with no current mode and position `0,0`; the saved mode and position were immediately reapplied manually and final readback confirmed the original layout. No automatic retry was made.

The implementation was then corrected to accept KScreen's cleared target state only while the connector remains connected and all non-target outputs still match the pre-disable snapshot. It reapplies the saved mode and position and verifies final readback. Fake-backed tests passed before a separately approved retry. In that retry, the owner saw the lower panel return after three seconds, the command completed successfully, and final KScreen inventory reported `DisplayPort-0` enabled in mode `103` at `0,2400` with `eDP` still primary.

This validates only the corrected bounded Duo Control operation on this exact GX650RX X11 session. It does not validate Wayland, another layout or model, repeated/lifecycle operation, package enablement, raw EDID mapping, or absence of every possible side effect. Keyboard, RGB, and NumberPad behavior were not part of this display acceptance.

### Owner-observed GTK timed-off trial (2026-10-17)

After authorizing an experimental GUI three-second trial, the owner confirmed the lower screen went dark and returned after about three seconds. The trial used the `duo-control-gui` binary built from `944e1aa` with `gui,experimental-display-writes` under KDE/X11. Before launch, read-only `duo-control displays --json` recorded `DisplayPort-0` connected, enabled, non-primary, at 3840×1100 mode `103` and position `0,2400`; `eDP` was connected, enabled, primary, at 3840×2400 mode `90` and position `0,0`. The GUI process exited normally; it printed only an existing GTK configuration warning, not a watchdog success or error message. Five seconds after GUI exit, the complete parsed KScreen JSON inventory matched the pre-trial snapshot and no GUI process remained. The owner then confirmed the visible three-second off/return. The final snapshot and observation establish this narrow result, not the sequence of internal watchdog events, crash/session-loss recovery, persistence, a physical-brightness writer, other layouts/models, or release readiness. No `asus_screenpad` write was made.

### Read-only lower-panel brightness backend check (2026-10-17)

`/sys/class/backlight/asus_screenpad` again reported requested/actual `92/235`, with root-owned mode `0644` for `brightness`; this is a candidate, not visible mapping evidence. `brightnessctl` is not installed. KDE PowerDevil exposes `org.kde.Solid.PowerManagement.Actions.BrightnessControl` on the user bus with global `brightness`, `brightnessMax`, `brightnessSteps`, and setter methods, but no per-output selection in the inspected signature. Read-only calls returned `12`, `255`, and `20` respectively; the first two match the `amdgpu_bl0` backlight underneath the primary eDP connector, not the ScreenPad candidate. The KDE interface is therefore not an established lower-panel writer. No setters were invoked, permissions changed, or packages installed.

### Owner-observed ScreenPad backlight trial (2026-10-17)

The owner separately approved a single, attended `asus_screenpad` native brightness increase from a freshly rechecked requested/actual `92/92` to `160/235` for three seconds, followed by restoration to `92`. An ignored one-off Python script was fake-tested (five unprivileged cases, including parent death after arming and a second termination signal during recovery), then copied to a root-owned, mode-`0500` file in a mode-`0700` temporary `/run` directory; the owner reported the staged SHA-256 matched the reviewed script. The script ran under isolated Python via `sudo`, with exact GX650RX DMI/sysfs-path and native-level preflights. Its detached worker reported `CHANGED 160 160`, `RESTORED 92 92`, and `TRIAL COMPLETE`; the owner then read `asus_screenpad` requested/actual `92/92` and primary-panel `amdgpu_bl0` requested/actual `12/12`. An independent read-only check confirmed these values and found no trial worker. The owner **saw the lower screen brighten temporarily**; the main-panel requested/actual readback remained `12/12`. This supports the ScreenPad backlight path for the tested increase/restoration on this exact unit; it does not validate all native levels, a safe non-black minimum, concurrent writers, suspend/crash recovery, or a normal-user GUI setter. No permission or system policy was changed. The root-owned temporary `/run` copy must be removed after the owner confirms cleanup.

Read-only introspection of systemd 252's active X11 logind session (`seat0`) showed `org.freedesktop.login1.Session.SetBrightness(ssu)` (two strings and an unsigned value). This is a candidate system-bus route for per-device control, not proof of its argument semantics, authorization for this user, or behavior on `asus_screenpad`; none of those has been tested. Investigate it with fake/disposable-bus tests and a *separately authorized* bounded live trial before selecting it over a narrowly scoped helper; the earlier root-only trial is not approval to invoke this setter.

## J9 surface/session inventory refresh (2026-11-18)

**Read-only inventory, not action admission.** J9's original gate is confirmed
surface identity/current routing on GX650RX, with API, saved-state and return
boundaries documented for each targeted session, without requiring a write.
J10's independently authenticated host owner and working routing setters are
separate requirements. Neither is inferred from this inventory.

### Current topology and physical-device provenance

Fresh DMI reads identify `ASUSTeK COMPUTER INC.`, product
`ROG Zephyrus Duo 16 GX650RX_GX650RX`, board `GX650RX`. Bounded read-only
KScreen JSON and XRandR properties agree on **three**, not two, connected
outputs in a `5760 × 3500` framebuffer:

| Output | Current position | Current mode | Identity evidence / physical interpretation |
|---|---|---|---|
| `eDP` | `(1920,0)` | `3840 × 2400`, approximately 120 Hz, primary in XRandR | XRandR EDID digest equals DRM `card0-eDP-1`; historical owner-confirmed upper built-in panel |
| `DisplayPort-0` | `(1920,2400)` | `3840 × 1100`, approximately 60.02 Hz | XRandR EDID digest equals DRM `card0-DP-1`; historical owner-confirmed lower built-in panel |
| `HDMI-1-0` | `(0,0)` | `1920 × 1080`, 60 Hz | Distinct XRandR EDID; its physical screen/location has not been owner-confirmed in this refresh |

All three KScreen records report scale `1`, rotation `1`. The queried JSON
`primary` key was absent, so primary is attributed to XRandR, not guessed from
KScreen. No off/on, remapping, brightness or shortcut action was invoked.

EDID SHA256 identifiers (raw serial fields are not published):

- `eDP`: `a26a5e332b15ec3e8ed61d3143a71c5c2814a1d619183e91d791b30e17f96b1e`
- `DisplayPort-0`: `3ed963d20c5b087016f3fa184e5b70da2d92f854fbca0d2056f4d77e1449129f`
- `HDMI-1-0`: `07f41c3bffc2984b8588b3e0171facef86e2db12cf3cda37972b72cc7f0f428e`

These identify observed bytes, not authenticated physical panels or guaranteed
persistent identities. DRM card numbers, output names and XInput/event IDs can
change. The built-in DRM paths currently descend from PCI `0000:06:00.0`.
The XRandR HDMI output was not joined to a DRM sysfs connector in this check;
no cross-backend identity is claimed for it.

| Input surface | Non-ephemeral candidate metadata | Current read-only distinction |
|---|---|---|
| Lower finger touch | I²C `ELAN9009:00`, HID `04f3:2a5a`, exact input name `ELAN9009:00 04F3:2A5A`; parent under `AMDI0010:01/i2c-1` | XInput 20 / event12 at capture; physical input metadata only, no event node opened |
| Stylus | Same ELAN HID parent, separate `Stylus` input | XInput 21 / event15; identity matrices, no hover/contact/click acceptance |
| Physical NumberPad touchpad | I²C `ASUE140F:00`, HID `04f3:31f7`, parent under `AMDI0010:00/i2c-0` | Touchpad XInput 18 / event5; tapping readback `1`; distinct Mouse/Keyboard inputs share the HID parent |
| Driver-created NumberPad | Virtual sysfs parent, input VID:PID `0000:0000` | Pointer/keyboard XInput 25/26 share event31; not a second physical touchpad or proof of current activation |

Other ELAN inputs labelled `UNKNOWN` were observed under the same HID parent;
they are not silently selected as finger/stylus devices. Neither I²C naming nor
VID:PID alone proves uniqueness across replacement or authorizes a setter.

The finger Coordinate Transformation Matrix is identity. Its current libinput
Calibration Matrix readback is:

```text
0.666667  0         0.333333
0         0.685714  0
0         0         1
```

The default calibration and both stylus matrices are identity. Numerically the
finger calibration is consistent, within printed rounding, with the upper
built-in rectangle in the new framebuffer: width `3840/5760`, X offset
`1920/5760`, height `2400/3500`. This is **inference from readback**, not a fresh
physical routing observation, causal attribution or a proposed setter. The
owner's earlier lower-to-upper centre/top-corner confirmations apply to the
recorded earlier layout, not automatically to this changed three-output layout.
The fixed `~/.cache/duo-touch-state` currently contains `top`; it remains saved
script intent, not readback or an acknowledgement. Its earlier `bottom` value
is historical, not the current value.

Read-only brightness metadata is now ScreenPad requested/actual `11/11`, max
`235`, and eDP `12/12`, max `255`. The earlier approved `92→160→92` trial is
historical evidence for the named path only; these fresh values do not establish
who changed them or a safe new brightness range.

### KDE configured shortcuts versus current registrations

On installed KGlobalAccel **5.103.0-1**, all three previously identified script
configuration groups now match registered component IDs exactly. Two reference
`change_brightness_backlight_screenplus`; one references
`toggle_touch_and_pen_map_screen`. Each has a non-`none` current `_launch`
assignment on disk, one action returned by `allActionsForComponent`, one action
with shortcut keys, and component `isActive=true`. PowerDevil is a positive
control: ten actions, nine with shortcut keys, active. Actual private bindings,
component paths and command arguments are deliberately not published. The
shortcut config was byte-identical before/after the investigation.

The queries used `busctl --user --auto-start=no --timeout=3 --json=short` and
only introspection, `allMainComponents`, `allActionsForComponent`, lookup-only
`getComponent`, `shortcutKeys` and component `isActive`. One-element component
arguments and full four-string descriptors produced equal action lists. No
registration, activation, shortcut press, settings reload or script execution
was performed. The earlier empty-list result **does not reproduce**. No captured
historical state establishes its cause, so it is not described as fixed or
attributed to a particular login, daemon restart or parser error.

The [matching-version source](https://sources.debian.org/src/kglobalaccel/5.103.0-1/src/runtime/)
clarifies the interpretation: `allMainComponents` enumerates registry components;
`allActionsForComponent` skips fresh/intermediate shortcuts, not simply all
inactive ones. `Component::isActive` checks whether a shortcut is present.
Settings loading reconstructs components and action entries; `.desktop` service
actions have a separate presence path. Thus a file group, enumerated component,
action list, active registration and successful script invocation are different
evidence. Source archives were SHA256-checked against APT source metadata before
private extraction; the unavailable maintainer public key prevented independent
signature verification. No package was installed or source executed.

### Session, persistence and return evidence classification

| Scope | API and saved-state inventory | Return/recovery evidence and limits |
|---|---|---|
| Current KDE/X11 | Active local logind session on seat0; XInput exposes both finger matrices; KScreen/XRandR expose geometry. Shortcut assignments persist in a config file and current registrations exist. | No host routing writes in this refresh. XInput properties are current server/device state, not a reboot-persistent profile. A safe future return needs both matrices and fresh device/layout/session evidence; saved labels or the script cache cannot authorize it. |
| Existing scripts | Static touch script resets calibration, maps an output, applies fixed Y ratios, ignores setter failures and saves intent; may start finite detached device watchers. Brightness script writes through `sudo tee`. | No durable acknowledged snapshot or independently authenticated recovery endpoint. A watcher that maps a late device is not a restoration owner. Neither script was run or edited. |
| Historical target trials | Earlier owner-confirmed X11 panel off/return and root-only brightness return are recorded above. | Exact past operations only, not routing restoration or current three-output recovery acceptance. |
| Disposable X11 lab | Real virtual-property writes/readbacks and the original Rust evidence owner; independent live guardian endpoint survives subordinate supervisor loss. | [28-scenario evidence](x11-session-observation.md#live-guardian-recovery-after-subordinate-supervisor-loss-2026-11-15), including refusals; guardian loss is not recovered. Synthetic property/identity, not host ELAN authority or persistent restart adoption. |
| KDE Wayland | Not the current session; installed KWin Wayland is not API evidence. No verified touchscreen-output action/return contract. | Unavailable for this project's routing backend. No session switch, Wayland trial or support claim; dedicated future scope remains separate. |
| Stylus / relative mode | Stylus identity/readbacks inventoried separately; absolute matrices do not implement relative navigation. | Neither has physical behavioral acceptance. No pen tests or relative-mode support inferred from finger observations. |

Configured persistence is established only as file contents plus this session's
registration. Survival across a fresh login/reboot and successful invocation
have not been tested; neither service nor session was restarted to investigate.
The [trusted launch proposal](x11-session-observation.md#attested-launch-experiment-preparation-2026-11-15)
is a J10 action-admission dependency, not a prerequisite for recording J9's
read-only inventory or a reason to install a broker during inventory.

### Exact remaining J9 gate

J9 remains **75%, not 100%**: the original requirement to confirm the **current**
surfaces/routing on the target is not met for this changed topology. Readbacks
and historical confirmation cannot establish the physical identity/location of
the newly observed HDMI surface or the finger's current physical destination.
The initial two-connected-output routing planner would also refuse this third
connected output; do not disconnect it, run a shortcut or change matrices merely
to obtain a passing inventory.

The smallest owner action is an observation only, with no setting change:
identify which physical screen is `HDMI-1-0`, and report where ordinary touches
at the lower built-in panel's centre, top-left and top-right land in the current
three-screen layout. No event recorder, stylus trial, shortcut activation,
calibration, logout or broker deployment is requested. If the layout changes
before that observation, pair it with a fresh read-only inventory. This can
close the current-routing inventory evidence gap; it cannot close J10's safe
write/recovery gate. Historical shortcut emptiness remains unexplained rather
than becoming a new reason to mutate the desktop.

## Touchpad NumberPad investigation

The touchpad was identified in the read-only inventory as `ASUE140F:00 04F3:31F7`, connected over I²C-HID and classified by udev as a touchpad. No input device has been verified as an operational NumberPad during this investigation. The initial inventory did not identify a Linux NumberPad control; a later regression check found an installed, failed NumberPad service, described below. ASUS's [GX650RX support page](https://www.asus.com/es/supportonly/gx650rx/helpdesk_download/) lists an ASUS NumberPad Driver under Pointing Device for Windows 11 64-bit, including version V17.0.0.27 dated 2024-12-06 and V17.0.0.25 dated 2024-05-14. This is direct, model-page evidence that ASUS publishes Windows NumberPad software for GX650RX, but it does not prove the exact unit's physical configuration or behavior, nor establish Linux support. A public report for the different ROG GX650RW-XS96 model names this same touchpad identity and reports NumberPad operation; it is now supplementary adjacent-model evidence, not the basis for the GX650RX model-level finding. The standard keyboard NumLock indicator is unrelated evidence and does not demonstrate touchpad NumberPad behavior.

Additional official-source checks on 2026-10-09 strengthen the model-level evidence:

- ASUS's GX650RX manual listing publishes the shared **GX650R(M/S/W/X) User's Manual for English Edition**, version 18868, dated 2022-03-07. The [official PDF](https://dlcdnets.asus.com/pub/ASUS/GamingNB/GX650RM/0409_E18868_NR2202_C.pdf) describes a Touchpad/NumberPad with numeric input. Printed page 49, “Using the NumberPad,” says the layout may differ by model or territory and describes holding the depicted control for one second to toggle between number keys and touchpad. The control's icon is not preserved in the extracted text, so no gesture location is inferred here. The CDN's `GX650RM` directory does not limit applicability to RM: ASUS lists this shared manual for GX650RX. No activation gesture was performed.
- The [ASUS GX650RX Windows 11 driver API](https://www.asus.com/support/webapi/ProductV2/GetPDDrivers?website=global&model=gx650rx&pdhashedid=&pdid=99999&cpu=&osid=52) lists `HID\ASUE140F&Col02` in **both** NumberPad driver versions' hardware metadata. The filtered hardware-ID records contain no literal `31F7` or `04F3` match. The shared `ASUE140F` token is a useful correspondence, not proof that Windows collection `Col02` maps to a particular Linux input or that the protocol works here.
- V17.0.0.27 is published as `PrecisionTouchPadNumberPad_ROG_ASUS_Z_V17.0.0.27_41456_1.exe` (5.16 MB), with vendor-declared SHA-256 `6D9EC457FA206054D0A089A25E7460B2024ABEB8EAC9EDD0C5E7453F075AF787`. V17.0.0.25 is `PrecisionTouchPadNumberPad_ROG_ASUS_Z_V17.0.0.25_38002_1.exe` (5.15 MB), with vendor-declared SHA-256 `4C4F5EAC479B9965F48ED91EBC20F371F4C8E5594278F7A0EBF19E6BA6BABB92`. These were initially metadata values only. After separate owner authorization on 2026-10-10, V17.0.0.27 was downloaded and its checksum verified for non-executing static inspection, described below. V17.0.0.25 was not downloaded. Neither installer was executed.

A source review of upstream [`asusctl` v6.1.12's platform crate](https://github.com/OpenGamingCollective/asusctl/tree/6.1.12/rog-platform) found platform-profile and general ASUS platform helpers, but no touchpad or NumberPad module in its exported module list. The daemon's [`CtrlPlatform` interface](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/asusd/src/ctrl_platform.rs) exposes platform/power settings such as charge thresholds and platform profiles; its [`RogPlatform` source](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/rog-platform/src/platform.rs) handles the `asus-nb-wmi` platform device and does not expose a NumberPad control. The [`asusctl v6.1.12 manual`](https://github.com/OpenGamingCollective/asusctl/blob/6.1.12/MANUAL.md) also does not document touchpad NumberPad behavior.

A read-only host inspection on 2026-10-09 confirmed the HID device is bound to `hid-multitouch`; its input uevent names it `ASUE140F:00 04F3:31F7 Touchpad`. The kernel exposes a 449-byte HID report descriptor. It includes vendor-defined `0xff00` usages (including `0xc4` through `0xc7`) among feature reports, but their meaning is not identified by the descriptor and must not be assumed to be NumberPad controls. A follow-up sysfs metadata check identified three inputs under the same HID parent: `input19` named `ASUE140F:00 04F3:31F7 Mouse`, `input20` named `ASUE140F:00 04F3:31F7 Touchpad`, and `input21` named `ASUE140F:00 04F3:31F7 Keyboard`. These runtime input numbers are not stable identifiers. All report `PRODUCT=18/4f3/31f7/100` and `PHYS="i2c-ASUE140F:00"`; the keyboard-named candidate advertises `EV=120013`, broad key capabilities, and `LED=1f`. This is a candidate input from the touchpad's HID parent, not an identification of the physical ASUS keyboard or proof of NumberPad activation, actual emitted keys, or Windows `Col02` mapping. Only the sysfs descriptor and input capability metadata were read; no hidraw operation, feature/output report request, or state change was made.

Upstream Linux v6.14 provides supporting driver context. [`hid-asus.c`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-asus.c) contains an ASUS I²C-touchpad match for vendor/product `0b05:0101`, which is not the observed `04f3:31F7` identity. [`hid-multitouch.c`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-multitouch.c) contains generic multitouch matching as well as several device-specific entries; its reviewed device table does not have a specific entry for product `31F7`. Its feature-mapping code has a special case for vendor usage `0xff0000c5`: it retrieves a feature report, described in the source as a Windows 8 blob used to enable some devices. The source does not identify that blob or the other `0xff00` usages as NumberPad controls, nor does it expose a NumberPad-specific user interface. The installed Debian kernel package source was not compared with upstream v6.14.

A public report provides useful, but not target-model, leads. In [asus-numberpad-driver issue #287](https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/287), an owner of a ROG GX650RW-XS96 reported the same `ASUE140F:00 04F3:31F7` touchpad identity and posted logs showing NumberPad activation and key presses. The owner said the `gx650rw` layout worked for them; the maintainer added [`layouts/gx650.py`](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/layouts/gx650.py) and explicitly described it as a layout for GX650RW, not the entire GX650R* series. The layout encodes margins (`top_offset = 40`, `left_offset = 20`, `right_offset = 20`, `bottom_offset = 40`), which reflects model-specific geometry tuning but does not establish GX650RX touchpad geometry. The layout is code evidence only; it has not been executed here, and neither it nor the issue report establishes GX650RX behavior.

The older GX650RS [issue #170](https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/170) should not be summarized as a failed discovery. Its posted installer log reports successful I²C detection, and the owner's subsequent `libinput record` output includes a `ASUE140F:00 04F3:31F7 NumberPad` input node. After selecting the `gx551` layout and rebooting, the owner said it seemed to work, then clarified that the key map was misaligned (for example, touching the apparent 7 produced 5) and the bottom area was difficult to reach; the maintainer suggested adjusting layout margins. This is evidence of reported NumberPad operation on that GX650RS setup with mapping caveats, not evidence for GX650RX or a reason to assume the GX650RS/GX650RW layouts are interchangeable.

At repository commit [`08fcde4`](https://github.com/asus-linux-drivers/asus-numberpad-driver/tree/08fcde4adaf38371a733c524e6c0012e39cc0b90), `touchpad_product_id_info.md` lists several touchpad identities, but does not contain a row for `ASUE140F:00 04F3:31F7`. This is only an omission from that particular table revision; the table is not a complete support registry, and omission does not establish lack of support.

A separate, older lead appears in [issue #63's maintainer comment](https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/63#issuecomment-1859169697) from 2023-12-17. The posted analysis associates product ID `04F3:31F7` with GX650RW and GX650RX records found in the linux-hardware Dmesg dataset, then marks the ASUS support-page check for both as not finding a NumberPad driver download. The comment describes this as a work-in-progress script and the method depends on third-party hardware-submission records and Windows driver-page results. It is neither direct validation of a GX650RX unit nor evidence about the availability or behavior of Linux software, so its download absence is a historical finding only. The current official GX650RX Windows listing supersedes that absence; the comment remains a limited device-association lead.

The upstream driver README at commit [`08fcde4`](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/README.md) suggests running [`install_device_check.sh`](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/install_device_check.sh) to detect a NumberPad. Source review shows that the script sends an I²C deactivation command to candidate addresses before asking for confirmation, then can send activation and deactivation commands. It is therefore not a read-only discovery tool and was not run; its behavior does not establish that either address or command is correct for this GX650RX.

Two independent Linux implementations were reviewed as additional code leads, not as target-model evidence. At Rust project commit [`87900f8`](https://github.com/iamkroot/asus-numpad/tree/87900f8c00a3860e659812cd42f9439e529f8c2e), the documented/enum-listed layouts are UX433FA, M433IA, UX581, GX701, GX531, and G533—not GX650. Its [`device parser`](https://github.com/iamkroot/asus-numpad/blob/87900f8c00a3860e659812cd42f9439e529f8c2e/src/devices.rs) identifies devices by names and I²C topology rather than matching product ID `31F7`, and opens evdev read/write; its [`I²C module`](https://github.com/iamkroot/asus-numpad/blob/87900f8c00a3860e659812cd42f9439e529f8c2e/src/touchpad_i2c.rs) writes brightness commands to address `0x15`. The C++ [`xytovl/asus-numpad` project](https://github.com/xytovl/asus-numpad/tree/c80aa01733cd0b4d8de80ac4f1019d5e2d771044) lists layouts only for UX333FA and UX434IQ in [`layouts.dat`](https://github.com/xytovl/asus-numpad/blob/c80aa01733cd0b4d8de80ac4f1019d5e2d771044/layouts.dat); its [`I²C implementation`](https://github.com/xytovl/asus-numpad/blob/c80aa01733cd0b4d8de80ac4f1019d5e2d771044/i2cdevice.cpp) opens the I²C device, sends brightness commands to address `0x15`, and attempts to set brightness to zero on destruction. These write paths were reviewed as source only and not executed. Issue searches for GX650RX returned no matches in either project, and a `31F7` issue search returned no matches in the C++ project. Issue search is not exhaustive, and GitHub code search required sign-in; these results do not establish incompatibility or prove the ID is absent from either codebase.

### Authorized static inspection of the Windows package

On 2026-10-10, the owner separately authorized downloading and non-executing static inspection of the [official V17.0.0.27 package](https://dlcdnets.asus.com/pub/ASUS/GamingNB/Image/Driver/PointingDevice/41456/PrecisionTouchPadNumberPad_ROG_ASUS_Z_V17.0.0.27_41456_1.exe). The download is 5,415,856 bytes; its locally computed SHA-256 exactly matches the vendor-declared `6D9EC457FA206054D0A089A25E7460B2024ABEB8EAC9EDD0C5E7453F075AF787`. Matching the published checksum establishes correspondence with the published payload, not an independent signature verification or runtime safety assessment.

Installed p7zip 16.02 parsed the outer PE without executing it. Explicit PE parsing exposed resource `.rsrc/ZIP/103`, which is actually a 1,118,317-byte **7z archive**. Before extracting metadata, its 15 entries were checked for absolute/traversal paths, link declarations, and total declared unpacked size (2,896,807 bytes). The initial inspection extracted only the two INFs and installation batch into a temporary directory for text inspection; a subsequent static-only pass also extracted the five PE components described below. No embedded executable, driver, script, or MSI was run. This was a bounded static inspection, not a general claim that arbitrary installers are safe to unpack.

The payload lists NumberPad and Keyboard driver/catalog files, `AsusNumPadService.exe`, `AsusInputlocaleMonitor.exe`, `FindCalculator.exe`, two companion MSIs, and `Install_Numberpad.bat`. Findings from complete static reads of the INFs and batch, independently reviewed, are:

- **NumberPad binding:** `Numberpad/AsusNUMPADFilter.inf` line 121 maps `HID\ASUE140F&Col02` to `AsusFilter_Inst`, with comment “Elan PTP with NumberPad (GVL')”. Line 72 duplicates the mapping in an x86 table, but `[Manufacturer]` advertises the amd64 decoration `NTamd64.10.0...16299`. The INF declares version `17.0.0.27` dated 2024-11-28. Its support list also includes `ASUE140F` (line 701). No literal `31F7` or `04F3` occurs in either inspected INF.
- **Companion keyboard binding:** `KeyBoard/AsusKeyboardFilter.inf` line 117 targets `HID\ASUE140F&Col04`, commented “Elan PTP with Keyboard (GVL')”. It declares version `21.0.0.27`, includes Windows `keyboard.inf` sections, and registers `AsusKeyboard` as a lower filter (lines 142–173). The paired `Col02`/`Col04` declarations are consistent with separate touchpad/keyboard roles, but do not independently establish collection numbering on this Linux unit or actual key emission.
- **Windows services:** the NumberPad INF registers demand-start kernel service `AsusNumpadPTP` using `AsusNUMPADFilter.sys`, and auto-start user service `AsusNumPadService` using its EXE (lines 153–174). These are installation declarations, not observations of running services or proof that the feature requires exactly this architecture on Linux.
- **GVL layout parameters:** NumberPad INF lines 590–604 declare `NUMPADLAYOUT_GVL_00..14` with values `5, 13, 13, 17, 16, 13, 17, 2, 2, 7, 6, 0, 0, 2, 7`. Comments describe offsets in 0.1 mm, column indices 0/3, row levels 0/4, margins, and Num Lock edges. All layout families are registered together, and the INF does not show runtime selection logic or a complete key-symbol map. Do not convert these values directly into the upstream Linux layout's coordinate offsets or infer exact overlay alignment.
- **Installation has a broader footprint:** the batch requests quiet MSI removals/installations for hotplug/monitor components, then `pnputil -i -a` for both INFs. Its text has no explicit error checking or rollback. Neither the batch nor any MSI content was executed. A later bounded MSI metadata inspection is described below; executable custom-action behavior remains unreviewed.

For reproducibility, locally computed hashes of the extracted metadata are:

| Archive member | SHA-256 |
| --- | --- |
| `Numberpad/AsusNUMPADFilter.inf` | `69a2e2f2c6bf654135a3322b06c9c7831ec056696b97af1ced4421b54aea6aa5` |
| `KeyBoard/AsusKeyboardFilter.inf` | `0a8b6cea05944e27a316bc3192dfb1326c22d484732087ad7e2454dc61051809` |
| `Install_Numberpad.bat` | `720302526ae6873d743499f706ccdaa39f2ac0e697d7af72f19ccb180465d81f` |

The package supplies stronger vendor evidence for the `ASUE140F` device family and its Windows configuration. It does **not** document the meaning of report `0x0d`'s command bytes, validate a Linux control address, prove GX650RX overlay geometry, or establish exact-unit operation. A subsequent bounded metadata/string pass over compiled components is described below; full code-flow analysis and signature verification remain incomplete. Downloaded artifacts are temporary research files, not repository dependencies or redistribution assets.

### Static binary metadata and protocol limits

The continuation on 2026-10-10 found the earlier temporary directory no longer present, so it re-downloaded the same official package and required the same SHA-256 match before extraction. Five explicitly selected archive members were extracted to a new temporary directory, never executed, and inspected with `file`, `objdump`, p7zip PE-resource parsing, and in-memory ASCII/UTF-16LE string extraction. An independent review covered the three user-space EXEs. No software was installed and no hardware or device nodes were opened.

All five components are x86-64 PE files. Their embedded versions are **component versions**, not the overall package version or INF `DriverVer`:

| Component | Embedded file version | Locally computed SHA-256 |
| --- | --- | --- |
| `AsusNUMPADFilter.sys` | `17.0.0.24` | `28d04c35afcbc09acd1b25c48379e6e243e2303ead50d096650aca6c91780da4` |
| `AsusKeyboardFilter.sys` | `21.0.0.24` | `a959dd593f4236251b963f8498c4f6ab6b808c808ea24284882ea400e0bcaeab` |
| `AsusNumPadService.exe` | `25.1.0.12` | `3ca0fe6d09ba8a119a811675d242e7dc087175a091ba16ec8e8acc0dc0706643` |
| `AsusInputlocaleMonitor.exe` | `1.0.0.4` | `074c9a4611b48fc3455d0c87689bf4edd10b194cc99cb1b32f2c56dd134ec24d` |
| `FindCalculator.exe` | `1.0.0.2` | `5f23b36495ca39ab36eef2949ee387c3fa1d9b9c9fef140ca3008d8675ce47d7` |

The two SYS versions were corroborated by PE resource metadata and fixed-version data. Their difference from INF versions `17.0.0.27` and `21.0.0.27` is recorded as packaging evidence, not diagnosed as an error or incompatibility.

- **NumberPad driver:** `AsusNUMPADFilter.sys` contains UTF-16LE string `ASUE140F&Col04` at zero-based file offset 185168, plus `NUMPADLAYOUT_%02d`, `NUMPADGESTURE_%02d`, `AsDrvLibCore_Feature_Report_Handler`, `\Device\AsusNumPadService`, and `\DosDevices\AsusNumPadService`. It imports HID parser functions including `HidP_GetCaps`, `HidP_GetUsages`, `HidP_SetUsages`, and `HidP_SetUsageValue`. The `Col04` string adds a compiled-component reference to the companion collection; without call-flow analysis, it does not prove when or how that collection is used.
- **Keyboard driver:** `AsusKeyboardFilter.sys` also imports HID parser APIs and contains `AsDrvLibCore_Feature_Report_Handler` and `AsusNumpadKPD\Parameters\SupportList`. No literal `ASUE140F` or `GVL` match was found in this pass. Absence of these readable strings is not evidence of incompatibility or lack of dynamically selected support.
- **NumberPad service:** `AsusNumPadService.exe` imports `DeviceIoControl`, HID enumeration, SetupAPI, registry, and service-related APIs. Readable strings include `\\.\AsusNumPadService`, `\\.\AsusHidService`, `LMInputLocales`, `CUInputLocales`, and decorated method names for `GetLEDState`, `SetLEDState`, `GetkeyBMappingInfo`, `SetkeyBMappingInfo`, and initialization using `ASCOMMON_IOCTL_DATA_FMT`. These are leads for a driver-mediated mapping/configuration interface, not recovered IOCTL values or hardware-report layouts.
- **Locale helper:** `AsusInputlocaleMonitor.exe` contains `\\.\AsusHITTP`, `SetDefaultScanCode`, `GetCurrentScanCode`, and `SendScanCode`, and imports `DeviceIoControl`, `GetKeyboardLayout`, `VkKeyScanExW`, and `MapVirtualKeyExW`. This is consistent with locale-dependent scan-code handling, but does not establish runtime conditions or packet semantics.
- **Calculator helper:** `FindCalculator.exe` contains `AppxManifest.xml` and `calculator:`, and imports process-management APIs including `TerminateProcess` and `WinExec`. These indicate possible calculator/process-management paths, not proof that any action runs during installation or ordinary use.

The three EXEs have no literal `ASUE140F` or `GVL` matches in the examined ASCII/UTF-16LE strings. Imports and strings can belong to conditional or unused paths. None of this pass establishes the vendor command-byte meanings, numeric IOCTLs, safe state transitions, or a Linux implementation. No disassembly-derived control-flow or live tracing was performed. Nonzero PE certificate-table entries were observed, but a certificate table is **not** signature verification; dedicated Authenticode verification was unavailable. Dedicated MSI table tooling was unavailable; a later targeted metadata decode using compound streams is described below. Hardware status is unchanged.

### Companion MSI metadata and signing-certificate limits

A static continuation on 2026-10-10 extracted the two companion MSIs as data and used p7zip to read their Compound File streams. A targeted in-memory decode checked string-pool code page 1252, flags 0, complete string-data consumption, and column declarations before interpreting Property and CustomAction rows. Independent decoding resolved File references and execution-sequence declarations. This is not a general MSI validator; no Windows Installer engine, payload, or custom action ran.

| Archive member | Declared product/version | Locally computed SHA-256 |
| --- | --- | --- |
| `Package/ASUSHotplugController.msi` | ASUS Hotplug Controller `3.0.2` | `2fd6cb46dc0a3d119a2687d7a9785186d9ccccc5649f376e637259fe0bfe5895` |
| `Package/AsusMonitorCtrlSetup.msi` | ASUS Monitor Control `1.0.18` | `416358e687bb288db13ba15be84576746ecc78b400ebd961e96f46cc647c7fc7` |

The declared ProductCodes are `{167A9DAC-ED7E-42CC-9A58-9E7A0C24B91F}` and `{EAA11E50-08F8-4014-AA24-166AC5FD2DCE}`, respectively, corresponding to two removal targets in the outer batch. Both MSI string pools include an ASUS Program Files destination and package-specific registry paths. Schema/help strings also appear in these pools, so an isolated string such as `ServiceInstall` is not evidence of an actual service-installation row.

Both CustomAction tables reference installed file ID `_67BF1AF40DCE4495BFBA9710672FDE8F`, which resolves through the File table to `Setup_tool.exe`. Declared action targets include `/Install`, `/Uninstall` with `TARGETDIR`, and `/Commit`; action types are 3090 and 3602. InstallExecuteSequence conditions use the component's requested action state (`=2` for removal and `>2` for installation states), rather than an unconditional command. The shared file ID/name does not imply identical helper contents: the File tables declare helper sizes/versions of 609,648 bytes / `1.5.0.0` for Hotplug and 628,080 bytes / `1.0.13.0` for Monitor. These are metadata declarations, not measured payload properties. Actual helper behavior, command expansion, and installation effects remain unverified; no custom-action code was extracted or run in this pass.

Separately, bounded PE-header parsing extracted the PKCS#7 certificate records from the outer installer and `AsusNUMPADFilter.sys`. OpenSSL 3.0.18 successfully printed their legacy PKCS#7 and X.509 metadata; the CMS printer rejected the Authenticode content encoding, so no CMS validation result is claimed. Signer issuer/serial fields match included certificates with subject **ASUSTeK COMPUTER INC.** and issuer **DigiCert Trusted G4 Code Signing RSA4096 SHA384 2021 CA1**:

- Outer installer signer certificate: validity 2024-04-02 through 2027-04-04 (UTC).
- NumberPad SYS signer certificate: validity 2024-01-12 through 2027-01-12 (UTC).

Both certificates declare RSA-4096 public keys; the SignerInfo digest algorithm is SHA-256. The certificate bag also includes the named intermediate CA. These are parsed metadata associations, **not verified Authenticode signatures or proof of trusted origin**. PE image digest, cryptographic signatures, chain trust, revocation, nested signatures, and timestamp validity were not verified. No certificate or trust store was installed or modified.

This pass confirms additional declared installation components and signing metadata. It supplies no new NumberPad activation command, hardware-protocol semantics, Linux compatibility evidence, or authorization to run the package.

### HID descriptor structure and identifier limits

On 2026-10-10, a bounded in-memory decoder inspected only the exact HID parent's sysfs `report_descriptor`. The 449-byte snapshot has locally computed SHA-256 `3438d3021e6ee7834e3abd2c454d2f7055251308d3af563b96ac7547bc7a9f95`. Short-item boundaries and collection/global-stack balance were checked; an independent static decode and manual byte review confirmed the collection order and report sizes below. This was a targeted analysis, not a general-purpose HID parser or a device communication test. The [Linux v6.14 HID introduction](https://docs.kernel.org/6.14/hid/hidintro.html) provides the descriptor/report/evdev interpretation context.

The descriptor contains four top-level **Application** collections. Offsets are zero-based positions of their Collection items, and encounter order is not a verified Windows collection-number mapping.

| Encounter order | Usage page:usage | Declared role | Byte offset |
| --- | --- | --- | --- |
| 1 | `0x01:0x02` | Mouse | 4 |
| 2 | `0x0d:0x05` | Touch Pad | 91 |
| 3 | `0x0d:0x0e` | Configuration | 343 |
| 4 | `0x01:0x06` | Keyboard | 392 |

The Keyboard collection declares report ID `0x0e`: 64 Input payload bits (eight modifier bits for usages `0xe0–0xe7`, eight constant bits, and six 8-bit key-array slots with usage range `0x00–0xa4`) and eight Output payload bits (five LED bits plus three constant bits). Sizes exclude the report-ID byte. This gives a descriptor-level explanation for keyboard and LED capabilities under the touchpad HID parent, but does not prove any keys are emitted, LEDs are physical NumberPad lights, or firmware implements NumberPad switching. The declared keyboard usage range includes keypad usages; a broad range alone is not operational evidence.

The Touch Pad collection declares vendor-page `0xff00` Feature reports:

| Report ID | Vendor usage | Payload bytes, excluding report ID |
| --- | --- | --- |
| `0x0d` | `0xc4` | 4 |
| `0x06` | `0xc5` | 256 |
| `0x0c` | `0xc6` | 624 |
| `0x0b` | `0xc7` | 130 |

The upstream runtime's `send_value_to_touchpad_via_hidraw()` constructs report ID `0x0d` followed by four bytes. Its identifier and payload length correspond to the declared vendor Feature report. This is **structural correspondence only**: the descriptor does not explain the command bytes, accepted values, safe state transitions, or GX650RX behavior. No report was requested or sent.

Touch Pad Input report `0x04` declares 16-bit absolute X/Y fields with logical ranges X `0–1710` and Y `0–2925`. These are descriptor declarations, not queried evdev axis information or measured overlay coordinates. The upstream runtime reads evdev `ABS_X/Y` limits and maps multitouch coordinates into layout cells; using descriptor limits in place of that runtime evidence would remain an assumption. No layout dimensions or offsets were approved from this decode.

A further sysfs-only decode confirmed physical minima of zero, physical maxima X `5433` and Y `9316`, unit `0x11` (centimeters), and unit exponent `-3` for these fields. This declares a span of **54.33 × 93.16 mm**, not a measurement of the chassis or printed overlay. Upstream Linux v6.14's [`hidinput_calc_abs_res()`](https://github.com/torvalds/linux/blob/v6.14/drivers/hid/hid-input.c#L231-L328) documents the logical/physical scaling and converts unit `0x11` to millimeters, corroborating the interpretation. The descriptor-based ratios are approximately 31.474 X and 31.398 Y logical units/mm; actual evdev resolution was not queried.

If the INF's GVL margin comments were interpreted directly on those declared scales, its left/right 0.2 mm, top 0.7 mm, and bottom 0.6 mm margins would correspond to approximately 6.295, 21.978, and 18.839 logical units, respectively. This conditional arithmetic is **not a layout recommendation**: runtime GVL selection and parameter semantics are not established, and the upstream Linux layout instead uses coordinate offsets 20/20/40/40. Raw Windows offset values, millimeters, and Linux coordinate offsets must not be treated as interchangeable or as evidence of an incorrect layout.

Microsoft documents [top-level collections](https://learn.microsoft.com/en-us/windows-hardware/drivers/hid/top-level-collections) as unnested collections and describes a Windows physical device object per collection. Its [collection hardware-ID reference](https://learn.microsoft.com/en-us/windows-hardware/drivers/hid/hidclass-hardware-ids-for-top-level-collections) defines `ColXX` as a hexadecimal collection-number field. The [HID-over-I²C PnP example](https://learn.microsoft.com/en-us/windows-hardware/drivers/hid/plug-and-play-support-and-power-management) includes ACPI-style IDs with this suffix. The [report initialization API](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/hidpi/nf-hidpi-hidp_initializereportforid) separately specifies a Report ID and collection context. Thus ASUS's `Col02`, HID report ID `0x02`, descriptor encounter order, and Linux `inputN` identifiers must not be conflated. The reviewed Microsoft pages do not establish a descriptor-order numbering rule, and no Windows enumeration from this exact unit was inspected.

### Upstream runtime review and remaining gates

A source-only review on 2026-10-10 examined [`numberpad.py` at commit `08fcde4`](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/numberpad.py). No upstream Python module was imported or executed. The relevant findings are:

- **Selection is heuristic:** lines 1345–1397 select a qualifying touchpad by name prefixes and derive transport paths from input metadata, rather than verifying GX650RX or exact vendor/product `04F3:31F7`. Lines 896–942 import the layout supplied as a command-line argument; layout selection does not establish model compatibility.
- **Numeric keys are synthesized:** lines 1502–1514 and 3249–3250 create a separate uinput device named from the touchpad with a `NumberPad` suffix. Touch-coordinate mapping and key emission occur at lines 2367–2384 and 2700–2983. Therefore a software-created NumberPad node in an issue log is not evidence that the touchpad emits native numeric keys. The local keyboard-named input remains a separate, unverified candidate.
- **Control is mutating:** lines 1019–1098 prefer a hidraw feature-report request and fall back to I²C writes. The address selection at lines 1368–1372 assumes `0x15` for an ASUE-named device. Activation/deactivation at lines 1861–1905 send control values and can alter input handling. These are upstream assumptions, not validated GX650RX commands. No transport was opened here.
- **Coexistence and restoration need review:** runtime paths grab the touchpad in some pointer modes (lines 1761–1770, 1811–1819 and 2289–2312); the default mode instead changes desktop tap-to-click settings. Deactivation sets tap-to-click to enabled rather than restoring a recorded starting value. Activation/deactivation callers do not enforce transport success before proceeding with their software state. Cleanup at lines 3107–3158 is not a verified restoration procedure for this target. These findings argue against using this runtime as a diagnostic under read-only authorization; they are not hardware-tested failure reports.

The reviewed [`gx650.py` layout](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/layouts/gx650.py) defines a five-row, four-column grid with repeated `0`, `plus`, and `Return` cells, and exempts the top-left Num Lock cell from offsets. The runtime uses axis bounds minus layout offsets to build a regular grid. This geometry has not been compared with this GX650RX's printed overlay or measured coordinate ranges; no layout is approved for it. The reviewed [runtime dependencies](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/requirements.txt) include libevdev, python-periphery, and desktop-related libraries. The [X11 service template](https://github.com/asus-linux-drivers/asus-numberpad-driver/blob/08fcde4adaf38371a733c524e6c0012e39cc0b90/asus_numberpad_driver.x11.service) runs the driver with layout/configuration arguments and restarts on failure; it is not a read-only discovery service. No dependencies or service were installed.

A local sysfs-only follow-up confirmed the touchpad HID parent has a `hidraw/hidraw0` metadata entry and the touchpad input advertises absolute-axis capabilities (`capabilities/abs=2e0800000000003`, `properties=5`). Neither `/dev/hidraw0` nor an evdev node was opened. An exposed hidraw path establishes availability of a generic interface, not a safe NumberPad protocol. Capability bits do not provide axis ranges, overlay alignment, or actual input behavior; those remain unverified.

An owner-supplied photo reviewed on 2026-10-10 shows a tall, portrait-oriented touchpad to the right of the physical keyboard. No numeric grid or individual NumberPad key labels are legible in the supplied image. A faint marking is visible near the touchpad's upper-left area, but its symbol and function cannot be confidently identified at this scale. The portrait orientation is qualitatively consistent with the descriptor's greater Y than X span; the photo supplies no calibrated dimensions, overlay coordinates, activation state, or connection between the pictured pad and a specific HID collection. The owner identifies this as their keyboard/touchpad; exact SKU still comes from the recorded host inventory, not visual model recognition. Only these relevant observations are recorded: the photo and unrelated screen contents were not copied into the repository.

The remaining evidence requests are bounded: an optional closer image or description of the faint touchpad marking, without activation or private identifiers; exact-unit Windows collection metadata if already available, without installing drivers or changing OS state; and an authoritative explanation of the vendor report protocol. The separately authorized static package analysis above is complete for installation metadata, but does not resolve protocol semantics. These evidence requests are not instructions to activate hardware or run an installer. If these sources are unavailable, keep the corresponding questions unresolved rather than repeating adjacent-model searches.

### Owner-reported operation and current Debian regression

The owner subsequently clarified that the numeric grid is hidden while NumberPad is off and that a touchpad symbol toggles it. They report previously using NumberPad successfully on this exact laptop under both Windows and Debian. It currently does not work; the owner suspects changed keyboard-layout settings. This is **owner-reported historical operation**, not a controlled validation performed in this investigation, and the layout-change cause remains a hypothesis. A hidden grid in the supplied photo is therefore not evidence that NumberPad is absent. Further photo requests must not require activation.

Read-only desktop/service checks on 2026-10-10 found:

- `setxkbmap -query`: rules `evdev`, model `asus_laptop`, layouts `us,fr`, variants `,latin9`, options `lv3:switch,compose:102-altgr`. `localectl` reports system X11 defaults `fr`, `pc105`, `latin9`; system defaults and session configuration need not match. Neither snapshot proves a NumberPad mapping error or identifies the active layout group.
- The installed `asus_numberpad_driver@<owner>.service` user unit is **failed**, result `exit-code`, main status `1`. Its command uses `/usr/share/asus-numberpad-driver/.env/bin/python3`, the installed `numberpad.py`, layout argument `gx551`, and the driver directory as configuration location. The installed layout directory does not contain `gx650.py`. This is a different installed source snapshot from the pinned upstream runtime reviewed above; no layout was changed or declared incompatible merely from its name.
- The unit hard-codes `DISPLAY=:1` and `XDG_SESSION_TYPE=x11`, while the current terminal/session reports `DISPLAY=:0`, `XDG_SESSION_TYPE=x11`. Read-only `xdpyinfo` queries succeed on `:0` and fail on `:1` from this session. Installed script lines 68–74 connect to its configured X11 display and exit with status 1 on failure. This is a concrete configuration mismatch and plausible startup-failure cause, **not a confirmed traceback**; the service may have a different authorization environment.
- `StandardOutput=null` and `StandardError=null` suppress early startup diagnostics. Recent unit journal entries show repeated status-1 failures and restart throttling but no explanatory exception in the reviewed messages. Required top-level dependency paths are present in the virtual environment; that filesystem check does not prove import or native-library loading success. The installed script parsed syntactically and was not executed or imported during those read-only checks; a later separately authorized start is recorded below.

The next diagnostic priority is the failed local service, rather than more Windows-package searches or a speculative keyboard-layout reset. Inspecting status, source files, and X server metadata made no service or input changes. A reversible per-user display-environment correction would require separate authorization for configuration changes. Starting/restarting the driver is a separate hardware-affecting gate: its startup/runtime can send NumberPad writes and alter input handling, so no restart, reset-failed, dependency installation, layout change, or event monitoring was performed.

### Authorized display configuration correction

On 2026-10-10, the owner explicitly authorized a reversible per-user display correction **without starting the driver**. No existing drop-ins were present for the affected service instance. A new instance-specific file, `~/.config/systemd/user/asus_numberpad_driver@<owner>.service.d/90-display-session.conf`, contains only:

```ini
[Service]
Environment="DISPLAY=:0"
```

`systemctl --user daemon-reload` loaded the configuration; it did not start or restart the service. Effective-property checks confirm `DISPLAY=:0`, the new drop-in path, and unchanged service state `failed/failed`. The packaged unit, selected `gx551` layout, virtual environment, XKB settings, and hardware-control paths were not modified. This corrects the observed display mismatch but does not establish that the driver starts or NumberPad works. The override records the current X11 display, not a portable session-discovery mechanism; recheck it if a future login uses a different display or Wayland.

The packaged `XAUTHORITY=/run/user/1000/gdm/Xauthority` remains unchanged, although that path currently does not exist and the current terminal session names `~/.Xauthority`. A read-only `xdpyinfo` query with the service's effective display and authority values nevertheless succeeds from the current session. No cookies were read or copied, and this result does not validate Python Xlib or the full service startup environment. Do not change the authority path merely from its absence without further evidence.

Rollback is limited to removing the newly created `90-display-session.conf` from that instance's drop-in directory, then running `systemctl --user daemon-reload`. Preserve any other drop-ins. Rollback/reload requires no start, restart, reset-failed, or hardware operation. No automatic start or enablement was requested; future session behavior still depends on the pre-existing service configuration. Starting the driver remains a separately authorized hardware-affecting action.

### Authorized one-shot service start

After the display-only correction, the owner requested continuation of the proposed controlled service-start test. On 2026-10-10, the installed driver was started once with the existing `gx551` layout. This was a narrow exception to the read-only investigation: an existing driver's startup/runtime may perform hardware-control writes and read input events. No direct I²C/hidraw command, separate evdev monitor, package installation, driver update, or XKB/layout change was performed by the agent.

Before starting, the saved configuration reported `enabled=0`, `idled=0`, `idle_enabled=0`, and `enabled_touchpad_pointer=3`. A new instance-specific **runtime-only** drop-in, `/run/user/1000/systemd/user/asus_numberpad_driver@<owner>.service.d/95-one-shot-diagnostic.conf`, disabled automatic retries and exposed error-level startup diagnostics:

```ini
[Service]
Restart=no
StandardOutput=journal
StandardError=journal
Environment="LOG=ERROR"
```

The user manager was reloaded, and the effective `Restart=no`, `DISPLAY=:0`, `LOG=ERROR`, and initially zero MainPID were checked. The existing failed/start-limit state was cleared for this instance, then one `systemctl --user start` was issued. Subsequent checks reported **active/running**, `Result=success`, `ExecMainStatus=0`, and `NRestarts=0`; reviewed startup-error messages for the new process had no matches. These are service-start observations, not proof that the event listeners, activation, hardware writes, or numeric mapping work.

At the end of the one-shot test, the driver was left running for owner observation with the temporary retry guard loaded. The runtime drop-in is not permanent and normally disappears with the runtime directory at logout/reboot. The persistent display correction remains. Restoring the original retry/logging settings requires removing only `95-one-shot-diagnostic.conf` and reloading the user manager; review the consequences before doing so, because it restores the packaged `Restart=on-failure` policy. No service enablement or automatic-start policy was changed.

The corrected display is now associated with successful startup, strengthening it as a regression lead without proving the exact prior exception. The agent did not touch the toggle or test numeric keys. Owner-observed grid activation, correct characters, normal pointer behavior, and deactivation/restoration are still needed before claiming functional recovery. Successful startup does not authorize arbitrary protocol experiments, new device commands, or keyboard-backlight writes.

### Owner-confirmed NumberPad recovery

The owner subsequently reported that a long touch on the toggle works and NumberPad is “ok and usable” on the current Debian setup. This confirms observed activation/usability through the installed external driver after the display correction and gesture clarification. The installed `gx551` layout places Num Lock in its upper-left cell, and configuration `activation_time=1` requires holding longer than one second; an ordinary click is not the same gesture. No keyboard-layout change or driver/layout replacement was needed for this observed recovery.

A later read-only service check reports active/running, `Restart=on-failure`, and only the persistent `90-display-session.conf` drop-in. The earlier runtime diagnostic guard is no longer loaded; its historical one-shot settings must not be presented as current. No additional restart or system-configuration change was performed during this confirmation/development step.

Status is **Owner-confirmed; limited** for this exact NumberPad configuration, not family-wide hardware validation or support for a Duo Control writer. The owner's report does not enumerate every key, decimal/locale behavior, repeated deactivation, pointer restoration, suspend/resume, or future-login behavior. It also does not establish whether the original failure was entirely the display setting, gesture expectations, or both. Keyboard-backlight identity and write-authorization gates remain separate and unresolved.

The subsequent Rust `touchpads` inventory reads sysfs names/HID metadata only. Its per-candidate `numberpad: "unverified"` value describes what automatic discovery can establish; it does not contradict this separately recorded owner observation or infer current enabled state.

### NumberPad read-only preflight (2026-10-20)

After the owner authorized a manual key-map and recovery check in a blank,
unsaved local text field, the agent performed only service/configuration/source
and X11 property queries. No pad activation, event capture, injected keys,
service restart, or settings write was performed.

- `systemctl --user show asus_numberpad_driver@<owner>.service` reports
  `ActiveState=active`, `SubState=running`, `Result=success`, and `NRestarts=0`
  for the current service lifetime, with `Restart=on-failure`. Its command still
  selects the installed `gx551` layout; only the persistent display-session
  drop-in is loaded, with `DISPLAY=:0`. Running does not establish usable input.
- Static inspection of `/usr/share/asus-numberpad-driver/layouts/gx551.py`
  shows this five-row, four-column layout (repeated cells are intentional in the
  file, not proof of exact physical alignment):

  ```text
  Num_Lock  /  *  -
  7         8  9  +
  4         5  6  +
  1         2  3  Enter
  0         0  .  Enter
  ```

- Stored `numberpad_dev` settings are `activation_time=1`,
  `enabled_touchpad_pointer=3`, `key_repetitions=0`, `multitouch=0`,
  `sys_numlock_enables_numpad=1`, and `touchpad_disables_numpad=1`.
  These are configuration values, not an observation of current activation.
- `xinput list-props 'ASUE140F:00 04F3:31F7 Touchpad'` reports
  `Device Enabled=1` and `libinput Tapping Enabled=1`; its reported tapping
  default is `0`. This is a current property baseline, not a pointer-behavior
  test. `xinput list --name-only` also lists a NumberPad-named device, which
  does not prove key output or physical mapping.
- In the installed `numberpad.py`, `activate_numpad()` lines 1336–1363 calls
  `set_touchpad_prop_tap_to_click(0)` for pointer mode `3`;
  `deactivate_numpad()` lines 1366–1380 sets it to `1`, not a saved starting
  value. That matches today's tapping baseline only. Source inspection does
  not prove every desktop setter or hardware write succeeds. Do not change the
  user's tapping preference for this test.

SHA-256 fingerprints for the inspected installed source (not executed or
imported by this check):

```text
numberpad.py  c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f
gx551.py      d02606aed78bb16dd9f00967db0f79bb86e1508237b9f56cf9011b74b0b5dd63
```

After this preflight and the authorized manual-check instructions, the owner
reported that the NumberPad “works perfectly.” Record this as a successful
owner-reported manual check on this GX650RX through the existing external
driver, extending the earlier activation/usability confirmation. The report
was overall rather than an itemized key-by-key, decimal/Enter, and pointer
restoration record; do not invent individual measurements. No input-event
capture was performed. Future-session persistence, suspend/resume, and a
Duo Control NumberPad writer are not validated by this result.

### Read-only investigation checkpoint

On 2026-10-10, the descriptor fingerprint was rechecked and matched the recorded snapshot. The currently selected source/metadata path has reached the following evidence gates; generic continuation requests do not authorize crossing them.

| Gate | Current evidence | What is still needed |
| --- | --- | --- |
| Exact-unit overlay and layout | Owner photo confirms a right-side portrait pad; no numeric grid is legible and the upper-left marking is unresolved. Shared vendor manual, GVL parameters, adjacent-model grid, and declared dimensions remain supporting sources. | Optional closer photo or description of any already-visible marking; a full key map and coordinate alignment remain unknown. Do not activate NumberPad to obtain a photo under this scope. |
| Windows collection identity | Package declares `ASUE140F` `Col02` and `Col04`; local descriptor has separate Touch Pad and Keyboard collections | Already-available exact-unit Windows enumeration or an authoritative mapping explanation; no OS switch, installation, or Windows hardware test is requested. |
| Hardware control protocol | Vendor Feature report shape matches an upstream request; binary strings suggest driver-mediated interfaces | Authoritative command semantics or a separately bounded code-flow analysis. Strings, imports, and matching lengths are insufficient to approve commands. |
| Native or synthesized numeric input | Keyboard report declaration and upstream software synthesis are documented | Actual emitted-key evidence would require a separately scoped input-observation session, which the current no-monitoring policy excludes. |
| Safe activation and restoration | Reviewed upstream writes, input grabs, and restoration limitations | A narrow start of the existing driver was separately authorized and succeeded, as recorded above. The owner subsequently confirmed long-touch activation and usability. Detailed key mapping, pointer restoration, suspend/resume, and future-session behavior remain untested; arbitrary protocol or new-writer tests are not authorized. |

The owner supplied the requested overall photo and explained the hidden grid and toggle symbol, resolving touchpad placement/orientation and reporting past operation but not the key map or current failure mechanism. A closer view may resolve the faint marking; if no further symbols are visible without activation, leave that evidence unavailable. Further package metadata searches are not substitutes for physical layout evidence or for a justified protocol. Record the subsequent successful owner observation as **Owner-confirmed; limited** for NumberPad, while keeping the remaining validation gaps explicit. Do not translate a research blocker into an unsupported-device claim.

Before any future NumberPad integration, the unresolved gates are exact-device selection, independently justified transport/protocol, model-specific layout geometry, desktop/input coexistence, truthful handling of failed writes, held-key release and restoration, and explicit owner authorization for any new bounded trial. The recorded display correction, one-shot driver start, and keyboard-brightness tests are individually scoped authorizations; none authorizes new protocols, direct hardware commands, driver installation, or additional keyboard-backlight changes. Do not infer readiness to install or activate from the number of research steps completed.

ASUS's model-specific driver listing establishes vendor-published Windows NumberPad software, but does not prove behavior on this exact unit and says nothing conclusive about Linux support. Firmware could manage the feature, or Linux could expose it through a different driver, interface, or software component. Earlier discovery phases made no control changes. A separately authorized display correction and start of the existing Linux driver are recorded above; that runtime may send hardware writes, and the owner subsequently confirmed long-touch activation and current usability. No system permissions, packages, or installed driver code were changed. The matrix status is **Owner-confirmed; limited** for this exact NumberPad configuration. Full control-path safety, key mapping, restoration, and session persistence remain unvalidated. See the [support matrix](support-matrix.md) for status definitions.

## Evidence limits and next gates

- Separately approved `asusctl` low/med trials validated visible dimming and restoration via the installed ASUS path. A further specifically approved Duo Control trial on 2026-10-11 requested native level `1` from initial level `2`, received a matching D-Bus readback, and was visibly confirmed by the owner; the starting level was restored and final readback was `2` with trigger `[none]`. The owner asked for one retry, which was performed after restoring level `2`. This hardware-validates only the level-1 decrease/restoration behavior through Duo Control on this exact unit and code revision `a185412`. The owner later corrected the impression that NumberPad had become active: that observation was mistaken, and no NumberPad-specific command was issued; this trial did not verify NumberPad state. On closer inspection, the owner noticed no visible Duo-screen change during this keyboard-brightness trial and said a future test should produce a more clearly visible effect than a small brightness adjustment. In the earlier manual X11 tests recorded above, the owner confirmed the lower Duo panel maps to `DisplayPort-0` and visibly went dark for three seconds during both XRandR and KScreen CLI off/restore trials. A later corrected Duo Control display-watchdog trial then completed one owner-confirmed three-second restore on the same X11 session. RGB side effects remain unreported. That CLI trial did not test other levels, hotkey/daemon coexistence, suspend/resume, or release readiness; the later GUI report below covers visible `0..=3` behavior only. Further hardware writes require their own explicit approval and bounded rollback plan. The NumberPad service display environment and runtime diagnostic settings were separately authorized, and the installed driver was started once; the owner confirmed NumberPad activation/usability but not all side effects.
- On 2026-10-20 the owner reported that the experimental `make gui-keyboard` GUI on the recorded GX650RX works well and visibly applies native levels `0..=3`: `0` turns the keyboard light off, `3` is brightest, and `1 < 2 < 3`. This is owner-reported physical behavior through the GUI, additional to the 2026-10-11 CLI `2 → 1 → 2` evidence above. No exact GUI action sequence, final level/trigger, captured readback, or observations of RGB, NumberPad, displays, hotkeys, daemon restarts, or session transitions accompanied the report. The earlier approval was for an attended bounded GUI `2 → 1 → 2` trial; do not infer authorization for other future tests or production readiness from this report. A separate read-only `duo-control status --json` check after the report observed the candidate at `3/3`, trigger `none`; the CLI still labels identity `unverified`. This snapshot is not the GUI's captured readback or proof of the test sequence or its final restoration.
- `asusctl --version` reported version 6.1.12 but also printed CLI help. `asusd --version` unexpectedly attempted to read `/etc/asusd/asusd.ron`, received permission denied, and panicked. Do not rerun that command as a version probe or infer daemon API compatibility from it.
- A previous Zed terminal snapshot resolved `/usr/bin/cargo` 1.65 and `/usr/bin/rustc` 1.63 because `~/.cargo/bin` was absent from `PATH`; this is not the project's supported build toolchain. The project now declares Rust 1.89 as its minimum and documents the validated development checks in the [project README](../README.md#development--testing). Software tests do not imply physical hardware acceptance.
- The target configuration, installed `asusd` version (6.1.12), current KDE/X11 session, product name (`Duo Control`), and Rust 1.89 minimum are recorded elsewhere in this inventory or the [project README](../README.md). The owner reports no external keyboard connected; combined with the ASUS N-Key identity and hardwired-port metadata, the observed device is the strong working candidate for the built-in keyboard. This is enough to identify the candidate for discussion, not an authoritative mapping or production writer allowlist. The approved low/med `asusctl` test and the separate Duo Control level-1 trial visibly dimmed the built-in keyboard and restored its starting setting. This closes the exact-unit visible-behavior gate only for those tested operations. The owner corrected the mistaken impression that NumberPad appeared active; no NumberPad-specific command was issued, and NumberPad state was not part of this trial. On closer inspection, the owner noticed no visible Duo-screen change during the keyboard-brightness trial. Separate X11 XRandR and manual KScreen tests confirmed the lower panel mapping; the later corrected Duo Control display-watchdog trial also completed one owner-confirmed three-second restore on that X11 session. RGB effects are unreported; no NumberPad state was verified during the brightness test. Production writer security and long-term coexistence remain open; a later GUI report above covers visible native levels `0..=3` but not these gates. Any further test requires its own specific approval and a clear rollback plan. Detailed GUI accessibility and Debian 13 packaging remain separate validation gates.

See the [implementation plan](zephyrus-duo-plan.md) for the staged safety and acceptance gates. Fixture-based software inventory is not additional hardware validation and does not broaden the owner-confirmed NumberPad observation or resolve the keyboard-backlight gates.
