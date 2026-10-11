#[cfg(feature = "experimental-display-writes")]
pub mod watchdog;

use serde_json::Value;
use std::io;
use std::process::Command;

/// One display output observed through the active KDE KScreen backend.
#[derive(Debug, Clone, PartialEq)]
pub struct DisplayOutput {
    /// Connector name reported by KScreen; it is not a cross-device identity.
    pub name: String,
    /// Whether KScreen reports the connector as physically connected.
    pub connected: bool,
    /// Whether KScreen reports the output as enabled in the current layout.
    pub enabled: bool,
    /// Whether KScreen marks this enabled output as primary.
    pub primary: bool,
    /// KScreen's current output priority; this is not a stable identifier.
    pub priority: u32,
    /// Current mode when KScreen reports a selected mode.
    pub current_mode: Option<DisplayMode>,
    /// Position in the current desktop layout, in pixels.
    pub position: DisplayPosition,
}

/// The current mode identifier and dimensions reported by KScreen.
#[derive(Debug, Clone, PartialEq)]
pub struct DisplayMode {
    /// Mode identifier from this KScreen inventory; not stable across sessions.
    pub id: String,
    /// Horizontal pixel count.
    pub width: u32,
    /// Vertical pixel count.
    pub height: u32,
    /// Refresh rate in hertz.
    pub refresh_rate_hz: f64,
}

/// An output's current position in the desktop layout, in pixels.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DisplayPosition {
    /// Horizontal position; layouts may use negative coordinates.
    pub x: i64,
    /// Vertical position; layouts may use negative coordinates.
    pub y: i64,
}

/// Query the current KScreen output inventory without changing the display layout.
pub fn inventory_displays() -> io::Result<Vec<DisplayOutput>> {
    let output = Command::new("kscreen-doctor")
        .arg("--json")
        .output()
        .map_err(|error| {
            io::Error::new(
                error.kind(),
                format!("cannot run kscreen-doctor --json: {error}"),
            )
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(io::Error::other(format!(
            "kscreen-doctor --json failed with {}: {}",
            output.status,
            stderr.trim()
        )));
    }

    parse_kscreen_outputs(&output.stdout)
}

fn parse_kscreen_outputs(bytes: &[u8]) -> io::Result<Vec<DisplayOutput>> {
    let value: Value = serde_json::from_slice(bytes)
        .map_err(|error| invalid_kscreen_data(format!("invalid JSON: {error}")))?;
    let outputs = value
        .get("outputs")
        .and_then(Value::as_array)
        .ok_or_else(|| invalid_kscreen_data("missing outputs array"))?;

    let mut parsed = outputs
        .iter()
        .map(parse_output)
        .collect::<io::Result<Vec<_>>>()?;
    parsed.sort_by(|left, right| left.name.cmp(&right.name));
    Ok(parsed)
}

fn parse_output(value: &Value) -> io::Result<DisplayOutput> {
    let name = string_field(value, "name")?.to_owned();
    let connected = bool_field(value, "connected")?;
    let enabled = bool_field(value, "enabled")?;
    let priority = value
        .get("priority")
        .and_then(Value::as_u64)
        .and_then(|value| u32::try_from(value).ok())
        .ok_or_else(|| invalid_kscreen_data("invalid output priority"))?;
    let position = value
        .get("pos")
        .ok_or_else(|| invalid_kscreen_data("missing output position"))?;
    let position = DisplayPosition {
        x: integer_field(position, "x")?,
        y: integer_field(position, "y")?,
    };
    let current_mode = parse_current_mode(value)?;

    Ok(DisplayOutput {
        name,
        connected,
        enabled,
        primary: enabled && priority == 1,
        priority,
        current_mode,
        position,
    })
}

fn parse_current_mode(output: &Value) -> io::Result<Option<DisplayMode>> {
    let current_mode_id = string_field(output, "currentModeId")?;
    if current_mode_id.is_empty() {
        return Ok(None);
    }

    let modes = output
        .get("modes")
        .and_then(Value::as_array)
        .ok_or_else(|| invalid_kscreen_data("missing modes array"))?;
    let mode = modes
        .iter()
        .find(|mode| mode.get("id").and_then(Value::as_str) == Some(current_mode_id))
        .ok_or_else(|| invalid_kscreen_data("current mode is not in the modes array"))?;
    let size = mode
        .get("size")
        .ok_or_else(|| invalid_kscreen_data("current mode is missing its size"))?;
    let width = positive_u32_field(size, "width")?;
    let height = positive_u32_field(size, "height")?;
    let refresh_rate_hz = mode
        .get("refreshRate")
        .and_then(Value::as_f64)
        .filter(|value| value.is_finite() && *value > 0.0)
        .ok_or_else(|| invalid_kscreen_data("invalid current mode refresh rate"))?;

    Ok(Some(DisplayMode {
        id: current_mode_id.to_owned(),
        width,
        height,
        refresh_rate_hz,
    }))
}

fn string_field<'a>(value: &'a Value, field: &str) -> io::Result<&'a str> {
    value
        .get(field)
        .and_then(Value::as_str)
        .ok_or_else(|| invalid_kscreen_data(format!("missing or invalid {field}")))
}

