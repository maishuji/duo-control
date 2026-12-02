//! GX650RX/X11 touch-routing previews and read-only observations.
//! No host setter or application action is exposed.

pub mod checkpoint;
pub mod history_store;
pub mod host;
pub mod journal;
pub mod journal_owner;
pub mod observe;
pub mod owner_lock;
pub mod sysfs;
pub mod transition_record;
pub mod typed_record;

/// One requested lower-touchscreen routing behavior.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchProfile {
    /// Leave the session's current configuration untouched.
    System,
    /// Target the physical lower panel by absolute position.
    Lower,
    /// Target the physical upper panel by absolute position.
    Upper,
    /// Relative navigation has no verified implementation.
    Relative,
}

/// The exact XInput property hypothetically changed by one trial step.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchProperty {
    Calibration,
    Transformation,
}

/// A device candidate from a separately obtained X11 and physical-input inventory.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TouchDevice {
    pub name: String,
    pub vendor: u16,
    pub product: u16,
    pub physical: bool,
    pub finger: bool,
}

/// Current X11 output geometry, not a persistent panel identity.
#[derive(Debug, Clone, PartialEq)]
pub struct TouchOutput {
    pub name: String,
    pub connected: bool,
    pub enabled: bool,
    pub x: i64,
    pub y: i64,
    pub width: u32,
    pub height: u32,
    pub scale: f64,
    /// KScreen's unrotated rotation value is 1.
    pub rotation: u32,
}

/// Caller-supplied provenance for one captured read-only X11 observation.
/// Labels do not authenticate a server, device node or physical device.
#[derive(Debug, Clone, Copy)]
pub struct TouchObservation<'a> {
    /// Session/server label supplied by the caller.
    pub session: &'a str,
    /// Ephemeral XInput device ID; not sufficient on its own.
    pub xinput_id: u32,
    /// Device node reported for the selected device.
    pub device_node: &'a str,
    /// Stable-for-this-lifetime physical input identity supplied by the caller.
    pub lifetime: &'a str,
    /// One captured physical touch candidate.
    pub device: &'a TouchDevice,
    /// All captured output geometries.
    pub outputs: &'a [TouchOutput],
    /// Both captured XInput matrices.
    pub properties: TouchProperties,
}

/// Compare two caller-supplied captures before deriving an inert preview.
///
/// Equal labels and snapshots are not authentication or write authorization;
/// there is no host reader, recovery worker or atomic XInput transaction here.
pub fn preview_observed_touch_route(
    profile: TouchProfile,
    baseline: TouchObservation<'_>,
    fresh: TouchObservation<'_>,
) -> Result<Option<TouchRoutePreview>, TouchRouteError> {
    if baseline.session.trim().is_empty()
        || baseline.lifetime.trim().is_empty()
        || baseline.device_node.trim().is_empty()
        || baseline.xinput_id == 0
        || fresh.session != baseline.session
        || fresh.lifetime != baseline.lifetime
        || fresh.device_node != baseline.device_node
        || fresh.xinput_id != baseline.xinput_id
        || fresh.device != baseline.device
        || fresh.outputs != baseline.outputs
        || fresh.properties != baseline.properties
    {
        return Err(TouchRouteError::ChangedSincePreview);
    }
    preview_touch_route(
        profile,
        std::slice::from_ref(fresh.device),
        fresh.outputs,
        fresh.properties,
    )
}

/// Nine row-major values of an XInput coordinate or libinput calibration matrix.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TouchMatrix(pub [f64; 9]);

impl TouchMatrix {
    pub const IDENTITY: Self = Self([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]);
}

/// Current, separately read XInput properties. Never infer them from a script cache.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TouchProperties {
    pub calibration: TouchMatrix,
    pub transformation: TouchMatrix,
}

/// A preview, not permission to apply a setter or evidence of a safe rollback.
#[derive(Debug, Clone, PartialEq)]
pub struct TouchRoutePreview {
    pub device_name: String,
    pub output_name: String,
    pub device_snapshot: TouchDevice,
    pub output_snapshots: [TouchOutput; 2],
    pub before: TouchProperties,
    pub proposed: TouchProperties,
}

