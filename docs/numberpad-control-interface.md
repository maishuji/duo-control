# NumberPad control-interface review

The existing external driver works on the recorded GX650RX, as confirmed by the
owner. Duo Control can show its loaded user-service state. The next integration
gate is a reliable **control interface**, not another basic hardware test.

## Installed source reviewed

Read-only inspection on 2026-10-20 examined
`/usr/share/asus-numberpad-driver/numberpad.py`, SHA-256:

```text
c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f
```

The service selects `gx551` and uses `numberpad_dev` in that directory. That
configuration file is writable by its owner; the Python driver is root-owned.
The inspected `scripts/calculator_toggle.sh` starts/closes a calculator; it is
not a NumberPad control endpoint and was not executed. This review imported or
executed no driver module, changed no setting, sent no input/device commands,
and did not restart the service.

A safe reproduction begins with source fingerprint and function locations:

```sh
sha256sum /usr/share/asus-numberpad-driver/numberpad.py
grep -n -E '^def (config_save|local_numlock_pressed|load_all_config_values|send_value_to_touchpad_via_i2c)|^class ConfigChangeHandler' /usr/share/asus-numberpad-driver/numberpad.py
```

Line references below apply only to this fingerprint, not all upstream versions.

## A watched file is not an acknowledged control API

| Source path | Observed behavior | Integration consequence |
| --- | --- | --- |
| `ConfigChangeHandler`, lines 2485–2497; watcher setup, 2631–2638 | Reloads the matching configuration basename after close-write/move events, unless the internal configuration lock is held. | An external `enabled` edit can cause a hardware-affecting action; it is not read-only status. Events can be skipped while the internal lock is held. |
| `load_all_config_values`, lines 1513 and 1559–1560 | Reads saved `enabled`; when it differs from in-memory `numlock`, invokes `local_numlock_pressed()`. | The file is both configuration and a possible request path, with no request identifier or per-request acknowledgment. |
| `local_numlock_pressed`, lines 1397–1437 | Changes in-memory mode and can emit global NumLock input before activation/deactivation. | A failed activation request can still affect input handling or global keyboard state. |
| `send_value_to_touchpad_via_i2c`, lines 631–640 | Logs transport exceptions without propagating failure to its caller. | Neither a saved flag nor a successful function return proves a hardware request succeeded. |
| `activate_numpad` / `deactivate_numpad`, lines 1336–1380 | Calls the transport and then records `enabled`; pointer mode 3 sets tapping to 0/1 rather than restoring a saved value. | Configuration readback is not physical activation readback or a general restoration guarantee. |
| `config_save`, lines 661–670 | Opens and rewrites the whole configuration, swallowing save errors. Its lock is process-local. | An external writer can race the running driver's saves and lose settings; there is no cross-process compare-and-set or transaction boundary. |

The inspected driver file exposes no verified D-Bus/socket request-and-result
service for pad control. The watched file may be a useful future integration
candidate, but the inspected behavior does not justify presenting a reliable
on/off switch. Stopping or restarting the service is not equivalent to toggling
the physical pad and is not a fallback control path.

## Decision and unblock conditions

Keep the current service-status view and leave the existing driver as the sole
owner. Do not add config-file writes, signal-based control, direct I²C/hidraw
fallbacks, or service restarts to the GUI as a shortcut.

A future integration must first establish, preferably in the existing driver:

1. A serialized, explicit desired-state request rather than a blind toggle.
2. An acknowledgment that preserves transport/desktop-setting failures and
   distinguishes requested, confirmed, and uncertain state.
3. Defined concurrent-config and user-gesture behavior, without losing settings.
4. Restoration ownership for pointer preferences, global NumLock effects, and
   held synthetic keys, including failure and shutdown paths.
5. Fake/disposable-environment tests and a separately bounded live acceptance
   path. Ordinary successful use does not prove these failure contracts.

A [fake-only controller prototype](numberpad-controller-prototype.md) now covers
serialized desired-state requests, generations, conservative uncertain outcomes
and revision-token tapping ownership. It provides no concrete backend or live
endpoint. Its atomic preference contract is an integration requirement, not a
capability established for the installed driver. No configuration or driver
source was changed by these tests.

The [driver integration workbench](numberpad-driver-integration.md) now verifies
exact upstream source/license provenance and prepares a private transport-error
candidate. Only three extracted definitions are tested against fakes; the
candidate is not a complete integration or a deployment artifact.

This remains a concrete blocker for **Duo Control-managed NumberPad activation**, not
an unsupported-device claim. The owner-confirmed external-driver usability and
read-only GUI service integration remain valid. Other work, such as optional
read-only GUI packaging, can proceed independently.

See [hardware evidence](hardware-inventory.md#numberpad-read-only-preflight-2026-10-20),
[the backend ownership decision](architecture/decisions/0003-duo-desktop-capabilities.md),
and [the roadmap](zephyrus-duo-plan.md#phase-5a--build-a-capability-driven-duo-desktop-foundation).
