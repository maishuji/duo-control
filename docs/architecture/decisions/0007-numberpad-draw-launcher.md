# ADR 0007: Launch NumberPad drawing as on-demand system services

- **Status:** Direction approved by the owner on 2027-01-01, for VM work only. Nothing here is implemented or authorized for installation.
- **Date:** 2027-01-01
- **Scope:** GX650RX, Debian 12 with systemd 252, KDE on X11

## Context

[ADR 0006](0006-numberpad-draw.md#j13c7d--loss-of-both-processes) contains the loss of the guardian and keeper in a VM. Its systemd units are test fixtures that run as root without a sandbox. A physical trial needs a real launcher: who may start drawing, which accounts hold the pad, what happens to the original driver, and how to get the pad back.

Read-only checks on the target found:

- The original driver is a **user** service. Lingering is off, so the user's service manager ends at logout.
- It uses pointer mode 3, in which it never grabs the pad. It also writes to the pad over I²C and to a virtual keyboard.
- The `input` group can read every keyboard. The desktop user is already in it, so programs running as that user can read keyboards and grab the pad today. This design does not fix that.
- The pad's Mouse and Touchpad nodes both claim the same `/dev/input/by-path` link. That link cannot identify the pad.
- An [evdev grab](https://github.com/torvalds/linux/blob/v6.14/drivers/input/evdev.c) sends events only to the client that holds it. The [VM tests](../../../tests/draw_evdev_guest.py) confirm this. Other open clients can still query contact state.

## Proposed decision

### 1. Two system services, started on demand

```mermaid
flowchart LR
    page["Drawing page"] -->|"start request"| guardian["Guardian"]
    guardian -->|"finger reports"| page
    guardian -->|"opens and grabs"| pad["NumberPad"]
    guardian -->|"shares open pad"| keeper["Keeper"]
    keeper -->|"stores copies"| systemd["systemd"]
```

| Process | Account | Access |
| --- | --- | --- |
| Guardian | `duo-draw-guardian` | The pad only, the system bus, and readable status files. |
| Keeper | `duo-draw-keeper` | No device. Receives the open pad from the guardian. Also needs the system bus, to check its stored copies, and readable status files. |
| Drawing page | Desktop user | One private socket for finger reports. |

System services survive logout. Neither starts at boot. Separate accounts stop one service from signalling or inspecting the other. Neither service gets I²C, `uinput`, display or network access. They never log or store contacts or ink.

Both services exit after each session, so the next request starts both again. The keeper must accept a connection only from the guardian's account, through a socket in a directory that only these two accounts can enter.

This changes the `Restart=always` setting in ADR 0006, which would restart a keeper that exits normally. Use `Restart=on-failure`, and add `RestartForceExitStatus=` for the signals that systemd treats as a clean exit. The keeper may exit normally only after release.

Before storing the pad, the keeper must clear old entries and confirm that the store is empty. The VM fixture checks only the final count. A leftover entry could therefore let it start drawing without a stored pad.

### 2. Open the right device

- Add a udev link that matches the pad's name and touchpad type, not its event number or `by-path` link.
- Check the opened node against the expected [device identity](../../../integrations/numberpad/source_identity.py). That module only describes an identity; the check is still to be written.
- Give the `input` group to the guardian alone. Use `DeviceAllow=` to limit it to the pad, and `DevicePolicy=closed`, which keeps `/dev/null` available.

Device limits apply when a file is opened, not when it is passed on. The keeper can therefore use the shared pad without device access.

### 3. Start and authenticate a session

The guardian owns a small D-Bus interface. It may be started by any request, but opens the pad only after [polkit](https://www.freedesktop.org/software/polkit/docs/latest/polkit.8.html) confirms an active local session. The policy file must name the guardian's account as its owner, or polkit refuses the check. The request carries no path, command or duration. The reply returns one end of a private socket to that caller only. This replaces the trusted parent and child assumed in ADR 0006.

The page renews a short lease over that socket. If it stops, drawing stops. The guardian must not renew its own lease, as the VM fixture does.

polkit proves an active session, not a click. Another program in the session could start drawing and receive finger positions. Allow one session at a time and require a pause between sessions, remembered outside the guardian process.

**Known limit:** these services cannot show a desktop message. If another program starts a session, the user may notice only that the pad stops moving the pointer.

### 4. Stop conditions

Cap the first trials at 30 seconds of drawing. Stop on Escape, focus loss or client exit. The guardian itself watches for screen lock, session change and suspend through logind. It asks logind to delay suspend while drawing ends, and never resumes a session. logind waits five seconds by default, so suspend can still begin while the pad is grabbed. A held finger still delays release.

systemd must kill a guardian that stops responding, using `WatchdogSec=`. Otherwise a frozen guardian keeps the pad blocked without limit, because its own time limit no longer runs. The keeper then takes over. Use `WatchdogSignal=SIGKILL`, because the default signal can leave a core dump containing finger positions. Set `LimitCORE=0` as well.

### 5. Recovery

- Stop both services from a text console with `sudo systemctl stop duo-draw-guardian duo-draw-keeper`. Do not use `restart`, which passes the stored pad to the new keeper.
- systemd stops the guardian first, then the keeper, so the timeouts add up. The VM values allow about 40 seconds. Use shorter ones for the trial. **The forced path has not been tested.**
- If a keeper cannot verify release, it keeps the pad. A replacement keeper must not retry, so this state must survive its restart. A full stop or a reboot clears it.
- If the pad disappears, drop every copy and go idle. The VM fixture would probably crash and restart in a loop here. Store the pad without `FDPOLL=0` so that systemd drops it after removal, keep that flag for the guardian's process handle, and add a restart delay.
- The keyboard and external mice are never grabbed.

### 6. Separate, removable package

Ship the services in their own Debian package. `make install` must not install or enable them. Removal stops both services before deleting files, accounts and rules. The first installation is a separate owner decision.

## Decision: the original driver

ADR 0006 prefers changing the driver so that one owner handles all modes (A). It rejects a second reader working in parallel (C).

| Option | Benefit | Problem |
| --- | --- | --- |
| A. Modify the driver | One owner decides every mode. | Highest cost. Each driver update needs another review. |
| B. Stop and restart the driver | No competing client while drawing. | A system service must control a user service. The driver's return to Pointer is unproven. |
| D. Leave the driver running and grab the pad | No driver change or restart. | The driver stays active and unaware. It cannot confirm that it is back in Pointer mode. |

**Decision: try D in a VM as a limited trial path. Keep A as the long-term preference.** D is option C plus an exclusive grab. It avoids the unproven restart, but it needs a much fuller VM than today's and relaxes several rules.

### Rules that D would change

These come from the [physical trial checklist](../../draw-physical-trial.md) and ADR 0006. The owner approved these replacements for the VM trial. Both documents must be updated before it starts.

| Current rule | Replacement under D |
| --- | --- |
| The original owner gives up control first. | It keeps running and receives no events. |
| The guardian holds the only device client. | The guardian and keeper share the only client that receives events. |
| Route input before legacy effects, including Num Lock. | Refuse or stop on Num Lock, as below. |
| Require a fresh Pointer acknowledgement after return. | Num Lock light off, driver setting `enabled = 0`, tap-to-click on, then observed movement and clicks. |
| Use a non-restarting run. | The keeper alone may restart, only to finish containment. |
| Install nothing and add no accounts or rules. | One reviewed package, approved separately. |

### Num Lock

The driver checks the system Num Lock light every half second. If it turns on, the driver enters numeric mode, lights the pad and turns tap-to-click off, even while the pad is grabbed. After drawing, the next touch could type digits. An edit to the driver's settings file can have the same effect, and installed system rules edit it when some USB keyboards are connected.

- The guardian checks the light that the driver uses through `/sys/class/leds`, without opening a keyboard. It also reads the driver's pointer mode and `enabled` setting. That setting is a hint, not proof.
- Refuse to start unless the pointer mode is 3 and numeric mode and Num Lock are off. Check again throughout the session.
- If either turns on, stop drawing and keep the pad blocked until both have been off for one second. Give up after ten seconds, and release after the lift. The page warns if it is still running. Otherwise, the lit pad is the only sign of numeric mode.
- The keeper applies the same wait, because the guardian may have died. A forced stop skips it.

Source review shows that turning Num Lock off returns the driver to Pointer. It always turns tap-to-click on. A user who had it off must turn it off again.

### Pass or fail

Reject D and continue with A if the VM cannot show all of the following. The accounts, package and recovery work would still apply to A.

- Turning Num Lock on or off during a session or its release never types a digit, except after the ten-second wait or a forced stop.
- The driver can crash, restart or reload its settings during drawing without gaining input.
- After release, one and two-finger gestures work in X11 and the driver. Other clients do not see the grabbed events, so they may remember the wrong finger slot.

## Order of work

Each step needs the previous one to pass.

1. Update ADR 0006 and the checklist to match this decision.
2. Fix the fixture: leftover stored entries, device removal, frozen guardian, forced stop, the unverified-release state, and a new request while the keeper is still draining.
3. Build a fuller VM with X11, D-Bus, logind, polkit and a fake Num Lock keyboard. The driver expects an I²C touchpad, so this needs a stub and a faked device listing. Record every substitute.
4. Test D there with both the pinned and installed driver versions. They differ in the Num Lock code.
5. Re-prove containment with the real accounts, device limits, logout, lock and simulated suspend.
6. Package the services, D-Bus interface and polkit rule. Install and remove them in the VM, then connect the Drawing page.
7. Separate approval for installation on the laptop, then the attended trial.

**The VM cannot prove** I²C effects, KDE tap settings, the real pad or real suspend. On resume, this pad's kernel driver releases all contacts itself. The guardian could mistake that for a real lift.

## Alternatives rejected

- **User services.** They end at logout, when containment is still needed.
- **Running as root or a setuid helper.** The services need one device, not full system access.
- **Giving the GUI the pad.** A crash or fault in the page would then control raw input and its release.
- **Starting at boot.** It adds risk while drawing is not in use.

## Owner decisions, 2027-01-01

1. Try D in a VM, with the rule changes listed above.
2. Limit drawing to 30 seconds per session for the first trials.
3. Require an active local session, but no password. Another program in that session could start drawing.
4. Keep Python for the services, because that code is already tested.

Installation and any use of the physical pad need separate approval.
