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
