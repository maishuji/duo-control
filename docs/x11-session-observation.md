# X11 session identity: observation boundary

**Status: investigation, not a trusted session resolver.** This note records a read-only GX650RX/X11 investigation from 2026-10-31. It does not authorize an XInput setter, identify the physical panel, or prove that the current process owns the desktop session.

## Observed session and process evidence

The environment exposed `XDG_SESSION_TYPE=x11`, `XDG_SESSION_ID=3`, and `DISPLAY=:0`. A bounded read-only `loginctl show-session 3` query reported:

```text
Id=3
Seat=seat0
Display=:0
Remote=no
Leader=5427
Type=x11
Class=user
Active=yes
```

`xinput --list --short` and `xinput --list-props 22` succeeded against the current X11 display; the latter identified the ELAN finger candidate as XInput ID 22, `/dev/input/event10`, VID:PID `04f3:2a5a`, with captured matrices. A separate read-only sysfs check found event10 character-device major:minor `13:74`, matching `/sys/class/input/event10/dev`, and the ELAN input name. These are captures from this session, not stable IDs.

However, a bounded system-bus `org.freedesktop.login1.Manager.GetSessionByPID` query for the probing process failed:

```text
Call failed: PID ... does not belong to any known session
```

The process cgroup was under `user@1000.service/.../plasma-plasmashell.service`, while logind reported the X11 session leader under `session-3.scope`. The environment's `XDG_SESSION_ID` can resolve a valid active session independently of whether the probing PID belongs to it. `/proc/self/sessionid` returned audit session ID `4`; it is not logind session ID `3`. Do not equate these values or treat the inherited environment as proof of process/session membership. This execution environment therefore did **not** demonstrate a reliable PID-to-logind-session binding.

A follow-up read-only check on 2026-11-01 found that `GetSessionByPID` also rejects the already-running KDE user-service processes `plasmashell`, `kwin_x11` and `kded5`. Meanwhile, `loginctl show-session 3` still reported the local X11 session active on seat0 and `:0`. These PIDs are ephemeral. A normally packaged Duo Control GUI was not running, so its exact launch-path behavior remains unknown. On this KDE desktop, requiring `GetSessionByPID` to succeed for every GUI PID would exclude even core desktop processes; this cannot be the sole admission gate.

## Consequence for a read-only collector

A collector can safely gather an **untrusted snapshot** by querying the X server it can connect to, resolving its device node through sysfs, and reading KScreen geometry. A successful XInput query proves only that the request reached an X server using the process's current display/authentication environment. It does not prove that this is the intended logind seat/session or that the named output is the physical lower panel. A successful `loginctl show-session "$XDG_SESSION_ID"` proves that the supplied session ID exists, not that the caller belongs to it. An `XDG_SESSION_ID`, `DISPLAY`, connector name, XInput ID, `/dev/input/eventN`, inode or EDID field alone is not a sufficient identity contract.

Keep any collector explicitly observational: label provenance as unverified, fail closed on missing/ambiguous/disagreeing captures, and do not expose it as write authorization. Before using session identity to authorize routing changes, identify the X server reached by the installed GUI's authenticated connection and establish a trustworthy relationship between that server, the active local seat/session, the KScreen inventory and the physical input. Do not substitute inherited labels or a matching XInput ID for that proof. `GetSessionByPID` success is one possible signal, **not** a universal requirement or fallback to `GetSession(XDG_SESSION_ID)` on failure. If an alternative binding cannot be demonstrated, keep live routing unavailable.

## Safe next checks

1. On the normal desktop launch path, record the GUI PID, cgroup and relevant session labels without exposing Xauthority contents; check `GetSessionByPID` but treat failure as a documented outcome, not a reason to trust the labels instead.
2. Investigate whether the authenticated X11 connection can be bound to one local server and seat independently of environment text, and whether KScreen is reading that same server. Reject an ambiguous server, remote session or changed connection. This alternative contract is **not implemented or verified**.
3. Repeat across logout/login and a second local session when available; changing only `DISPLAY` or `XDG_SESSION_ID` must never make a mismatched session appear verified.
4. Keep checks read-only. Do not move app or KDE services into different systemd scopes, alter authentication, or change input/display settings merely to make a PID query pass.

Related implementation: [inert touch-routing preview and device evidence](touch-routing-preview.md). The read-only result remains insufficient for the separate [independent recovery requirement](persistent-display-recovery-contract.md).
