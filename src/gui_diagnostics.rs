//! Convert hardware observations to display text without submitting actions.
use duo_control::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState,
};
use duo_control::capabilities::{
    Availability, CapabilityReport, HostEvidence, Inventory, Reason, Surface as CapabilitySurface,
    SurfaceCapability, observations::observe_host,
};
use duo_control::display::{DisplayOutput, panel_backlight::PanelBacklightObservation};
use duo_control::input::TouchpadInventory;
use duo_control::numberpad_service::ServiceObservation;
use std::{io, path::Path};
pub(super) fn capability_summary(capability: &SurfaceCapability, host: &HostEvidence) -> String {
    let observation = match &capability.observation {
        Availability::Available => {
            "LED candidate observed; current built-in mapping not reverified by this inventory"
                .to_owned()
        }
        Availability::Unavailable(Reason::NotInvestigated) => "Not investigated".to_owned(),
        Availability::Unavailable(Reason::ModelUnverified) => {
            "Model not verified for this candidate; metadata only".to_owned()
        }
        Availability::Unavailable(Reason::Missing) => {
            "No candidates observed; support is unknown".to_owned()
        }
        Availability::Unavailable(Reason::Ambiguous) => {
            "Candidate selection ambiguous; metadata only".to_owned()
        }
        Availability::Unavailable(Reason::IdentityUnverified) => {
            "Candidate metadata only; association with this surface unverified".to_owned()
        }
        Availability::Unavailable(Reason::InventoryFailed(error)) => {
            format!("Inventory unavailable: {error}")
        }
        Availability::Unavailable(Reason::NotValidated) => "Observation not validated".to_owned(),
    };
    let historical_keyboard = if capability.surface == CapabilitySurface::KeyboardBrightness
        && host.manufacturer == "ASUSTeK COMPUTER INC."
        && host.product == "ROG Zephyrus Duo 16 GX650RX_GX650RX"
        && host.board == "GX650RX"
    {
        "\nProject record, one GX650RX unit: owner-confirmed 2 → 1 → 2 keyboard brightness via Duo Control/asusd (2026-10-11); earlier asusctl low/med trial also confirmed. Matching DMI does not prove this is the same unit or current LED. These tests are not a current writer approval, full-range test, or lifecycle acceptance."
    } else {
        ""
    };
    let action = if cfg!(feature = "experimental-writes")
        && capability.surface == CapabilitySurface::KeyboardBrightness
    {
        "Action: not validated by inventory alone; keyboard control rechecks the device and reports the observed level."
    } else {
        "Action: not validated in read-only foundation."
    };
    format!("Current inventory: {observation}.{historical_keyboard}\n{action}")
}

pub(super) fn snapshot_summary(surface: CapabilitySurface, inventory: Inventory) -> String {
    let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
    let host = observe_host(Path::new("/sys/class/dmi/id"), &session);
    let (host, host_error) = match host {
        Ok(host) => (host, None),
        Err(error) => (
            duo_control::capabilities::HostEvidence {
                manufacturer: String::new(),
                product: String::new(),
                board: String::new(),
                session,
            },
            Some(error.to_string()),
        ),
    };
    let report = CapabilityReport::new(host, [(surface, inventory)]);
    let detail = capability_summary(report.get(surface), &report.host);
    match host_error {
        Some(error) => format!("{detail} DMI unavailable: {error}"),
        None => detail,
    }
}

fn level_error(error: &LedReadError) -> String {
    match error {
        LedReadError::Io { attribute, source } => format!("cannot read {attribute}: {source}"),
        LedReadError::InvalidNumber(attribute) => format!("invalid {attribute} value"),
        LedReadError::InvalidRange(_) => "invalid native brightness range".into(),
        LedReadError::InvalidLevel(_) => "observed level outside native range".into(),
    }
}

fn trigger_error(error: &TriggerReadError) -> String {
    match error {
        TriggerReadError::Io(source) => format!("cannot read trigger: {source}"),
        TriggerReadError::InvalidFormat => "invalid trigger format".into(),
    }
}

