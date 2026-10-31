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

The process cgroup was under `user@1000.service/.../plasma-plasmashell.service`, while logind reported the X11 session leader under `session-3.scope`. The environment's `XDG_SESSION_ID` can resolve a valid active session independently of whether the probing PID belongs to it. `/proc/self/sessionid` returned audit session ID `4`; it is not logind session ID `3`. Do not equate these values or treat the inherited environment as proof of process/session membership. This execution environment therefore did **not** demonstrate a reliable PID-to-logind-session binding. It remains unknown whether a normal packaged GUI process launched from this desktop has the same relationship or a distinct one.

## Consequence for a read-only collector

A collector can safely gather an **untrusted snapshot** by querying the X server it can connect to, resolving its device node through sysfs, and reading KScreen geometry. A successful XInput query proves only that the request reached an X server using the process's current display/authentication environment. It does not prove that this is the intended logind seat/session or that the named output is the physical lower panel. A successful `loginctl show-session "$XDG_SESSION_ID"` proves that the supplied session ID exists, not that the caller belongs to it. An `XDG_SESSION_ID`, `DISPLAY`, connector name, XInput ID, `/dev/input/eventN`, inode or EDID field alone is not a sufficient identity contract.

Keep any collector explicitly observational: label provenance as unverified, fail closed on missing/ambiguous/disagreeing captures, and do not expose it as write authorization. Before using session identity to authorize routing changes, demonstrate an exact process-to-session relationship on the installed GUI launch path and validate how X11 display authentication and KScreen are bound to that same session. If launch-path membership cannot be established, keep live routing unavailable rather than trusting inherited environment values.

## Safe next checks

1. On the normal desktop launch path, record the GUI PID, its cgroup and relevant session environment without exposing Xauthority contents.
2. Query logind `GetSessionByPID` for that exact PID and compare the returned session object with `XDG_SESSION_ID` and KScreen's reported display. Record both success and failure.
3. Repeat after logout/login and on a second local session if available; changing only `DISPLAY` or `XDG_SESSION_ID` must not make a mismatched session appear verified.
4. Keep all checks read-only. Do not move the app into a different systemd scope, alter authentication, or change input/display settings merely to make the query pass.

Related implementation: [inert touch-routing preview and device evidence](touch-routing-preview.md). The read-only result remains insufficient for the separate [independent recovery requirement](persistent-display-recovery-contract.md).
