# Desktop Alpha 2: KDE shortcuts on X11

**Status: First command implementation available for review.** This is not a released feature or a hardware test report. See the [current desktop alpha](desktop-alpha.md) and [proposed shortcut architecture](../architecture/decisions/0005-desktop-shortcuts.md).

## Goal and first slice

Let a KDE Plasma user adjust ScreenPad brightness without opening the desktop window. KDE handles the key press and launches one command. Only the GUI binary built with `desktop-alpha` exposes this interface, installed as `duo-control-alpha`. The default CLI and inspection GUI stay unchanged. Wayland is out of scope.

## Opt-in setup

1. In a Plasma X11 session, locate the installed executable using the [desktop installation guide](../../README.md#desktop-alpha). Use its absolute path in KDE, not `~`, a shell variable or a bare executable name. Replace `/home/example` below with the actual home directory for a default installation.
2. Check help in a terminal first: `/home/example/.local/bin/duo-control-alpha --screenpad-brightness --help`. This must print usage without opening GTK, accessing hardware or requesting a write. Stop if the build does not show this help.
3. In KDE System Settings → Shortcuts, manually add a custom command for each desired direction. **These commands explicitly request hardware writes**, including when run from a terminal:

   ```text
   /home/example/.local/bin/duo-control-alpha --screenpad-brightness up
   /home/example/.local/bin/duo-control-alpha --screenpad-brightness down
   ```

4. Choose unused shortcuts in KDE. Remove the custom entries there to opt out. Neither installation nor the app creates, replaces or removes bindings. No privilege elevation, permission changes or new privileged services are part of setup.

## Acceptance criteria

Use fixtures for these checks. No target hardware validation is claimed.

- **Dispatch:** Accept only the three exact argument pairs above for this option. Reject missing values, aliases, different case, combined options and extra arguments without a write or GUI fallback. Preserve normal app launch without arguments.
- **Observation:** Acquire the shared lock before reading. Require fresh target and actual native levels to match and both to be in `10..235` inclusive. Missing, inconsistent or out-of-range readings fail without writing; never clamp invalid input.
- **Step:** Add or subtract 10 native units and clamp the result to the same range. Check `230 → 235` and `15 → 10`. At `235` going up or `10` going down, report the verified current level without writing.
- **Verification:** After a write, read both levels again. Only if both equal the requested result, print that native integer on stdout and exit successfully. On any failure, return nonzero with a diagnostic on stderr and no success value. Failed readback does not mean the device stayed unchanged. Inspect before retrying.
- **Contention:** Hold the lock from another command, GUI brightness action or display power operation. Expect an immediate busy failure, no write and no later replay. Repeated key presses need not produce one step each.

## Later work

Evaluate repeat coalescing, pending slider edits and visible feedback before expanding the action set. No shortcut settings, power shortcuts or automatic retries belong in this slice. See [ADR 0005](../architecture/decisions/0005-desktop-shortcuts.md) for the risks and alternatives.