impl TouchRoutePreview {
    fn matches_snapshots(&self, device: &TouchDevice, outputs: &[TouchOutput]) -> bool {
        device == &self.device_snapshot
            && outputs.len() == 2
            && outputs.iter().find(|output| output.name == "eDP") == Some(&self.output_snapshots[0])
            && outputs.iter().find(|output| output.name == "DisplayPort-0")
                == Some(&self.output_snapshots[1])
    }

    /// Suggest only the previously observed value of the first property after
    /// a *confirmed* partial trial. A second setter that may have taken effect
    /// without a readback makes this path refuse. This method performs no write.
    pub fn conditional_partial_return(
        &self,
        property: TouchProperty,
        device: &TouchDevice,
        outputs: &[TouchOutput],
        observed_after: Option<TouchMatrix>,
        current: TouchProperties,
    ) -> Result<TouchMatrix, TouchRouteError> {
        if !self.matches_snapshots(device, outputs) {
            return Err(TouchRouteError::ChangedSincePreview);
        }
        let (saved, proposed, current_changed, other_saved, other_current) = match property {
            TouchProperty::Calibration => (
                self.before.calibration,
                self.proposed.calibration,
                current.calibration,
                self.before.transformation,
                current.transformation,
            ),
            TouchProperty::Transformation => (
                self.before.transformation,
                self.proposed.transformation,
                current.transformation,
                self.before.calibration,
                current.calibration,
            ),
        };
        if other_current != other_saved
            || !observed_after.is_some_and(|confirmed| {
                near_proposal(confirmed, proposed) && current_changed == confirmed
            })
        {
            return Err(TouchRouteError::UnownedMapping);
        }
        Ok(saved)
    }

    /// Suggest the old matrices only when a hypothetical trial's readbacks and
    /// input/output snapshots still match. Matching values do not prove ownership.
    /// Never writes.
    ///
    /// `observed_after` must be a separately confirmed effective readback after
    /// the trial; this does not authenticate its caller or prevent a race with
    /// another writer after the check. A live recovery owner is still required.
    pub fn conditional_return(
        &self,
        device: &TouchDevice,
        outputs: &[TouchOutput],
        observed_after: TouchProperties,
        current: TouchProperties,
    ) -> Result<TouchProperties, TouchRouteError> {
        if !self.matches_snapshots(device, outputs) {
            return Err(TouchRouteError::ChangedSincePreview);
        }

        if !near_proposal(observed_after.calibration, self.proposed.calibration)
            || !near_proposal(observed_after.transformation, self.proposed.transformation)
            || observed_after != current
        {
            return Err(TouchRouteError::UnownedMapping);
        }
        Ok(self.before)
    }
}

/// Why a preview cannot be derived from this exact GX650RX/X11 inventory.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchRouteError {
    UnsupportedProfile,
    AmbiguousDevice,
    UnsupportedLayout,
    InvalidProperties,
    ChangedSincePreview,
    UnownedMapping,
}

