# Duo Control desktop alpha — Product requirements

Status: Draft for owner review · 2026-12-19

## Problem and outcome

A GX650RX user needs to adjust the laptop’s two displays, keyboard and NumberPad without switching between scripts and desktop tools. A control that cannot identify its target must explain why it is unavailable. A failed operation must not look like a confirmed change.

The first alpha is for the ROG Zephyrus Duo 16 GX650RX on Debian 12, KDE Plasma and X11. A successful daily-use session starts without hardware changes, offers direct adjustments and preserves interface preferences across restarts. A public release requires separate acceptance; an installed development build is not that evidence.

## Scope

- **Alpha 1:** overview, device pages, settings, per-user installation, keyboard and lower-screen brightness, display power, NumberPad and an attended touch-destination preview.
- **Later:** profiles, KDE shortcuts, optional startup and tray integration. Broader touch-routing acceptance requires separate multi-display, recovery and session-lifetime tests.
- **Not included:** Wayland, additional laptop models, relative touch navigation, stylus remapping, handwriting input, driver installation, privilege grants or automatic hardware profiles at startup.

## Requirements and acceptance criteria

| ID | Priority | Observable requirement | Acceptance check |
| --- | --- | --- | --- |
| DA-01 | Required | Opening a window, changing pages, restoring preferences and refreshing do not request hardware changes. | Start with saved preferences and a controllable test service. Observe no mutation. In the inspection build, confirm both NumberPad states have no write action. |
| DA-02 | Required | The overview and detail pages show the same state. Return to the app refreshes idle controls without discarding pending edits. | Change a setting externally, return to the window and compare both views. Request refresh twice during a brightness edit. Expect one refresh after the last write completes, with no lost edit. |
| DA-03 | Required | Keyboard levels 0–3 and ScreenPad levels 10–235 apply directly in the alpha. A wheel notch moves one keyboard level. | Traverse 0 → 1 → 2 → 3 and back. Edit during an outstanding write; the last edit wins without scrolling the page or resubmitting readback. |
| DA-04 | Required | A timed display trial and persistent power control are distinct. Ambiguous, overlapping or changed layouts are refused. | Request power during brightness debounce: expect a retry prompt, not a delayed shutdown. Test left-side HDMI, an occupied restore area and a concurrent request with fixtures. On the target, verify recovery from a failed operation without relying on the lower panel. |
| DA-05 | Required | A NumberPad request cannot silently switch backend. System Num Lock changes require explicit consent for each request. | Change service availability between observation and activation. Check refusal, external keyboard effects, driver disagreement and consent reset. Do not treat illumination as mode readback. |
| DA-06 | Preview | Route finger touches to an active upper, lower or external display for the current X11 session. | Check the centre and corners for each target, Keep, Revert, timeout and parent exit. On device replacement or external drift, refuse blind restoration and report uncertainty. |
| DA-07 | Required | Users can navigate by keyboard and change theme, text size, focus outline, starting page and window-size memory. | Check 75–150% text on both displays, system high contrast, invalid preferences and normal restart. Restoring a saved keyboard level requires a user action. |
| DA-08 | Required | User-local install, update and removal require no administrator access. | Validate launcher and icon in staging, preserve unrelated files and preferences, then launch from KDE on the target. |
| DA-09 | Required | Slow or failed hardware operations leave the UI responsive and explain uncertain results. | Simulate a stalled brightness helper, inventory worker failure and failed touch readback. Confirm a fresh inventory can start after failure. Do not retry writes automatically or permit a conflicting display change while a helper is known to be running. |

## Assumptions and open questions

The supported session already provides the necessary drivers, desktop tools and permissions. See [runtime requirements](../../README.md#desktop-alpha). The app cannot guarantee recovery after loss of the X server, device identity or external ownership. Verify these limits independently before distribution. The owner has reported working touch routing; that report does not establish the full DA-06 matrix.

See [ADR 0003](../architecture/decisions/0003-duo-desktop-capabilities.md) for capability selection and [ADR 0004](../architecture/decisions/0004-desktop-ui-boundaries.md) for implementation and verification boundaries.
