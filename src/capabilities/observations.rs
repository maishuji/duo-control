//! Translate existing read-only inventories into candidate snapshots, not supported controls.

use super::{Candidate, CapabilityReport, HostEvidence, Inventory, Surface};
use crate::backlight::sysfs::{CandidateEvidence, LedReadError};
use crate::display::DisplayOutput;
use crate::display::panel_backlight::PanelBacklightObservation;
use crate::input::TouchpadInventory;
use std::fs;
use std::io;
use std::path::Path;

/// Read DMI fields under a caller-supplied directory; no model or session is authenticated.
///
/// The directory must be trusted by the caller for any security-sensitive use;
/// this observation is for display only, never writer authorization.
pub fn observe_host(dmi: &Path, session: &str) -> io::Result<HostEvidence> {
    fn read(dmi: &Path, field: &str) -> io::Result<String> {
        let text = fs::read_to_string(dmi.join(field))?;
        let value = text.trim();
        if value.is_empty() || value.contains(['\r', '\n']) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid DMI {field}"),
            ));
        }
        Ok(value.to_owned())
    }
    Ok(HostEvidence {
        manufacturer: read(dmi, "sys_vendor")?,
        product: read(dmi, "product_name")?,
        board: read(dmi, "board_name")?,
        session: session.to_owned(),
    })
}

/// Summarize pre-existing read-only results without choosing a physical panel or writer.
///
/// Values are snapshots, not atomic across services or a guarantee of a working control.
pub fn report_from_inventories(
    host: HostEvidence,
    keyboard: &io::Result<Vec<CandidateEvidence>>,
    touchpads: &io::Result<TouchpadInventory>,
    displays: &io::Result<Vec<DisplayOutput>>,
    screenpad: &io::Result<Option<PanelBacklightObservation>>,
) -> CapabilityReport {
    let led = keyboard_inventory(keyboard);
    let touch = touchpad_inventory(touchpads);
    let layout = display_inventory(displays);
    let panel = screenpad_inventory(screenpad);
    CapabilityReport::new(
        host,
        [
            (Surface::KeyboardBrightness, led),
            (Surface::DisplayLayout, layout),
            (Surface::ScreenpadBrightness, panel),
            (Surface::NumberPad, touch),
        ],
    )
}

/// Preserve each keyboard candidate and its partial read errors without choosing a writer.
pub fn keyboard_inventory(keyboard: &io::Result<Vec<CandidateEvidence>>) -> Inventory {
    match keyboard {
        Ok(items) => Inventory::Candidates(
            items
                .iter()
                .map(|item| {
                    let level = item
                        .level
                        .as_ref()
                        .map(|value| {
                            format!("requested {} / {}", value.observed.value(), value.max)
                        })
                        .unwrap_or_else(|error| {
                            let reason = match error {
                                LedReadError::Io { attribute, source } => {
                                    format!("cannot read {attribute}: {source}")
                                }
                                LedReadError::InvalidNumber(attribute) => {
                                    format!("invalid {attribute} value")
                                }
                                LedReadError::InvalidRange(_) => {
                                    "invalid native brightness range".into()
                                }
                                LedReadError::InvalidLevel(_) => {
                                    "observed level outside native range".into()
                                }
                            };
                            format!("level unavailable: {reason}")
                        });
                    let driver = item
                        .driver
                        .as_ref()
                        .map(String::as_str)
                        .unwrap_or("driver unavailable");
                    Candidate {
                        identity: item.name.clone(),
                        evidence: format!("{level}; driver {driver}; LED identity unverified"),
                    }
                })
                .collect(),
        ),
        Err(error) => Inventory::Failed(error.to_string()),
    }
}

/// Treat unreadable input names as unresolved candidates, not as absence of a NumberPad.
pub fn touchpad_inventory(touchpads: &io::Result<TouchpadInventory>) -> Inventory {
    match touchpads {
        Ok(items) => {
            let mut candidates: Vec<Candidate> = items
                .candidates
                .iter()
                .map(|item| Candidate {
                    identity: item.input.clone(),
                    evidence: format!(
                        "{}; HID {}; NumberPad state unverified",
                        item.name,
                        item.hid
                            .as_ref()
                            .map(|hid| hid.id.as_str())
                            .unwrap_or("unavailable")
                    ),
                })
                .collect();
            candidates.extend(items.unreadable_inputs.iter().map(|issue| Candidate {
                identity: issue.input.clone(),
                evidence: format!("input name unreadable: {}", issue.source),
            }));
            Inventory::Candidates(candidates)
        }
        Err(error) => Inventory::Failed(error.to_string()),
    }
}

/// Keep connected KScreen outputs as candidates; none is identified as the lower panel.
pub fn display_inventory(displays: &io::Result<Vec<DisplayOutput>>) -> Inventory {
    match displays {
        Ok(items) => Inventory::Candidates(
            items
                .iter()
                .filter(|item| item.connected)
                .map(|item| Candidate {
                    identity: item.name.clone(),
                    evidence: format!(
                        "KScreen enabled={} primary={}; physical lower-panel mapping unverified",
                        item.enabled, item.primary
                    ),
                })
                .collect(),
        ),
        Err(error) => Inventory::Failed(error.to_string()),
    }
}

/// Preserve raw ScreenPad requested and actual values as a candidate, not a slider range.
pub fn screenpad_inventory(screenpad: &io::Result<Option<PanelBacklightObservation>>) -> Inventory {
    match screenpad {
        Ok(Some(value)) => Inventory::Candidates(vec![Candidate {
            identity: "asus_screenpad".into(),
            evidence: format!(
                "candidate requested {} / {}, actual {} / {}, type {}; panel identity unverified",
                value.brightness,
                value.max_brightness,
                value.actual_brightness,
                value.max_brightness,
                value.kind
            ),
        }]),
        Ok(None) => Inventory::Candidates(Vec::new()),
        Err(error) => Inventory::Failed(error.to_string()),
    }
}
