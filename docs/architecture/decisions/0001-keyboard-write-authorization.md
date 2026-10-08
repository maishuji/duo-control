# ADR 0001: Keyboard brightness write authorization

- **Status:** Accepted for now; owner selected read-only operation
- **Date:** 2026-10-08
- **Scope:** The recorded GX650RX on Debian 12 only; no family-wide support claim

## Context

The project currently supports read-only LED inventory and status. A library-only
`asusd` Aura adapter has fake-transport tests, but it is not connected to the CLI
and has not been tested against D-Bus or hardware. No setter has been invoked.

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

1. **Expose the existing `asusd` Aura setter.** This avoids adding a second
   brightness writer and uses the existing daemon interface, but gives callers
   the daemon's broader D-Bus capabilities. It does not provide property-specific
   authorization, is not yet validated on Debian, and retains the trigger race.
2. **Add a narrowly scoped privileged helper.** The helper could validate device
   identity, brightness bounds, trigger state, and caller authorization. It is
   not an effective security boundary while ordinary users can write the sysfs
   attribute directly; enforcing that boundary requires a separately reviewed
   and explicitly authorized system permission-policy change. Coexistence with
   `asusd` must also be resolved.
3. **Keep the application read-only.** This avoids selecting an unreviewed write
   boundary. It defers brightness control until the owner chooses and approves a
   viable authorization policy.

## Decision

For now, keep the application read-only. Leave the `asusd` adapter disconnected
from the CLI, and ship no brightness-setting command or privileged helper. Treat
the existing Aura property as a technical candidate, not as authorization to
expose its setter. This decision can be revisited after an authorization model is
reviewed and the security, identity, and coexistence questions below have answers.

This decision authorizes no D-Bus setter, sysfs write, permission change, service
restart, or hardware experiment.

## Required before reconsidering writes

- Before changing this read-only decision, the owner explicitly chooses whether
  to accept the broad existing `asusd` policy or authorize investigation of a
  scoped helper and the required system permission-policy change.
- Establish an allowlisted identity for the internal keyboard; the observed ASUS
  USB ID and HID keyboard interface do not distinguish it from every external
  ASUS keyboard.
- Resolve coexistence and ownership with the active `asusd`, including its
  lifecycle restoration behavior.
- Address the trigger-check race or document an acceptable concurrency policy.
- Review authorization, denial/cancellation, invalid IDs, bounds, device removal,
  and timeout behavior with fake services and a disposable D-Bus environment.
- Obtain separate owner approval for a bounded, reversible hardware test only
  after the preceding reviews pass.