pub(super) fn keyboard_text(result: io::Result<Vec<CandidateEvidence>>) -> String {
    match result {
        Err(error) => format!("Cannot read keyboard LEDs: {error}"),
        Ok(candidates) if candidates.is_empty() => "No keyboard LED candidates found.".into(),
        Ok(candidates) => {
            let count = candidates.len();
            let mut lines = vec![format!(
                "{count} candidate(s); current built-in mapping not reverified{}.",
                if count > 1 {
                    "; selection ambiguous"
                } else {
                    ""
                }
            )];
            for candidate in candidates {
                lines.push(candidate.name);
                lines.push(match candidate.level {
                    Ok(level) => format!("  Level: {} / {}", level.observed.value(), level.max),
                    Err(error) => format!("  Level unavailable: {}", level_error(&error)),
                });
                lines.push(match candidate.trigger {
                    Ok(TriggerState::Active(trigger)) => {
                        format!("  Trigger: {trigger}")
                    }
                    Ok(TriggerState::Missing) => "  Trigger attribute missing".into(),
                    Err(error) => format!("  Trigger unavailable: {}", trigger_error(&error)),
                });
                lines.push(match candidate.driver {
                    Ok(driver) => format!("  Driver: {driver}"),
                    Err(error) => format!("  Driver unavailable: {error}"),
                });
                lines.push(match candidate.usb_interface {
                    Ok(usb) => format!(
                        "  USB interface: {}:{} class {}/{}/{}",
                        usb.vendor_id,
                        usb.product_id,
                        usb.interface_class,
                        usb.interface_subclass,
                        usb.interface_protocol
                    ),
                    Err(error) => format!("  USB interface unavailable: {error}"),
                });
            }
            lines.join("\n")
        }
    }
}

pub(super) fn numberpad_service_text(result: &io::Result<Vec<ServiceObservation>>) -> String {
    let detail = match result {
        Err(error) => format!("External NumberPad service status unavailable: {error}"),
        Ok(services) if services.is_empty() => "No loaded NumberPad service instance observed in this user's systemd manager. It may be stopped, unloaded, or absent; this does not prove the driver is uninstalled.".into(),
        Ok(services) => {
            let mut lines = vec![if services.len() > 1 {
                "Multiple loaded NumberPad service instances; no owner selected.".to_owned()
            } else {
                "External NumberPad service".to_owned()
            }];
            for service in services {
                let state = match (service.active_state.as_str(), service.sub_state.as_str()) {
                    ("active", "running") => "Running".to_owned(),
                    ("inactive", _) => "Stopped".to_owned(),
                    ("failed", _) => "Failed".to_owned(),
                    (active, sub) => format!("{active}/{sub}"),
                };
                lines.push(format!("{}: {state} ({}/{})", service.unit, service.active_state, service.sub_state));
            }
            lines.join("\n")
        }
    };
    format!("{detail}\nService health only: pad activation and key output are not observed.")
}

pub(super) fn touchpad_text(result: io::Result<TouchpadInventory>) -> String {
    match result {
        Err(error) => format!("Cannot read touchpad metadata: {error}"),
        Ok(inventory) => {
            let mut lines = vec!["NumberPad state unverified by touchpad inventory.".to_owned()];
            if inventory.candidates.is_empty() {
                lines.push("No touchpad-name candidates found.".into());
            }
            for candidate in inventory.candidates {
                lines.push(format!("{}: {}", candidate.input, candidate.name));
                lines.push(match candidate.hid {
                    Ok(hid) => format!("  HID: {} ({}), driver {}", hid.name, hid.id, hid.driver),
                    Err(error) => format!("  HID metadata unavailable: {error}"),
                });
            }
            for issue in inventory.unreadable_inputs {
                lines.push(format!(
                    "{}: name unreadable: {}",
                    issue.input, issue.source
                ));
            }
            lines.join("\n")
        }
    }
}

