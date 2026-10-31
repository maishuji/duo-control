//! Injectable, read-only assembly of unverified X11 touch-routing evidence.
//!
//! This module does not start subprocesses, open input event streams or write
//! state. The separate host adapter runs bounded read-only commands; neither
//! module authenticates the caller's desktop session or permits a setter.

use std::io;

use super::sysfs::{BindError, Binding};
use super::{
    TouchDevice, TouchOutput, TouchProfile, TouchProperties, TouchRouteError, TouchRoutePreview,
    parse_touch_matrices, parse_xinput_identity, parse_xinput_touch_id, preview_touch_route,
};
use crate::display::DisplayOutput;

const FINGER_NAME: &str = "ELAN9009:00 04F3:2A5A";

/// Caller-provided session labels, not proof of X server or process membership.
#[derive(Debug, Clone, Copy)]
pub struct SessionContext<'a> {
    pub session_type: &'a str,
    pub session_id: &'a str,
    pub display: &'a str,
}

/// Read-only source of a single capture. Implementations must bind the props
/// response to the requested ephemeral ID; this interface cannot prove that.
/// A previous binding can be supplied to the sysfs reader to detect drift.
pub trait ObservationSource {
    fn xinput_list_short(&self) -> io::Result<String>;
    fn xinput_props(&self, id: u32) -> io::Result<String>;
    fn kscreen_outputs(&self) -> io::Result<Vec<DisplayOutput>>;
    fn bind_node(&self, node: &str, previous: Option<&Binding>) -> Result<Binding, BindError>;
}

/// Owned, explicitly UNVERIFIED snapshot. Neither matching labels nor matching
/// evidence authenticate the session/panel or authorize a future setter.
#[derive(Debug, Clone, PartialEq)]
pub struct UnverifiedTouchSnapshot {
    pub session_type: String,
    pub session_id: String,
    pub display: String,
    pub xinput_id: u32,
    pub device_node: String,
    pub binding: Binding,
    pub device: TouchDevice,
    pub kscreen_outputs: Vec<DisplayOutput>,
    pub outputs: [TouchOutput; 2],
    pub properties: TouchProperties,
    /// Inert suggested absolute profiles; neither is an application plan.
    pub lower_preview: TouchRoutePreview,
    pub upper_preview: TouchRoutePreview,
}

/// A failed read, invalid capture, or observable drift. No failure is a
/// permission to fall back to a guessed device or output.
#[derive(Debug)]
pub enum ObserveError {
    InvalidSession,
    Source(io::Error),
    Binding(BindError),
    Route(TouchRouteError),
    InconsistentSource,
    ChangedSincePreview,
}