fn bool_field(value: &Value, field: &str) -> io::Result<bool> {
    value
        .get(field)
        .and_then(Value::as_bool)
        .ok_or_else(|| invalid_kscreen_data(format!("missing or invalid {field}")))
}

fn integer_field(value: &Value, field: &str) -> io::Result<i64> {
    value
        .get(field)
        .and_then(Value::as_i64)
        .ok_or_else(|| invalid_kscreen_data(format!("missing or invalid {field}")))
}

fn positive_u32_field(value: &Value, field: &str) -> io::Result<u32> {
    value
        .get(field)
        .and_then(Value::as_u64)
        .and_then(|value| u32::try_from(value).ok())
        .filter(|value| *value > 0)
        .ok_or_else(|| invalid_kscreen_data(format!("missing or invalid {field}")))
}

fn invalid_kscreen_data(message: impl Into<String>) -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        format!("invalid kscreen-doctor JSON: {}", message.into()),
    )
}

/// State needed to restore an output after a future, separately authorized disable operation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DisplayRestorePoint {
    /// KScreen connector name; this is not a stable identity across machines.
    pub name: String,
    /// Mode ID from the same KScreen session; rediscover it before any later operation.
    pub mode_id: String,
    /// Position in the current desktop layout.
    pub position: DisplayPosition,
}

/// Why an output cannot be safely planned for temporary disablement.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DisplayPlanError {
    /// No output has this connector name.
    OutputNotFound,
    /// More than one output has this connector name.
    AmbiguousOutput,
    /// KScreen does not report the output as connected.
    OutputDisconnected,
    /// KScreen does not report the output as enabled.
    OutputDisabled,
    /// The output is primary and must not be disabled.
    PrimaryOutput,
    /// Disabling it would leave no other active output.
    LastActiveOutput,
    /// KScreen does not report a current mode to restore.
    MissingCurrentMode,
}

/// Build a restore point only when the named output is safe to temporarily disable.
///
/// This function is pure: it does not invoke KScreen or change display settings.
pub fn plan_display_disable(
    outputs: &[DisplayOutput],
    output_name: &str,
) -> Result<DisplayRestorePoint, DisplayPlanError> {
    let mut matches = outputs.iter().filter(|output| output.name == output_name);
    let output = matches.next().ok_or(DisplayPlanError::OutputNotFound)?;
    if matches.next().is_some() {
        return Err(DisplayPlanError::AmbiguousOutput);
    }
    if !output.connected {
        return Err(DisplayPlanError::OutputDisconnected);
    }
    if !output.enabled {
        return Err(DisplayPlanError::OutputDisabled);
    }
    if output.primary {
        return Err(DisplayPlanError::PrimaryOutput);
    }
    if !outputs.iter().any(|other| {
        other.name != output_name
            && other.connected
            && other.enabled
            && other.current_mode.is_some()
    }) {
        return Err(DisplayPlanError::LastActiveOutput);
    }
    let mode = output
        .current_mode
        .as_ref()
        .ok_or(DisplayPlanError::MissingCurrentMode)?;

    Ok(DisplayRestorePoint {
        name: output.name.clone(),
        mode_id: mode.id.clone(),
        position: output.position,
    })
}

