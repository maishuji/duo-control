# ADR 0001: Keyboard brightness write authorization

- **Status:** Accepted direction; `asusd` selected for v0.1, application enablement gated
- **Date:** 2026-10-11
- **Scope:** The recorded GX650RX on Debian 12 only; no family-wide support claim

## Desktop application update — 2026-12-19

The selected writer remains `asusd`. The inspection GUI cannot submit a brightness change. The keyboard trial requires a fresh confirmation and **Apply brightness**; the explicitly selected desktop alpha debounces direct edits, including wheel input. Both paths recheck the target before submitting. Readback and preference restoration are not requests. These interaction differences do not grant broader system authority or close the release gates below.

See [DA-01 and DA-03](../../prd/desktop-alpha.md#requirements-and-acceptance-criteria) and [ADR 0004](0004-desktop-ui-boundaries.md).

## Context

The default application remains read-only. The `asusd` Aura adapter now has
fake-transport and disposable-session-bus tests, and a non-default
`experimental-writes` Cargo feature exposes `brightness set`, `off`, and `on`
behind an additional `--experimental-write` opt-in. On 2026-10-11, one
separately approved Duo Control trial requested native level 1 from level 2;
the D-Bus result and sysfs readback agreed, the owner confirmed visible dimming,
and Duo Control restored level 2 with trigger `[none]`. The owner requested a
repeat after restoration; the same operation again read back correctly and was
visibly confirmed, followed by final restoration. This validates only that exact
level-1 decrease/restoration on the recorded unit. The owner later corrected a
mistaken impression that NumberPad had become active; no NumberPad-specific
command was issued, and its state was not tested in this trial. On closer
inspection, the owner noticed no visible Duo-screen change during the keyboard
brightness trial; it did not test a Duo Control display operation. A separate X11 XRandR test later confirmed the lower panel's mapping and manual
restoration. After this keyboard decision, a separately authorized feature-gated
Duo Control display trial narrowly validated a three-second restoration on that
X11 session; it does not broaden this keyboard authorization. RGB effects are
unreported.
Earlier bounded `asusctl -k low` then `asusctl -k med` tests separately validated
that installed ASUS path.

Read-only inspection found that the installed `asusd` Aura brightness property
uses the daemon's kernel LED path, but the installed system-bus policy grants
configured users broad access to the service rather than brightness-only access.
The daemon also restores state during lifecycle handling, and upstream v6.1.12
labels Debian unsupported. The observed sysfs brightness attribute is mode `0666`
on a read-write `/sys`, so a helper alone cannot prevent direct writes under the
current policy. The adapter's trigger read and subsequent setter are separate
operations and are not atomic against another trigger owner.

See the [hardware inventory](../../hardware-inventory.md#asus-daemon-d-bus-inspection)
for observations and evidence limits.

## Options

1. **Use the existing `asusd` Aura setter as the sole writer.** This avoids a
   competing writer and follows the hardware-validated installed path. Its system
   policy remains broader than brightness-only, upstream v6.1.12 labels Debian
   unsupported, and the trigger check/set sequence cannot be atomic.
2. **Add a narrowly scoped privileged helper.** The helper could validate device
   identity, brightness bounds, trigger state, and caller authorization. It is
   not an effective security boundary while ordinary users can write the sysfs
   attribute directly; enforcing that boundary requires a separately reviewed
   and explicitly authorized system permission-policy change. Coexistence with
   `asusd` must also be resolved.
3. **Keep the application permanently read-only.** This has the smallest attack
   surface but does not meet the selected product goal after the exact-host write
   path has been validated.

## Decision

Select the existing compatible `asusd` Aura D-Bus property as the **only** v0.1
write path. Continue shipping the current application as read-only until the
implementation gates below pass; selection of the architecture does not itself
authorize a hardware test or enable a product setter.

Duo Control will call the typed D-Bus adapter directly. It will not execute
`asusctl`, write sysfs, install/start/restart/reconfigure `asusd`, modify D-Bus or
sysfs permissions, add a helper, or fall back to another backend. The target's
existing broad `asusd` system-bus policy is accepted as an explicit deployment
prerequisite rather than misrepresented as brightness-only isolation. If that
boundary is unacceptable on another deployment, that deployment remains
read-only.

The blocking CLI has no cancellation command. A D-Bus timeout or process
interruption does not prove that the setter was canceled; users should treat the
result as uncertain, inspect read-only status, and decide manually rather than
automatically retrying. Signal-interruption behavior is not yet separately tested.

The helper option is rejected for v0.1 because it would compete with active
`asusd` and would not form an effective boundary while direct sysfs brightness is
world-writable. It may be reconsidered only in a later ADR that also replaces
`asusd` ownership and defines a reviewed system permission policy.

The non-default CLI feature remains unavailable in the default build and any
packaged release. One specifically approved exact-host trial contained two
level-1 decreases, each followed by restoration to level 2. This does not
complete adapter acceptance: RGB,
NumberPad, and display side effects have not been confirmed, and the broader
acceptance matrix remains outstanding. Disposable-bus tests do not grant
permission for further system-bus writes.

## Required before enabling Duo Control writes

- Enforce the exact GX650RX compatibility contract: DMI identity, exactly one
  `asus::kbd_backlight`, ASUS USB `0b05:19b6`, expected HID/driver ancestry,
  compatible Aura interface/properties, contiguous native levels, and trigger
  `none`. Dynamic USB device numbers locate the Aura object but are not identity.
- Perform fail-closed prechecks, one bounded D-Bus setter call, then read back the
  level and trigger. Report success only when the requested level is observed and
  the trigger remains `none`; never take over a trigger or retry automatically
  after uncertain completion.
- Accept the non-atomic trigger check/set race only for this exact low-impact
  configuration where no trigger owner is observed. Any active trigger, competing
  writer, post-write trigger change, or lifecycle restoration conflict is a hard
  stop that returns the product to read-only operation.
- Test denial/cancellation, invalid or hostile identity/path data, bounds, zero or
  multiple candidates, missing/malformed triggers, removal, timeout, daemon loss
  or restart, stale replies, readback mismatch, repeated commands, and absence of
  all sysfs/subprocess fallbacks with fakes and a disposable D-Bus service.
- Define stable CLI text/JSON outcomes and ensure write commands cannot accept a
  fixture/custom sysfs root. Read-only inventory/status must remain available
  when compatibility or authorization blocks control.
- **Partially completed:** after software/security review, the owner separately
  approved one bounded Duo Control trial containing two level-1 decreases from
  native level 2, each followed by restoration to level 2 on the exact GX650RX.
  Readback matched and the owner confirmed visible keyboard dimming. The owner corrected a mistaken impression that NumberPad
  appeared active; no NumberPad-specific command was issued, and its state was not
  tested in this trial. On closer inspection, the owner noticed no visible
  secondary-display change during that brightness trial; it did not test a Duo
  Control display operation. A separate X11 XRandR test later confirmed the lower
  panel's output mapping and restoration. A later, separately authorized
  feature-gated Duo Control display trial restored that lower panel after three
  seconds under X11; it does not broaden this keyboard authorization decision.
  RGB effects are unreported. No further write is authorized by either trial.
- Complete the broader native-level, hotkey, daemon lifecycle, suspend/resume, and
  AC/battery acceptance matrix before enabling writes in the default package.

## Consequences and stop conditions

- The first write-capable release supports one exact validated configuration, not
  the GX650 family and not generic ASUS keyboards.
- Headless, remote, CLI, and future GUI calls rely on the same existing D-Bus
  authorization; no bypassable application prompt is treated as a security wall.
- Unknown daemon/API compatibility, identity drift, ambiguity, trigger ownership,
  denial, timeout, service loss, or readback mismatch disables writes without a
  fallback writer.
- Packaging declares `asusd` an externally managed prerequisite and does not claim
  official Debian support. Failure to provide a truthful dependency/recovery path
  keeps packaged write support disabled.
- Any future direct-sysfs or privileged-helper proposal requires a new ADR and
  explicit authorization for the corresponding system policy changes.