/// Assemble a single read-only capture and, optionally, compare it to a prior
/// capture. Even an identical comparison does not prevent a later race.
pub fn observe_touch_route(
    source: &impl ObservationSource,
    session: SessionContext<'_>,
    previous: Option<&UnverifiedTouchSnapshot>,
) -> Result<UnverifiedTouchSnapshot, ObserveError> {
    if session.session_type != "x11"
        || session.session_id.trim().is_empty()
        || session.display.trim().is_empty()
    {
        return Err(ObserveError::InvalidSession);
    }
    let listing = source.xinput_list_short().map_err(ObserveError::Source)?;
    let id = parse_xinput_touch_id(&listing).map_err(ObserveError::Route)?;
    // The existing selector finds an ID by substring; also require its selected
    // pointer line to have the exact finger name, not a stylus/suffixed name.
    let id_field = format!("id={id}");
    let selected = listing.lines().filter(|line| {
        line.split_whitespace()
            .any(|field| field == id_field.as_str())
    });
    let mut selected = selected.peekable();
    let line = selected.next().ok_or(ObserveError::InconsistentSource)?;
    if selected.peek().is_some() {
        return Err(ObserveError::InconsistentSource);
    }
    let prefix = line
        .split_once(id_field.as_str())
        .ok_or(ObserveError::InconsistentSource)?
        .0;
    let name = prefix
        .trim()
        .trim_start_matches(|c: char| !c.is_alphanumeric())
        .trim();
    let fields: Vec<_> = line.split_whitespace().collect();
    if name != FINGER_NAME || !fields.contains(&"[slave") || !fields.contains(&"pointer") {
        return Err(ObserveError::InconsistentSource);
    }

    let props = source.xinput_props(id).map_err(ObserveError::Source)?;
    let (device_node, vendor, product) =
        parse_xinput_identity(&props).map_err(ObserveError::Route)?;
    if (vendor, product) != (0x04f3, 0x2a5a) {
        return Err(ObserveError::InconsistentSource);
    }
    let properties = parse_touch_matrices(&props).map_err(ObserveError::Route)?;
    let binding = source
        .bind_node(&device_node, previous.map(|capture| &capture.binding))
        .map_err(ObserveError::Binding)?;
    if binding.device_node.to_str() != Some(device_node.as_str())
        || !binding.node.is_char_device
        || (binding.major, binding.minor) != (binding.node.major, binding.node.minor)
    {
        return Err(ObserveError::InconsistentSource);
    }
    let kscreen_outputs = source.kscreen_outputs().map_err(ObserveError::Source)?;
    if kscreen_outputs
        .iter()
        .any(|output| !output.connected && output.enabled)
    {
        return Err(ObserveError::Route(TouchRouteError::UnsupportedLayout));
    }
    let connected_outputs: Vec<_> = kscreen_outputs
        .iter()
        .filter(|output| output.connected)
        .collect();
    if connected_outputs.len() != 2 {
        return Err(ObserveError::Route(TouchRouteError::UnsupportedLayout));
    }
    let mut projected = Vec::with_capacity(2);
    for output in connected_outputs {
        if !matches!(output.name.as_str(), "eDP" | "DisplayPort-0")
            || !output.connected
            || !output.enabled
            || output.replication_source != 0
            || output.primary != (output.name == "eDP")
            || (output.name == "eDP" && output.priority != 1)
            || (output.name == "DisplayPort-0" && output.priority == 1)
        {
            return Err(ObserveError::Route(TouchRouteError::UnsupportedLayout));
        }
        let mode = output
            .current_mode
            .as_ref()
            .ok_or(ObserveError::Route(TouchRouteError::UnsupportedLayout))?;
        if mode.id.is_empty()
            || mode.width == 0
            || mode.height == 0
            || !mode.refresh_rate_hz.is_finite()
            || mode.refresh_rate_hz <= 0.0
        {
            return Err(ObserveError::Route(TouchRouteError::UnsupportedLayout));
        }
        projected.push(TouchOutput {
            name: output.name.clone(),
            connected: output.connected,
            enabled: output.enabled,
            x: output.position.x,
            y: output.position.y,
            width: mode.width,
            height: mode.height,
            scale: output.scale,
            rotation: output.rotation,
        });
    }
    if projected[0].name == projected[1].name {
        return Err(ObserveError::Route(TouchRouteError::UnsupportedLayout));
    }
    let outputs: [TouchOutput; 2] = projected
        .try_into()
        .map_err(|_| ObserveError::Route(TouchRouteError::UnsupportedLayout))?;
    // Physical/finger are candidate labels derived from matching metadata, not
    // independent proof of the HID collection or any physical panel identity.
    let device = TouchDevice {
        name: FINGER_NAME.into(),
        vendor,
        product,
        physical: true,
        finger: true,
    };
    let lower_preview = preview_touch_route(
        TouchProfile::Lower,
        std::slice::from_ref(&device),
        &outputs,
        properties,
    )
    .map_err(ObserveError::Route)?
    .ok_or(ObserveError::InconsistentSource)?;
    let upper_preview = preview_touch_route(
        TouchProfile::Upper,
        std::slice::from_ref(&device),
        &outputs,
        properties,
    )
    .map_err(ObserveError::Route)?
    .ok_or(ObserveError::InconsistentSource)?;
    let snapshot = UnverifiedTouchSnapshot {
        session_type: session.session_type.into(),
        session_id: session.session_id.into(),
        display: session.display.into(),
        xinput_id: id,
        device_node,
        binding,
        device,
        kscreen_outputs,
        outputs,
        properties,
        lower_preview,
        upper_preview,
    };
    if previous.is_some_and(|prior| prior != &snapshot) {
        return Err(ObserveError::ChangedSincePreview);
    }
    Ok(snapshot)
}