#[cfg(test)]
mod tests {
    use super::{
        DisplayMode, DisplayOutput, DisplayPlanError, DisplayPosition, DisplayRestorePoint,
        plan_display_disable,
    };

    fn output(name: &str, connected: bool, enabled: bool, primary: bool) -> DisplayOutput {
        DisplayOutput {
            name: name.to_owned(),
            connected,
            enabled,
            primary,
            priority: if primary { 1 } else { 2 },
            current_mode: (connected && enabled).then(|| DisplayMode {
                id: format!("mode-{name}"),
                width: 1920,
                height: 1080,
                refresh_rate_hz: 60.0,
            }),
            position: DisplayPosition { x: 0, y: 0 },
        }
    }

    fn typical_layout() -> Vec<DisplayOutput> {
        vec![
            output("eDP", true, true, true),
            output("DisplayPort-0", true, true, false),
        ]
    }

    #[test]
    fn plans_only_a_connected_enabled_non_primary_output_with_a_restore_mode() {
        let plan = plan_display_disable(&typical_layout(), "DisplayPort-0");

        assert_eq!(
            plan,
            Ok(DisplayRestorePoint {
                name: "DisplayPort-0".to_owned(),
                mode_id: "mode-DisplayPort-0".to_owned(),
                position: DisplayPosition { x: 0, y: 0 },
            })
        );
    }

    #[test]
    fn refuses_missing_ambiguous_disconnected_disabled_or_primary_outputs() {
        let layout = typical_layout();
        assert_eq!(
            plan_display_disable(&layout, "missing"),
            Err(DisplayPlanError::OutputNotFound)
        );

        let ambiguous = vec![
            output("eDP", true, true, true),
            output("DisplayPort-0", true, true, false),
            output("DisplayPort-0", true, true, false),
        ];
        assert_eq!(
            plan_display_disable(&ambiguous, "DisplayPort-0"),
            Err(DisplayPlanError::AmbiguousOutput)
        );

        let disconnected = vec![
            output("eDP", true, true, true),
            output("DisplayPort-0", false, false, false),
        ];
        assert_eq!(
            plan_display_disable(&disconnected, "DisplayPort-0"),
            Err(DisplayPlanError::OutputDisconnected)
        );

        let disabled = vec![
            output("eDP", true, true, true),
            output("DisplayPort-0", true, false, false),
        ];
        assert_eq!(
            plan_display_disable(&disabled, "DisplayPort-0"),
            Err(DisplayPlanError::OutputDisabled)
        );

        let primary = vec![
            output("eDP", true, true, false),
            output("DisplayPort-0", true, true, true),
        ];
        assert_eq!(
            plan_display_disable(&primary, "DisplayPort-0"),
            Err(DisplayPlanError::PrimaryOutput)
        );
    }

    #[test]
    fn refuses_to_disable_the_last_active_output_or_an_output_without_a_mode() {
        let only_output = vec![output("DisplayPort-0", true, true, false)];
        assert_eq!(
            plan_display_disable(&only_output, "DisplayPort-0"),
            Err(DisplayPlanError::LastActiveOutput)
        );

        let mut layout = typical_layout();
        layout[1].current_mode = None;
        assert_eq!(
            plan_display_disable(&layout, "DisplayPort-0"),
            Err(DisplayPlanError::MissingCurrentMode)
        );
    }
}