/// Preview an absolute mapping. No XInput call, state change, or restoration is performed.
pub fn preview_touch_route(
    profile: TouchProfile,
    devices: &[TouchDevice],
    outputs: &[TouchOutput],
    before: TouchProperties,
) -> Result<Option<TouchRoutePreview>, TouchRouteError> {
    let target_name = match profile {
        TouchProfile::System => return Ok(None),
        TouchProfile::Relative => return Err(TouchRouteError::UnsupportedProfile),
        TouchProfile::Lower => "DisplayPort-0",
        TouchProfile::Upper => "eDP",
    };

    // Selection by a name/VID:PID snapshot is sufficient for a preview, never
    // for authorizing an XInput write against a live, replaceable device.
    let candidates: Vec<_> = devices
        .iter()
        .filter(|device| {
            device.finger
                && (device.name == "ELAN9009:00 04F3:2A5A"
                    || (device.vendor == 0x04f3 && device.product == 0x2a5a))
        })
        .collect();
    let [device] = candidates.as_slice() else {
        return Err(TouchRouteError::AmbiguousDevice);
    };
    if !device.physical
        || device.name != "ELAN9009:00 04F3:2A5A"
        || device.vendor != 0x04f3
        || device.product != 0x2a5a
    {
        return Err(TouchRouteError::AmbiguousDevice);
    }

    if outputs.len() != 2 {
        return Err(TouchRouteError::UnsupportedLayout);
    }
    let [upper, lower] =
        ["eDP", "DisplayPort-0"].map(|name| outputs.iter().find(|output| output.name == name));
    let (Some(upper), Some(lower)) = (upper, lower) else {
        return Err(TouchRouteError::UnsupportedLayout);
    };
    if outputs.iter().any(|output| {
        !output.connected
            || !output.enabled
            || output.width == 0
            || output.height == 0
            || output.rotation != 1
            || output.scale != 1.0
    }) {
        return Err(TouchRouteError::UnsupportedLayout);
    }
    let upper_right = i128::from(upper.x) + i128::from(upper.width);
    let lower_right = i128::from(lower.x) + i128::from(lower.width);
    let upper_bottom = i128::from(upper.y) + i128::from(upper.height);
    if upper_bottom > i128::from(lower.y)
        || upper_right <= i128::from(lower.x)
        || lower_right <= i128::from(upper.x)
    {
        return Err(TouchRouteError::UnsupportedLayout);
    }
    let left = i128::from(upper.x).min(i128::from(lower.x));
    let top = i128::from(upper.y);
    let width = upper_right.max(lower_right) - left;
    let height = i128::from(lower.y) + i128::from(lower.height) - top;
    // Above the largest exactly representable f64 integer, converting desktop
    // offsets can silently change the preview's target coordinates.
    if width <= 0 || height <= 0 || width > (1_i128 << 53) || height > (1_i128 << 53) {
        return Err(TouchRouteError::UnsupportedLayout);
    }
    if !valid_matrix(before.calibration) || !valid_matrix(before.transformation) {
        return Err(TouchRouteError::InvalidProperties);
    }
    let target = if target_name == "eDP" { upper } else { lower };
    let proposed = TouchProperties {
        calibration: TouchMatrix::IDENTITY,
        transformation: TouchMatrix([
            f64::from(target.width) / width as f64,
            0.0,
            (i128::from(target.x) - left) as f64 / width as f64,
            0.0,
            f64::from(target.height) / height as f64,
            (i128::from(target.y) - top) as f64 / height as f64,
            0.0,
            0.0,
            1.0,
        ]),
    };
    Ok(Some(TouchRoutePreview {
        device_name: device.name.clone(),
        output_name: target_name.into(),
        device_snapshot: (*device).clone(),
        output_snapshots: [upper.clone(), lower.clone()],
        before,
        proposed,
    }))
}

fn near_proposal(actual: TouchMatrix, proposed: TouchMatrix) -> bool {
    valid_matrix(actual)
        && actual
            .0
            .iter()
            .zip(proposed.0)
            .all(|(actual, proposed)| (actual - proposed).abs() <= 0.000001)
}

fn valid_matrix(matrix: TouchMatrix) -> bool {
    let determinant = matrix.0[0] * matrix.0[4] - matrix.0[1] * matrix.0[3];
    matrix.0.iter().all(|value| value.is_finite())
        && matrix.0[6..] == [0.0, 0.0, 1.0]
        && determinant.is_finite()
        && determinant.abs() > f64::EPSILON
}

/// Find the unique finger-device XInput ID from `xinput --list --short` output.
/// A numeric ID is session-local evidence, never a persistent device identity.
pub fn parse_xinput_touch_id(snapshot: &str) -> Result<u32, TouchRouteError> {
    if snapshot.len() > 16_384 || snapshot.lines().count() > 128 {
        return Err(TouchRouteError::InvalidProperties);
    }
    let mut candidate = None;
    for line in snapshot.lines() {
        if !line.contains("ELAN9009:00 04F3:2A5A") {
            continue;
        }
        let fields: Vec<_> = line.split_whitespace().collect();
        if !fields.contains(&"[slave") || !fields.contains(&"pointer") {
            continue;
        }
        let ids: Vec<_> = fields
            .iter()
            .filter_map(|field| field.strip_prefix("id="))
            .collect();
        let [id] = ids.as_slice() else {
            return Err(TouchRouteError::InvalidProperties);
        };
        let id = id
            .parse::<u32>()
            .map_err(|_| TouchRouteError::InvalidProperties)?;
        if id == 0 || candidate.replace(id).is_some() {
            return Err(TouchRouteError::AmbiguousDevice);
        }
    }
    candidate.ok_or(TouchRouteError::AmbiguousDevice)
}

