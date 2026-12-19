# Changelog

## [Unreleased]

## [0.1.0-alpha.1] - 2026-12-19

### Added

- First Duo Control desktop alpha for the ASUS ROG Zephyrus Duo GX650RX on Debian with KDE Plasma X11. Install from source with `make install` under `~/.local`; the installer adds a KDE launcher without requiring administrator access. Hardware operations still depend on the permissions and helpers documented in the [README](README.md).
- Shared overview and device pages for keyboard backlight, lower display brightness and power, and NumberPad. Preferences include theme, text size, start page, and optional window size memory.
- Session-only touchscreen routing preview for an active upper, lower, or external display, with a timed revert unless the user keeps the mapping.

### Fixed

- One mouse-wheel notch changes keyboard brightness by one level. Refresh waits for queued brightness edits instead of discarding them.

### Limitations

- Wayland and other ASUS models are outside this prerelease’s support scope. The existing read-only Debian package is a separate build profile; this source prerelease does not publish a Debian package.
