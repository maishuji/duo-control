# ASUS Duo model and hardware-surface matrix

This matrix tracks read-only evidence by exact model and hardware surface. An
observed interface is not a support claim: it does not establish that the
interface controls the intended physical component, that changes work, or that a
write path is safe. Evidence from one model must not be applied to another.

Last updated: 2026-11-18.

## Current inventory boundary (J9)

The [dated surface/session refresh](hardware-inventory.md#j9-surfacesession-inventory-refresh-2026-11-18)
records a changed GX650RX X11 layout: the two built-in outputs are shifted right
by 1920 pixels, and an additional `HDMI-1-0` output is connected. Historical
owner-confirmed two-output routing and display trials below remain valid only
for their recorded configurations. The new HDMI physical assignment and current
finger-routing destination await owner observation; J9 remains **75%, not
100%**. This is a read-only inventory gap, separate from J10's host action and
independent recovery gates.

Three known script shortcut components now report actions, assigned keys and
active state; the earlier empty-list result does not reproduce, and its cause
is unknown. Config persistence/registration is not proof of script execution
or survival across login. Wayland routing, stylus behavior and relative mode
remain unvalidated/unavailable in their explicitly separate scopes. No host
settings, input streams, services or sessions were changed by this refresh.

## Status meanings

- **Observed; unverified:** a candidate interface or device was observed, but its
  physical identity, visible behavior, or safe operation has not been validated.
- **Not investigated:** no model-specific behavior or usable interface has been
  established. Preliminary searches that find no relevant interface do not
  establish lack of support. This status does not mean the feature is unsupported.
- **Owner-confirmed; limited:** the owner confirmed operation on the recorded
  configuration during the recovery session, but detailed mapping, restoration,
  persistence, and broader acceptance tests remain incomplete. This is not a
  family-wide support claim or validation of a Duo Control write backend.
- **Hardware-validated:** a separately approved, controlled test demonstrated
  the recorded behavior with owner-observed results on the exact model and
  configuration. This status applies only to the behavior stated in that row; it does not imply
  family-wide support or validate any writer beyond the specifically named path
  and operation in the evidence.

## Matrix

| Exact model | Hardware surface | Evidence | Status |
| --- | --- | --- | --- |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Keyboard backlight | Debian 12, kernel 6.14.0: `asus::kbd_backlight` candidate, ASUS USB ID `0b05:19b6`, product `N-KEY Device`, HID interface, and `asus` driver. The owner confirms no external keyboard is connected (only a USB-C headset and wireless mouse). In approved `asusctl` testing, the owner visibly confirmed lower brightness after `asusctl -k low`; `asusctl -k med` restored the prior setting at level `2` with trigger `[none]`. In a separately approved Duo Control trial on 2026-10-11, the feature-gated Aura CLI changed native level `2 -> 1`; D-Bus and sysfs readback reported `1`, and the owner visibly confirmed dimming. The level was restored to `2`, trigger remained `[none]`, and the owner requested one repeat of the same transition before final restoration. This validates only the tested decrease/restoration behavior on this exact configuration through the named installed ASUS and Duo Control paths. The owner corrected a mistaken impression that NumberPad appeared active; no NumberPad-specific command was issued, and its state was not tested in this trial. The owner noticed no visible Duo-screen change during this keyboard-brightness trial; it did not test a Duo Control display operation, and RGB effects have not been reported. On 2026-10-20 the owner additionally reported that the opt-in keyboard GUI on this GX650RX works well at all native levels `0..=3`: `0` turns the light off, `3` is brightest, and `1 < 2 < 3`. No GUI action sequence, final level/trigger, captured readback, or side-effect observations were supplied; do not infer those checks passed or generalize to other models. Long-term hotkey/daemon coexistence and release readiness are not validated. See the [hardware inventory](hardware-inventory.md#keyboard-led-observations). | **Hardware-validated** |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Touchpad ASUS NumberPad | ASUS's [GX650RX Windows 11 support page](https://www.asus.com/es/supportonly/gx650rx/helpdesk_download/) lists ASUS NumberPad Driver V17.0.0.27 and V17.0.0.25. Both official driver records list `HID\ASUE140F&Col02`, and the shared GX650R(M/S/W/X) manual describes NumberPad usage. [Checksum-verified static package inspection](hardware-inventory.md#authorized-static-inspection-of-the-windows-package) confirms NumberPad `Col02`, companion Keyboard `Col04`, and GVL layout parameter declarations. A [static binary pass](hardware-inventory.md#static-binary-metadata-and-protocol-limits) found a companion `Col04` reference and driver/service interface clues, but recovered no verified protocol; no package content was executed. The local `ASUE140F:00 04F3:31F7` I²C-HID device exposes mouse-, touchpad-, and keyboard-named inputs; metadata alone does not establish an operational NumberPad. A [sysfs descriptor decode](hardware-inventory.md#hid-descriptor-structure-and-identifier-limits) confirms a standard Keyboard collection and structurally matching vendor Feature report, but neither establishes firmware behavior or Windows `Col02` mapping. The owner reports prior successful use on this unit under Windows and Debian, with a grid hidden while off. A [read-only regression check](hardware-inventory.md#owner-reported-operation-and-current-debian-regression) found the installed NumberPad user service failed, selecting `gx551` and hard-coding X display `:1` while the current session uses `:0`. An [authorized display-only drop-in](hardware-inventory.md#authorized-display-configuration-correction) now sets `:0`. A subsequent [authorized one-shot start](hardware-inventory.md#authorized-one-shot-service-start) of the existing driver succeeded: active/running, zero retries, unchanged `gx551`. The owner subsequently confirmed that long-touch activation works and NumberPad is usable; no XKB reset was required. A later check shows the runtime guard is no longer loaded and the packaged retry policy is effective. The original mismatch is a strengthened startup-regression lead, not a confirmed traceback; keyboard-layout causation is unproven. No NumberPad control was found in reviewed `asusctl` v6.1.12 interfaces. The owner subsequently reported that NumberPad “works perfectly” after the authorized manual-check instructions and read-only service/layout preflight on 2026-10-20. Record this as a successful overall manual check through the existing external driver, not independently measured key-by-key mapping or a Duo Control writer. Future-session persistence, suspend/resume, Windows/Linux collection equivalence, and safe new-writer control remain unvalidated. See the [touchpad investigation](hardware-inventory.md#touchpad-numberpad-investigation) and [upstream runtime safety review](hardware-inventory.md#upstream-runtime-review-and-remaining-gates); the pinned upstream runtime was not run; the installed older runtime was started only under the separately recorded authorization. See the [owner-confirmed recovery](hardware-inventory.md#owner-confirmed-numberpad-recovery). | **Owner-confirmed; limited** |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Duo secondary screen | In the recorded X11 session, `eDP` is primary at 3840×2400@120 and `DisplayPort-0` is the lower 3840×1100@60.02 output at `0,2400`. Authorized XRandR and manual KScreen tests established the physical mapping and restored the original layout. A later feature-gated Duo Control trial armed its detached watchdog, disabled `DisplayPort-0` for three seconds, restored saved mode `103` and position `0,2400`, and verified final KScreen readback with `eDP` still primary; the owner saw the lower panel return. The first Duo Control attempt exposed KScreen clearing disabled-output mode/position and required manual restoration; the corrected watchdog was fake-tested before the successful retry. This validates only that predecessor implementation's bounded operation on this exact X11 session. The current same-executable, worker-owned transaction has now passed one separately authorized three-second X11 trial on this exact GX650RX using a local release binary built with `packaged-display-writes` and pinned Debian helper paths. The owner saw the lower panel turn off and return; the watchdog reported successful restoration, and immediate KScreen readback matched mode `3840x1100@60.02`, position `0,2400`, with `eDP` still primary. This is limited to that operation and session; Wayland, other layouts/models, raw EDID mapping, lifecycle behavior, and release readiness remain unvalidated. The Debian 12 read-only package itself was installed temporarily and accepted for read-only help/inventory, then removed; a write-enabled `.deb` has been built, statically/fake-root validated, and temporarily installed on the target; installed help and read-only inventory passed, then removal was confirmed. The installed writer package also completed one separately authorized three-second `DisplayPort-0` X11 trial: the owner saw the panel turn off and return, and post-test readback matched baseline. This remains narrow exact-session evidence. On 2026-10-17, one separately authorized experimental GTK/X11 three-second trial on code `944e1aa` was owner-observed: the lower screen turned off and returned, and post-trial parsed KScreen JSON matched the original layout. The GUI process did not log a watchdog outcome; this establishes no persistent toggle or brightness capability. A clean Debian 12 container passed install/upgrade/purge; full clean-VM validation and broader hardware acceptance remain open. | **Hardware-validated** |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Lower-screen backlight | A separately authorized one-shot root-only `asus_screenpad` trial on 2026-10-17 changed requested/actual native level `92/92 -> 160/160 -> 92/92` for approximately three seconds; the owner saw the lower screen brighten. Independent readback confirmed ScreenPad `92/92` and main eDP backlight `12/12` after restoration. Only this transition on this unit is validated. The `0..235` reported range is not a tested safe GUI range; a normal-user writer, concurrent changes, other levels and failure recovery remain unverified. See [ScreenPad trial evidence](hardware-inventory.md#owner-observed-screenpad-backlight-trial-2026-10-17). | **Hardware-validated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Keyboard backlight | No model-specific evidence collected. | **Not investigated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Touchpad ASUS NumberPad | No model-specific evidence collected. | **Not investigated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Duo secondary screen | No model-specific evidence collected. | **Not investigated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Secondary-screen brightness capability | No exact panel technology, brightness interface, or model-specific behavior established. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Keyboard backlight | No exact model/configuration has been inventoried here. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Touchpad ASUS NumberPad | No exact model/configuration has been inventoried here. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Duo secondary screen | No exact model/configuration has been inventoried here. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Secondary-screen brightness capability | No exact model, panel technology, or brightness interface has been inventoried here. | **Not investigated** |

## How to extend this matrix

For every new row, record the exact product and board identifiers, OS and
kernel, evidence source and date, and limitations. Keep observations separate
from upstream mappings and owner-observed behavior. Do not change a row to
**hardware-validated** based only on a matching USB ID, a successful read, or
passing software tests. Follow the [implementation plan](zephyrus-duo-plan.md)
and its authorization gates before any hardware write or acceptance test.