/// Parse the device node and VID:PID from a captured XInput property listing.
/// This neither identifies an active X server nor verifies the node in sysfs.
pub fn parse_xinput_identity(snapshot: &str) -> Result<(String, u16, u16), TouchRouteError> {
    if snapshot.len() > 16_384 || snapshot.lines().count() > 128 {
        return Err(TouchRouteError::InvalidProperties);
    }
    let mut node = None;
    let mut product = None;
    for line in snapshot.lines().map(str::trim) {
        let (remainder, slot) = if let Some(rest) = line.strip_prefix("Device Node (") {
            (rest, &mut node)
        } else if let Some(rest) = line.strip_prefix("Device Product ID (") {
            let value = parse_identity_property(rest)?;
            let (vendor, device) = value
                .split_once(',')
                .ok_or(TouchRouteError::InvalidProperties)?;
            let vendor = vendor
                .trim()
                .parse::<u16>()
                .map_err(|_| TouchRouteError::InvalidProperties)?;
            let device = device
                .trim()
                .parse::<u16>()
                .map_err(|_| TouchRouteError::InvalidProperties)?;
            if product.replace((vendor, device)).is_some() {
                return Err(TouchRouteError::InvalidProperties);
            }
            continue;
        } else {
            continue;
        };
        let value = parse_identity_property(remainder)?;
        let path = value
            .strip_prefix('"')
            .and_then(|s| s.strip_suffix('"'))
            .ok_or(TouchRouteError::InvalidProperties)?;
        let number = path
            .strip_prefix("/dev/input/event")
            .ok_or(TouchRouteError::InvalidProperties)?;
        if number.is_empty()
            || number.len() > 10
            || !number.bytes().all(|c| c.is_ascii_digit())
            || slot.replace(path.to_owned()).is_some()
        {
            return Err(TouchRouteError::InvalidProperties);
        }
    }
    let (vendor, device) = product.ok_or(TouchRouteError::InvalidProperties)?;
    Ok((
        node.ok_or(TouchRouteError::InvalidProperties)?,
        vendor,
        device,
    ))
}

fn parse_identity_property(text: &str) -> Result<&str, TouchRouteError> {
    let (id, value) = text
        .split_once("): ")
        .or_else(|| text.split_once("):\t"))
        .ok_or(TouchRouteError::InvalidProperties)?;
    if id.is_empty() || !id.bytes().all(|c| c.is_ascii_digit()) {
        return Err(TouchRouteError::InvalidProperties);
    }
    Ok(value.trim())
}

