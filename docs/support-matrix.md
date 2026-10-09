# ASUS Duo model and hardware-surface matrix

This matrix tracks read-only evidence by exact model and hardware surface. An
observed interface is not a support claim: it does not establish that the
interface controls the intended physical component, that changes work, or that a
write path is safe. Evidence from one model must not be applied to another.

Last updated: 2026-10-09.

## Status meanings

- **Observed; unverified:** a candidate interface or device was observed, but its
  physical identity, visible behavior, or safe operation has not been validated.
- **Not investigated:** no model-specific evidence has been collected. This does
  not mean the feature is unsupported.
- **Hardware-validated:** reserved for a separately approved, controlled test
  with owner-observed behavior on the exact model and configuration. No entry
  currently has this status.

## Matrix

| Exact model | Hardware surface | Read-only evidence | Status |
| --- | --- | --- | --- |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Keyboard backlight | Debian 12, kernel 6.14.0: `asus::kbd_backlight` candidate, ASUS USB ID `0b05:19b6`, USB product `N-KEY Device`, HID interface, and `asus` driver. Upstream Linux v6.14 maps the ID to an ROG N-Key keyboard. Whether this device is the built-in keyboard is not proven; no visible brightness change has been tested. See the [hardware inventory](hardware-inventory.md#keyboard-led-observations). | **Observed; unverified** |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Numpad behavior | The `ASUE140F:00 04F3:31F7` input is classified by udev as an ASUS touchpad on I²C-HID. No NumberPad-specific input or control was identified; the standard keyboard NumLock indicator is not evidence of a touchpad NumberPad feature. “Numpad” remains undefined as physical keys, a touchpad feature, or another control surface. | **Not investigated** |
| ROG Zephyrus Duo 16 GX650RX (`GX650RX`) | Duo secondary screen | X11/KScreen reports active `eDP` at 3840×2400@120 and `DisplayPort-0` at 3840×1100@60, with the latter positioned below the primary output and reported as 340×100 mm. DRM reports `card0-DP-1` connected and enabled. This is consistent with a Duo secondary panel, but the connector has not been physically identified; no raw EDID was read and no display control was tested. | **Observed; unverified** |
| ASUS Zenbook Duo (exact SKU not recorded) | Keyboard backlight | No model-specific evidence collected. | **Not investigated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Numpad behavior | No model-specific evidence collected; behavior is not yet specified. | **Not investigated** |
| ASUS Zenbook Duo (exact SKU not recorded) | Duo secondary screen | No model-specific evidence collected. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Keyboard backlight | No exact model/configuration has been inventoried here. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Numpad behavior | No exact model/configuration has been inventoried here. | **Not investigated** |
| Other Zephyrus Duo variants (exact SKU not recorded) | Duo secondary screen | No exact model/configuration has been inventoried here. | **Not investigated** |

## How to extend this matrix

For every new row, record the exact product and board identifiers, OS and
kernel, evidence source and date, and limitations. Keep observations separate
from upstream mappings and owner-observed behavior. Do not change a row to
**hardware-validated** based only on a matching USB ID, a successful read, or
passing software tests. Follow the [implementation plan](zephyrus-duo-plan.md)
and its authorization gates before any hardware write or acceptance test.
