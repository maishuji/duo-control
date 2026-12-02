use std::io;
use std::path::Path;

/// Read-only sysfs evidence for a candidate display backlight, not proof of panel identity.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PanelBacklightObservation {
    /// Value requested by the current backlight owner.
    pub brightness: u32,
    /// Value reported by the backlight driver.
    pub actual_brightness: u32,
    /// Native driver maximum; not a percentage.
    pub max_brightness: u32,
    /// Driver-reported backlight type.
    pub kind: String,
}

/// Observe the named ScreenPad backlight, if present, without selecting a panel or writing.
pub fn observe_screenpad_backlight(root: &Path) -> io::Result<Option<PanelBacklightObservation>> {
    let candidate = root.join("asus_screenpad");
    if !candidate.try_exists()? {
        return Ok(None);
    }
    read_backlight_directory(&candidate).map(Some)
}

/// Read one already selected backlight directory; the caller must verify its identity.
pub(crate) fn read_backlight_directory(candidate: &Path) -> io::Result<PanelBacklightObservation> {
    let read_number = |attribute| -> io::Result<u32> {
        let text = std::fs::read_to_string(candidate.join(attribute))?;
        text.trim().parse::<u32>().map_err(|_| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid {attribute} value"),
            )
        })
    };
    let brightness = read_number("brightness")?;
    let actual_brightness = read_number("actual_brightness")?;
    let max_brightness = read_number("max_brightness")?;
    if max_brightness == 0 || brightness > max_brightness || actual_brightness > max_brightness {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "screenpad backlight has an invalid native range or observed level",
        ));
    }
    let kind = std::fs::read_to_string(candidate.join("type"))?
        .trim()
        .to_owned();
    if kind.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "empty backlight type",
        ));
    }
    Ok(PanelBacklightObservation {
        brightness,
        actual_brightness,
        max_brightness,
        kind,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn observes_native_screenpad_values_without_claiming_output_identity() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/display_backlight");
        let observed = observe_screenpad_backlight(&root).expect("fixture is readable");
        assert_eq!(
            observed,
            Some(PanelBacklightObservation {
                brightness: 92,
                actual_brightness: 92,
                max_brightness: 235,
                kind: "raw".into(),
            })
        );
    }

    #[test]
    fn missing_candidate_is_unavailable_not_a_zero_brightness() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/missing-backlight");
        assert_eq!(
            observe_screenpad_backlight(&root).expect("missing root"),
            None
        );
    }
}