/// Parse both XInput matrix properties from one captured `xinput --list-props` response.
///
/// This parser does not query the X server or identify a live device. A caller
/// must independently bind its captured response to the selected X11 session.
pub fn parse_touch_matrices(snapshot: &str) -> Result<TouchProperties, TouchRouteError> {
    if snapshot.len() > 16_384 || snapshot.lines().count() > 128 {
        return Err(TouchRouteError::InvalidProperties);
    }
    let mut transformation = None;
    let mut calibration = None;
    for line in snapshot.lines() {
        let line = line.trim();
        // XInput commonly reports a separate default; it is not live readback.
        if line.starts_with("libinput Calibration Matrix Default (") {
            continue;
        }
        let (prefix, slot) =
            if let Some(prefix) = line.strip_prefix("Coordinate Transformation Matrix") {
                (prefix, &mut transformation)
            } else if let Some(prefix) = line.strip_prefix("libinput Calibration Matrix") {
                (prefix, &mut calibration)
            } else {
                continue;
            };
        if slot.is_some() {
            return Err(TouchRouteError::InvalidProperties);
        }
        let (property_id, numbers) = prefix
            .strip_prefix(" (")
            .and_then(|suffix| suffix.split_once("):"))
            .ok_or(TouchRouteError::InvalidProperties)?;
        if property_id.is_empty() || !property_id.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(TouchRouteError::InvalidProperties);
        }
        let values: Vec<f64> = numbers
            .split(',')
            .map(|value| {
                value
                    .trim()
                    .parse::<f64>()
                    .map_err(|_| TouchRouteError::InvalidProperties)
            })
            .collect::<Result<_, _>>()?;
        let values: [f64; 9] = values
            .try_into()
            .map_err(|_| TouchRouteError::InvalidProperties)?;
        let matrix = TouchMatrix(values);
        if !valid_matrix(matrix) {
            return Err(TouchRouteError::InvalidProperties);
        }
        *slot = Some(matrix);
    }
    Ok(TouchProperties {
        calibration: calibration.ok_or(TouchRouteError::InvalidProperties)?,
        transformation: transformation.ok_or(TouchRouteError::InvalidProperties)?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn device() -> TouchDevice {
        TouchDevice {
            name: "ELAN9009:00 04F3:2A5A".into(),
            vendor: 0x04f3,
            product: 0x2a5a,
            physical: true,
            finger: true,
        }
    }

    fn outputs() -> Vec<TouchOutput> {
        vec![
            TouchOutput {
                name: "eDP".into(),
                connected: true,
                enabled: true,
                x: 0,
                y: 0,
                width: 3840,
                height: 2400,
                scale: 1.0,
                rotation: 1,
            },
            TouchOutput {
                name: "DisplayPort-0".into(),
                connected: true,
                enabled: true,
                x: 0,
                y: 2400,
                width: 3840,
                height: 1100,
                scale: 1.0,
                rotation: 1,
            },
        ]
    }

    fn before() -> TouchProperties {
        TouchProperties {
            calibration: TouchMatrix([1.0, 0.0, 0.0, 0.0, 0.685714, 0.0, 0.0, 0.0, 1.0]),
            transformation: TouchMatrix::IDENTITY,
        }
    }

    fn observation<'a>(
        device: &'a TouchDevice,
        outputs: &'a [TouchOutput],
    ) -> TouchObservation<'a> {
        TouchObservation {
            session: "x11-session-a",
            xinput_id: 17,
            device_node: "/dev/input/event8",
            lifetime: "physical-kobject-a",
            device,
            outputs,
            properties: before(),
        }
    }

    #[test]
    fn captured_xinput_list_selects_unique_finger_slave_pointer_id() {
        let listing = "⎜ ↳ ELAN9009:00 04F3:2A5A id=22 [slave pointer (2)]\n↳ ELAN9009:00 04F3:2A5A Stylus id=23 [slave keyboard (3)]\n";
        assert_eq!(parse_xinput_touch_id(listing), Ok(22));
        assert_eq!(
            parse_xinput_touch_id("↳ ELAN9009:00 04F3:2A5A Stylus id=23 [slave keyboard (3)]"),
            Err(TouchRouteError::AmbiguousDevice)
        );
        assert_eq!(
            parse_xinput_touch_id(
                "↳ ELAN9009:00 04F3:2A5A id=22 [slave pointer (2)]\n↳ ELAN9009:00 04F3:2A5A id=24 [slave pointer (4)]"
            ),
            Err(TouchRouteError::AmbiguousDevice)
        );
    }

    #[test]
    fn captured_xinput_properties_report_node_and_decimal_vid_pid() {
        let snapshot =
            "Device Node (321):\t\"/dev/input/event10\"\nDevice Product ID (322):\t1267, 10842\n";
        assert_eq!(
            parse_xinput_identity(snapshot),
            Ok(("/dev/input/event10".into(), 0x04f3, 0x2a5a))
        );
    }

    #[test]
    fn captured_identity_refuses_duplicate_missing_or_malformed_properties() {
        let node = "Device Node (321): \"/dev/input/event10\"\n";
        let ids = "Device Product ID (322): 1267, 10842\n";
        for snapshot in [
            node.to_owned(),
            ids.to_owned(),
            format!("{node}{node}{ids}"),
            format!("{node}{ids}{ids}"),
            format!("{node}Device Product ID (322): 1267, 99999"),
            format!("Device Node (321): \"/tmp/fake\"\n{ids}"),
            format!("Device Node (321): \"/dev/input/event10\" trailing\n{ids}"),
        ] {
            assert_eq!(
                parse_xinput_identity(&snapshot),
                Err(TouchRouteError::InvalidProperties)
            );
        }
    }

    #[test]
    fn stable_captured_identity_can_produce_only_an_inert_preview() {
        let device = device();
        let outputs = outputs();
        let seen = observation(&device, &outputs);
        let preview = preview_observed_touch_route(TouchProfile::Lower, seen, seen)
            .expect("matching observations")
            .expect("absolute preview");
        assert_eq!(preview.output_name, "DisplayPort-0");
    }

    #[test]
    fn captured_identity_refuses_reused_xinput_id_and_session_or_property_drift() {
        let device = device();
        let outputs = outputs();
        let seen = observation(&device, &outputs);
        for changed in [
            TouchObservation {
                lifetime: "replacement",
                ..seen
            },
            TouchObservation {
                session: "other-session",
                ..seen
            },
            TouchObservation {
                device_node: "/dev/input/event9",
                ..seen
            },
            TouchObservation {
                properties: TouchProperties {
                    calibration: TouchMatrix::IDENTITY,
                    ..seen.properties
                },
                ..seen
            },
        ] {
            assert_eq!(
                preview_observed_touch_route(TouchProfile::Upper, seen, changed),
                Err(TouchRouteError::ChangedSincePreview)
            );
        }
    }

    #[test]
    fn captured_observation_refuses_missing_provenance_and_layout_change() {
        let device = device();
        let outputs = outputs();
        let baseline = observation(&device, &outputs);
        for invalid in [
            TouchObservation {
                session: "",
                ..baseline
            },
            TouchObservation {
                session: " \t ",
                ..baseline
            },
            TouchObservation {
                lifetime: " \t ",
                ..baseline
            },
            TouchObservation {
                device_node: " \t ",
                ..baseline
            },
            TouchObservation {
                lifetime: "",
                ..baseline
            },
            TouchObservation {
                device_node: "",
                ..baseline
            },
            TouchObservation {
                xinput_id: 0,
                ..baseline
            },
        ] {
            assert_eq!(
                preview_observed_touch_route(TouchProfile::Lower, invalid, invalid),
                Err(TouchRouteError::ChangedSincePreview)
            );
        }
        let mut changed_outputs = outputs.clone();
        changed_outputs[1].y += 1;
        assert_eq!(
            preview_observed_touch_route(
                TouchProfile::Lower,
                baseline,
                observation(&device, &changed_outputs)
            ),
            Err(TouchRouteError::ChangedSincePreview)
        );
        let mut changed_device = device.clone();
        changed_device.finger = false;
        assert_eq!(
            preview_observed_touch_route(
                TouchProfile::Lower,
                baseline,
                observation(&changed_device, &outputs)
            ),
            Err(TouchRouteError::ChangedSincePreview)
        );
    }

    #[test]
    fn gx650rx_absolute_profiles_preserve_each_target_corner() {
        for (profile, target, scale_y, offset_y) in [
            (TouchProfile::Upper, "eDP", 2400.0 / 3500.0, 0.0),
            (
                TouchProfile::Lower,
                "DisplayPort-0",
                1100.0 / 3500.0,
                2400.0 / 3500.0,
            ),
        ] {
            let plan = preview_touch_route(profile, &[device()], &outputs(), before())
                .expect("valid layout")
                .expect("absolute plan");
            assert_eq!(plan.output_name, target);
            assert_eq!(plan.before, before());
            assert_eq!(plan.proposed.calibration, TouchMatrix::IDENTITY);
            let matrix = plan.proposed.transformation.0;
            assert_eq!(matrix[0], 1.0);
            assert!((matrix[4] - scale_y).abs() < 1e-12);
            assert!((matrix[5] - offset_y).abs() < 1e-12);
        }
    }

    #[test]
    fn no_op_and_relative_do_not_create_a_write_preview() {
        assert_eq!(
            preview_touch_route(TouchProfile::System, &[], &[], before()),
            Ok(None)
        );
        assert_eq!(
            preview_touch_route(TouchProfile::Relative, &[device()], &outputs(), before()),
            Err(TouchRouteError::UnsupportedProfile)
        );
    }

    #[test]
    fn refuses_ambiguous_device_and_unsupported_geometry() {
        let d = device();
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[d.clone(), d], &outputs(), before()),
            Err(TouchRouteError::AmbiguousDevice)
        );
        let mut layout = outputs();
        layout[1].scale = 1.5;
        assert_eq!(
            preview_touch_route(TouchProfile::Lower, &[device()], &layout, before()),
            Err(TouchRouteError::UnsupportedLayout)
        );
    }

    #[test]
    fn rejects_foreign_virtual_missing_or_stylus_candidates() {
        let mut foreign = device();
        foreign.product = 0x31f7;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[foreign], &outputs(), before()),
            Err(TouchRouteError::AmbiguousDevice)
        );
        let mut virtual_device = device();
        virtual_device.physical = false;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[virtual_device], &outputs(), before()),
            Err(TouchRouteError::AmbiguousDevice)
        );
        let mut stylus = device();
        stylus.finger = false;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[stylus], &outputs(), before()),
            Err(TouchRouteError::AmbiguousDevice)
        );
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[], &outputs(), before()),
            Err(TouchRouteError::AmbiguousDevice)
        );
    }

    #[test]
    fn uses_observed_offsets_and_refuses_nonvertical_layouts() {
        let mut layout = outputs();
        layout[0].x = -200;
        layout[1].x = 100;
        layout[0].y = -2400;
        layout[1].y = 0;
        let plan = preview_touch_route(TouchProfile::Lower, &[device()], &layout, before())
            .expect("layout")
            .expect("preview");
        assert!((plan.proposed.transformation.0[2] - 300.0 / 4140.0).abs() < 1e-12);
        assert!((plan.proposed.transformation.0[5] - 2400.0 / 3500.0).abs() < 1e-12);
        layout[1].y = -2400;
        assert_eq!(
            preview_touch_route(TouchProfile::Lower, &[device()], &layout, before()),
            Err(TouchRouteError::UnsupportedLayout)
        );
    }

    #[test]
    fn parses_both_current_xinput_properties_without_pin_to_numeric_property_ids() {
        let snapshot = "Device 'ELAN9009:00 04F3:2A5A':\n\
            \tCoordinate Transformation Matrix (197):\t1.000000, 0.000000, 0.000000, 0.000000, 1.000000, 0.000000, 0.000000, 0.000000, 1.000000\n\
            \tlibinput Calibration Matrix (371):\t1.000000, 0.000000, 0.000000, 0.000000, 0.685714, 0.000000, 0.000000, 0.000000, 1.000000\n";
        assert_eq!(parse_touch_matrices(snapshot), Ok(before()));
        let with_default = format!(
            "{snapshot}\tlibinput Calibration Matrix Default (372): 1, 0, 0, 0, 1, 0, 0, 0, 1\n"
        );
        assert_eq!(parse_touch_matrices(&with_default), Ok(before()));
        assert_eq!(
            parse_touch_matrices(&snapshot.replace("(197)", "(992)")),
            Ok(before())
        );
    }

    #[test]
    fn rejects_missing_duplicate_malformed_or_nonfinite_xinput_readback() {
        let ctm = "Coordinate Transformation Matrix (197): 1, 0, 0, 0, 1, 0, 0, 0, 1\n";
        let calibration = "libinput Calibration Matrix (371): 1, 0, 0, 0, 0.685714, 0, 0, 0, 1\n";
        assert_eq!(
            parse_touch_matrices(ctm),
            Err(TouchRouteError::InvalidProperties)
        );
        assert_eq!(
            parse_touch_matrices(&(ctm.to_owned() + calibration + ctm)),
            Err(TouchRouteError::InvalidProperties)
        );
        assert_eq!(
            parse_touch_matrices(&(ctm.to_owned() + &calibration.replace("0.685714", "NaN"))),
            Err(TouchRouteError::InvalidProperties)
        );
        assert_eq!(
            parse_touch_matrices(&(ctm.to_owned() + &calibration.replace("0.685714, ", ""))),
            Err(TouchRouteError::InvalidProperties)
        );
        assert_eq!(
            parse_touch_matrices(&(ctm.to_owned() + &calibration.replace("(371)", "(x)"))),
            Err(TouchRouteError::InvalidProperties)
        );
    }

    #[test]
    fn proposes_return_only_while_trial_still_owns_both_properties_and_layout() {
        let plan = preview_touch_route(TouchProfile::Lower, &[device()], &outputs(), before())
            .expect("layout")
            .expect("preview");
        let expected_after = plan.proposed;
        assert_eq!(
            plan.conditional_return(&device(), &outputs(), expected_after, expected_after),
            Ok(before())
        );
        let mut changed = expected_after;
        changed.calibration.0[5] = 0.25;
        assert_eq!(
            plan.conditional_return(&device(), &outputs(), expected_after, changed),
            Err(TouchRouteError::UnownedMapping)
        );
        let mut layout = outputs();
        layout[1].y += 100;
        assert_eq!(
            plan.conditional_return(&device(), &layout, expected_after, expected_after),
            Err(TouchRouteError::ChangedSincePreview)
        );
        let mut replaced = device();
        replaced.physical = false;
        assert_eq!(
            plan.conditional_return(&replaced, &outputs(), expected_after, expected_after),
            Err(TouchRouteError::ChangedSincePreview)
        );
        let unrelated = before();
        assert_eq!(
            plan.conditional_return(&device(), &outputs(), unrelated, unrelated),
            Err(TouchRouteError::UnownedMapping)
        );
    }

    #[test]
    fn partial_second_setter_failure_only_suggests_return_of_confirmed_first_property() {
        let plan = preview_touch_route(TouchProfile::Lower, &[device()], &outputs(), before())
            .expect("layout")
            .expect("preview");
        let half_applied = TouchProperties {
            calibration: plan.proposed.calibration,
            transformation: before().transformation,
        };
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Calibration,
                &device(),
                &outputs(),
                Some(plan.proposed.calibration),
                half_applied,
            ),
            Ok(before().calibration)
        );
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Calibration,
                &device(),
                &outputs(),
                None,
                half_applied,
            ),
            Err(TouchRouteError::UnownedMapping)
        );
        let mut after_timeout = half_applied;
        after_timeout.transformation = plan.proposed.transformation;
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Calibration,
                &device(),
                &outputs(),
                Some(plan.proposed.calibration),
                after_timeout,
            ),
            Err(TouchRouteError::UnownedMapping)
        );
        let mut drifted = half_applied;
        drifted.calibration.0[5] = 0.1;
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Calibration,
                &device(),
                &outputs(),
                Some(plan.proposed.calibration),
                drifted,
            ),
            Err(TouchRouteError::UnownedMapping)
        );
    }

    #[test]
    fn partial_transformation_return_refuses_changed_layout_or_device() {
        let plan = preview_touch_route(TouchProfile::Upper, &[device()], &outputs(), before())
            .expect("layout")
            .expect("preview");
        let half_applied = TouchProperties {
            calibration: before().calibration,
            transformation: plan.proposed.transformation,
        };
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Transformation,
                &device(),
                &outputs(),
                Some(plan.proposed.transformation),
                half_applied,
            ),
            Ok(before().transformation)
        );
        let mut layout = outputs();
        layout[1].y += 1;
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Transformation,
                &device(),
                &layout,
                Some(plan.proposed.transformation),
                half_applied,
            ),
            Err(TouchRouteError::ChangedSincePreview)
        );
        let mut replaced = device();
        replaced.product = 0x31f7;
        assert_eq!(
            plan.conditional_partial_return(
                TouchProperty::Transformation,
                &replaced,
                &outputs(),
                Some(plan.proposed.transformation),
                half_applied,
            ),
            Err(TouchRouteError::ChangedSincePreview)
        );
    }

    #[test]
    fn rejects_unusable_readback_matrices_and_unrepresentable_desktop() {
        let mut readback = before();
        readback.calibration.0[4] = f64::NAN;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[device()], &outputs(), readback),
            Err(TouchRouteError::InvalidProperties)
        );
        readback.calibration.0[4] = 1e308;
        readback.calibration.0[0] = 1e308;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[device()], &outputs(), readback),
            Err(TouchRouteError::InvalidProperties)
        );
        let mut layout = outputs();
        layout[0].x = i64::MIN;
        layout[1].x = i64::MAX - 3840;
        assert_eq!(
            preview_touch_route(TouchProfile::Upper, &[device()], &layout, before()),
            Err(TouchRouteError::UnsupportedLayout)
        );
    }
}