#[cfg(test)]
mod tests {
    use super::super::sysfs::CharNode;
    use super::*;
    use crate::display::{DisplayMode, DisplayPosition};
    use std::path::PathBuf;

    struct Fake {
        list: String,
        props: String,
        outputs: Vec<DisplayOutput>,
        binding: Option<Binding>,
        fail_bind: bool,
    }

    impl ObservationSource for Fake {
        fn xinput_list_short(&self) -> io::Result<String> {
            Ok(self.list.clone())
        }
        fn xinput_props(&self, id: u32) -> io::Result<String> {
            if id != 22 {
                return Err(io::Error::other("unexpected id"));
            }
            Ok(self.props.clone())
        }
        fn kscreen_outputs(&self) -> io::Result<Vec<DisplayOutput>> {
            Ok(self.outputs.clone())
        }
        fn bind_node(&self, _: &str, previous: Option<&Binding>) -> Result<Binding, BindError> {
            if self.fail_bind {
                return Err(BindError::Mismatch);
            }
            let binding = self.binding.clone().ok_or(BindError::InvalidNode)?;
            if previous.is_some_and(|old| old != &binding) {
                return Err(BindError::Mismatch);
            }
            Ok(binding)
        }
    }

    fn session<'a>() -> SessionContext<'a> {
        SessionContext {
            session_type: "x11",
            session_id: "3",
            display: ":0",
        }
    }
    fn output(name: &str, y: i64, height: u32, primary: bool) -> DisplayOutput {
        DisplayOutput {
            name: name.into(),
            connected: true,
            enabled: true,
            primary,
            priority: if primary { 1 } else { 2 },
            scale: 1.0,
            rotation: 1,
            replication_source: 0,
            follow_preferred_mode: false,
            current_mode: Some(DisplayMode {
                id: "mode".into(),
                width: 3840,
                height,
                refresh_rate_hz: 60.0,
            }),
            position: DisplayPosition { x: 0, y },
        }
    }
    fn fake() -> Fake {
        let node = CharNode {
            is_char_device: true,
            filesystem_device: 1,
            inode: 42,
            major: 13,
            minor: 10,
        };
        Fake {
            list: "⎜ ↳ ELAN9009:00 04F3:2A5A id=22 [slave  pointer  (2)]\n".into(),
            props: "Device Node (300): \"/dev/input/event10\"\nDevice Product ID (301): 1267, 10842\nCoordinate Transformation Matrix (302): 1, 0, 0, 0, 1, 0, 0, 0, 1\nlibinput Calibration Matrix (303): 1, 0, 0, 0, 1, 0, 0, 0, 1\n".into(),
            outputs: vec![output("eDP", 0, 2400, true), output("DisplayPort-0", 2400, 1100, false)],
            binding: Some(Binding {
                device_node: PathBuf::from("/dev/input/event10"), node,
                major: 13, minor: 10, event_path: PathBuf::from("/sys/devices/event10"),
                event_filesystem_device: 1, event_inode: 41,
                input_filesystem_device: 1, input_inode: 40,
            }), fail_bind: false,
        }
    }

    #[test]
    fn assembles_owned_unverified_snapshot_with_inert_previews() {
        let source = fake();
        let first = observe_touch_route(&source, session(), None).expect("capture");
        assert_eq!(first.xinput_id, 22);
        assert_eq!(first.device_node, "/dev/input/event10");
        assert_eq!(first.upper_preview.output_name, "eDP");
        assert_eq!(first.lower_preview.output_name, "DisplayPort-0");
        assert_eq!(
            first.lower_preview.proposed.transformation.0[5],
            2400.0 / 3500.0
        );
        assert_eq!(
            observe_touch_route(&source, session(), Some(&first)).expect("same evidence"),
            first
        );
    }