pub(super) fn display_text(result: io::Result<Vec<DisplayOutput>>) -> String {
    match result {
        Err(error) => format!("KDE display inventory unavailable: {error}"),
        Ok(outputs) if outputs.is_empty() => "No display outputs reported by KScreen.".into(),
        Ok(outputs) => {
            let mut lines =
                vec!["KScreen connector names; physical Duo panel not selected.".to_owned()];
            for output in outputs {
                lines.push(format!(
                    "{}: {}, {}, {}",
                    output.name,
                    if output.connected {
                        "connected"
                    } else {
                        "disconnected"
                    },
                    if output.enabled {
                        "enabled"
                    } else {
                        "disabled"
                    },
                    if output.primary {
                        "primary"
                    } else {
                        "not primary"
                    },
                ));
                lines.push(match output.current_mode {
                    Some(mode) => format!(
                        "  Mode: {}×{} @ {:.2} Hz (session ID {})",
                        mode.width, mode.height, mode.refresh_rate_hz, mode.id
                    ),
                    None => "  No current mode".into(),
                });
                lines.push(format!(
                    "  Position: {},{}",
                    output.position.x, output.position.y
                ));
                lines.push(format!("  Priority: {}", output.priority));
                lines.push(format!("  Scale: {}", output.scale));
                lines.push(format!("  Rotation: {}", output.rotation));
                lines.push(format!(
                    "  Replication source: {}",
                    output.replication_source
                ));
                lines.push(format!(
                    "  Follow preferred mode: {}",
                    output.follow_preferred_mode
                ));
            }
            lines.join("\n")
        }
    }
}

pub(super) fn lower_output_summary(result: &io::Result<Vec<DisplayOutput>>) -> String {
    match result {
        Err(error) => {
            format!("KScreen layout unavailable: {error}. Cannot identify a lower output.")
        }
        Ok(outputs) => {
            let connected = outputs
                .iter()
                .filter(|output| output.connected)
                .map(|output| {
                    format!(
                        "{} ({}{})",
                        output.name,
                        if output.enabled {
                            "enabled"
                        } else {
                            "disabled"
                        },
                        if output.primary { ", primary" } else { "" },
                    )
                })
                .collect::<Vec<_>>();
            if connected.is_empty() {
                "No connected KScreen outputs observed. Cannot identify a lower output.".into()
            } else {
                format!(
                    "Connected KScreen outputs: {}. Connector names do not identify a physical panel; a timed trial requires owner confirmation of the mapping on this session.",
                    connected.join(", ")
                )
            }
        }
    }
}

pub(super) fn lower_brightness_text(
    result: io::Result<Option<PanelBacklightObservation>>,
) -> String {
    match result {
        Ok(Some(value)) => format!(
            "ScreenPad backlight candidate: requested {} / {}, actual {} / {} ({}). Lower-panel identity and write behavior unverified; brightness control unavailable.",
            value.brightness,
            value.max_brightness,
            value.actual_brightness,
            value.max_brightness,
            value.kind
        ),
        Ok(None) => "No ScreenPad backlight candidate; brightness control unavailable.".into(),
        Err(error) => format!(
            "Cannot read ScreenPad backlight candidate: {error}; brightness control unavailable."
        ),
    }
}

pub(super) fn keyboard_overview_text(result: &io::Result<Vec<CandidateEvidence>>) -> String {
    match result {
        Err(error) => format!("Keyboard inventory unavailable: {error}"),
        Ok(candidates) => match candidates.as_slice() {
            [] => "No keyboard LED candidate detected.".into(),
            [candidate] if candidate.name == "asus::kbd_backlight" => {
                match candidate.level.as_ref() {
                    Ok(level) => format!(
                        "Keyboard LED candidate · {} / {} · current readback",
                        level.observed.value(),
                        level.max
                    ),
                    Err(error) => format!(
                        "Keyboard LED candidate · level unavailable: {}",
                        level_error(error)
                    ),
                }
            }
            [_] => "Unrecognized keyboard LED candidate; control unavailable.".into(),
            _ => "Multiple keyboard LED candidates; control unavailable.".into(),
        },
    }
}
