# GX650RX Wayland NumberPad service investigation and recovery plan

This is a **read-only investigation and proposed procedure**, not instructions to
start a second driver or change the current system automatically. The existing
external driver is still the only intended owner of NumberPad contacts and
writes. No live Duo Control NumberPad toggle or Wayland hardware acceptance has
been established.

## Observed on 2026-10-27

- Session: KDE/KWin Wayland, `XDG_SESSION_TYPE=wayland`,
  `WAYLAND_DISPLAY=wayland-0`. The user systemd manager has those values and
  `DISPLAY=:1`. The installed script at
  `/usr/share/asus-numberpad-driver/numberpad.py` has SHA-256
  `c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f`,
  matching the [pinned source](numberpad-driver-integration.md#exact-source-and-license-provenance).
- `asus_numberpad_driver@maishuji.service` is `failed`, result `exit-code`,
  status `1`. The journal says `X11 detected but not connected succesfully to
  the display :0. Exiting`; repeated automatic restarts reached the unit start
  limit. This is **observed cause of the current service failure**, not proof
  that the driver will work when restarted under Wayland.
- The system unit at `/usr/lib/systemd/user/asus_numberpad_driver@.service`
  explicitly sets `XDG_SESSION_TYPE=x11`, `DISPLAY=:1`, `XAUTHORITY=...` and
  other session variables. Its user instance drop-in
  `~/.config/systemd/user/asus_numberpad_driver@maishuji.service.d/90-display-session.conf`
  overrides `DISPLAY=:0`. Those per-unit settings take precedence over the
  manager's Wayland variables; merely logging into Wayland cannot fix the unit.
- This is still a GX650RX according to DMI. Sysfs now shows the
  `04F3:31F7` touchpad at **event3** and its keyboard at **event4**. `event8`
  is a different `04F3:2A5A` device. Event numbers are ephemeral: these
  observations **must not** become a persistent selection or a claim that the
  old event8 identity still applies.
- KWin's read-only D-Bus metadata for event3 reports name
  `ASUE140F:00 04F3:31F7 Touchpad`, `sysName=event3`, `enabled=true`,
  `tapToClick=false`, and a read-only query through `qdbus` also returned
  `false`. This is one snapshot, not proof of a preserved preference or a
  successful tap-to-click transition.
- The driver source opens its selected `/dev/input/eventN` directly through
  `libevdev`; it also imports `pywayland` and has a compositor keymap listener.
  Both Python dependencies import in its installed virtualenv. A normal
  Wayland GUI's surface/focus restrictions therefore do **not** imply that the
  sole driver requires a new global compositor contact protocol.
- In mode 3 the original driver calls KWin `tapToClick` through `qdbus`, then
  also attempts XInput and synclient fallbacks. Its setter does not prove KWin
  readback or restore an externally changed preference atomically. A unit
  environment repair alone does **not** establish the requested policy of
  disabling tapping before activation and restoring it only after successful
  deactivation. Do not equate legacy behavior with the reviewed owner-bound
  integration.

## Ordered action plan

1. **Finish read-only preflight.** Immediately before any trial, recheck the
   session, unit/drop-in, pinned source hash, exact `04F3:31F7` device identity,
   KWin `sysName` and tap property. Inspect current service process and any
   other NumberPad/uinput writer. Stop on ambiguous ownership, device drift or
   unsupported KWin API. Do not open the event stream from a second process.
2. **Prepare a reversible single-owner change.** Record the exact system unit,
   instance drop-ins, user-manager environment, prior service result and KWin
   touchpad/tapping state. Preserve byte-for-byte copies of any files to be
   edited, their permissions and hashes in a private location. Review the
   [non-restoring rollback manifest](../packaging/rollback_manifest.py) and
   define a tested independent rollback route before changing the unit. Do not
   overwrite the vendor unit or use `systemctl --user set-environment` globally.
3. **Validate off-host first.** In a disposable runtime, prove the proposed
   per-instance Wayland environment (`XDG_SESSION_TYPE=wayland`, explicit
   `WAYLAND_DISPLAY`, valid user bus/runtime directory) is selected rather than
   X11. Exercise KWin property reads/acknowledgment, no NumLock synthesis,
   tap-to-click ordering, source pin, keymap change and lifecycle failure paths
   against fakes. Do not start the installed source with access to real I²C or
   input just to test environment parsing.
4. **Bounded target trial — separate authorization required.** Only when the
   owner has agreed to a service/physical touchpad trial, apply a narrowly
   scoped **user instance** environment override with a verified rollback,
   confirm the previous unit and any competing writer are stopped, and perform
   one observed start. Record unit status and logs, selected device identity,
   read-only KWin tapping/NumLock state, and observed touchpad behavior. Stop
   promptly on any uncertainty. Never run an unmodified legacy driver in
   parallel with the candidate or restart it repeatedly to test a toggle.
5. **Restore and accept separately.** Stop the trial owner, confirm its input
   resource and possible keys are retired, restore the exact prior unit/drop-in
   state and tap preference only under a confirmed ownership/readback contract,
   then verify service and touchpad behavior. If cleanup or key release is
   uncertain, keep the old resource retained and use the independent recovery
   route rather than retrying activation. The final Wayland gate also needs
   real keymap-change, contact, session-loss and recovery evidence on the
   selected lifetime; the current smoke uses private fake contacts.

**Stop conditions:** source/device/version drift; unknown or second writer;
missing recovery; uncertain tap-to-click or NumLock state; failed KWin property
readback; incomplete contact drain; non-retired owned keys; inability to
restore prior settings; compositor/session loss. No hardware transition has
been performed as part of this investigation.

## Evidence boundary

The observations above were made with read-only `systemctl --user show`/`cat`,
`journalctl --user`, sysfs metadata, KWin D-Bus property reads, installed
source inspection and the pinned-source SHA-256 check. The failed service was
**not** restarted; its unit/drop-in, tap-to-click, keymap and input devices were
**not** modified. The observed KWin keymap smoke and private-contact hybrid
smoke remain software evidence, not target-driver acceptance. See the
[implementation plan](numberpad-implementation-plan.md#8-optional-wayland-backend)
for the optional milestone's remaining gate.