    #[test]
    fn rejects_stylus_duplicate_and_foreign_finger_listings() {
        for list in [
            "↳ ELAN9009:00 04F3:2A5A Stylus id=22 [slave pointer (2)]",
            "↳ ELAN9009:00 04F3:2A5A id=22 [slave pointer (2)]\n↳ ELAN9009:00 04F3:2A5A id=23 [slave pointer (3)]",
            "↳ ELAN9009:00 04F3:2A5A id=22 [slave pointer (2)]\n↳ ELAN9009:00 04F3:2A5A id=22 [slave pointer (2)]",
            "↳ ELAN9009:00 04F3:9999 id=22 [slave pointer (2)]",
        ] {
            let mut source = fake();
            source.list = list.into();
            assert!(
                observe_touch_route(&source, session(), None).is_err(),
                "{list}"
            );
        }
    }

    #[test]
    fn rejects_foreign_product_node_drift_and_binding_error() {
        let mut source = fake();
        source.props = source.props.replace("1267, 10842", "1267, 10843");
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::InconsistentSource)
        ));
        let mut source = fake();
        source.binding.as_mut().expect("binding").device_node = "/dev/input/event11".into();
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::InconsistentSource)
        ));
        let mut source = fake();
        let first = observe_touch_route(&source, session(), None).expect("initial");
        source.binding.as_mut().expect("binding").node.inode += 1;
        assert!(matches!(
            observe_touch_route(&source, session(), Some(&first)),
            Err(ObserveError::Binding(BindError::Mismatch))
        ));
        source.fail_bind = true;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Binding(BindError::Mismatch))
        ));
    }

    #[test]
    fn rejects_invalid_matrices_and_drifting_or_extra_outputs() {
        let mut source = fake();
        source.props = source
            .props
            .replace("1, 0, 0, 0, 1, 0, 0, 0, 1", "NaN, 0, 0, 0, 1, 0, 0, 0, 1");
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::InvalidProperties))
        ));
        let mut source = fake();
        let first = observe_touch_route(&source, session(), None).expect("initial");
        source.outputs[1].position.y += 1;
        assert!(matches!(
            observe_touch_route(&source, session(), Some(&first)),
            Err(ObserveError::ChangedSincePreview)
        ));
        source.outputs.push(output("HDMI-A-1", 3500, 1080, false));
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
        source.outputs.pop();
        source.outputs[0].primary = false;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
        let mut source = fake();
        source.outputs[1].name = "eDP".into();
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
        let mut source = fake();
        source.outputs[1].current_mode = None;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
        let mut source = fake();
        source.outputs[1].connected = false;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
    }

    #[test]
    fn ignores_disconnected_kscreen_connectors_but_refuses_extra_connected_outputs() {
        let mut source = fake();
        let mut disconnected = output("HDMI-A-1", 0, 1080, false);
        disconnected.connected = false;
        disconnected.enabled = false;
        disconnected.current_mode = None;
        source.outputs.push(disconnected);
        let snapshot = observe_touch_route(&source, session(), None)
            .expect("disconnected connectors do not change active geometry");
        assert_eq!(snapshot.outputs.len(), 2);
        assert_eq!(snapshot.kscreen_outputs.len(), 3);
        source.outputs[2].enabled = true;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
        source.outputs[2].connected = true;
        assert!(matches!(
            observe_touch_route(&source, session(), None),
            Err(ObserveError::Route(TouchRouteError::UnsupportedLayout))
        ));
    }

    #[test]
    fn refuses_missing_or_non_x11_session_before_reading() {
        for session in [
            SessionContext {
                session_type: "wayland",
                ..session()
            },
            SessionContext {
                session_id: "  ",
                ..session()
            },
            SessionContext {
                display: "",
                ..session()
            },
        ] {
            assert!(matches!(
                observe_touch_route(&fake(), session, None),
                Err(ObserveError::InvalidSession)
            ));
        }
    }
}
