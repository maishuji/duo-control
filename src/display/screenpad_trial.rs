//! Pure preflight for a possible single ScreenPad trial; this module cannot write hardware.

use super::panel_backlight::PanelBacklightObservation;
use std::io;
use std::path::Path;

/// Read-only evidence supplied by a trusted live inventory or a test fixture.
///
/// A caller must resolve sysfs paths and establish the session caller's identity
/// independently; untrusted strings here are not an authentication mechanism.
pub struct ScreenpadTrialEvidence<'a> {
    pub product_name: &'a str,
    pub panel_path: &'a Path,
    pub main_path: &'a Path,
    pub panel: &'a PanelBacklightObservation,
    pub main: &'a PanelBacklightObservation,
    pub session_type: &'a str,
    pub session_active: bool,
    pub session_owner_is_caller: bool,
    pub session_seat: &'a str,
    pub device_seat: Option<&'a str>,
}

/// A proposal for the only previously observed increase; NOT permission to call logind.
#[derive(Debug, PartialEq, Eq)]
pub struct ScreenpadTrialProposal {
    pub subsystem: &'static str,
    pub device_name: &'static str,
    pub baseline: u32,
    pub requested: u32,
    pub duration_seconds: u32,
}

/// Refuse an unrecognised host, session, device or baseline before proposing a trial.
///
/// This is only one layer of a future adapter. It never calls `SetBrightness`,
/// provides no restoration worker, and must not enable a CLI or GUI writer.
pub fn propose_screenpad_trial(
    evidence: &ScreenpadTrialEvidence<'_>,
) -> io::Result<ScreenpadTrialProposal> {
    const PRODUCT: &str = "ROG Zephyrus Duo 16 GX650RX_GX650RX";
    const PANEL: &str = "/sys/devices/platform/asus-nb-wmi/backlight/asus_screenpad";
    const MAIN: &str =
        "/sys/devices/pci0000:00/0000:00:08.1/0000:06:00.0/drm/card0/card0-eDP-1/amdgpu_bl0";
    if evidence.product_name != PRODUCT
        || evidence.panel_path != Path::new(PANEL)
        || evidence.main_path != Path::new(MAIN)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "unexpected host or backlight identity",
        ));
    }
    if evidence.session_type != "x11"
        || !evidence.session_active
        || !evidence.session_owner_is_caller
        || evidence.session_seat != "seat0"
        || evidence.device_seat.is_some_and(|seat| seat != "seat0")
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "session is not the active owner of the device seat",
        ));
    }
    let panel = evidence.panel;
    let main = evidence.main;
    if panel.kind != "raw"
        || panel.max_brightness != 235
        || panel.brightness != 92
        || panel.actual_brightness != 92
        || main.max_brightness != 255
        || main.brightness != 12
        || main.actual_brightness != 12
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "backlight baseline or native range changed",
        ));
    }
    Ok(ScreenpadTrialProposal {
        subsystem: "backlight",
        device_name: "asus_screenpad",
        baseline: 92,
        requested: 160,
        duration_seconds: 3,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const PANEL: &str = "/sys/devices/platform/asus-nb-wmi/backlight/asus_screenpad";
    const MAIN: &str =
        "/sys/devices/pci0000:00/0000:00:08.1/0000:06:00.0/drm/card0/card0-eDP-1/amdgpu_bl0";

    struct Fixture {
        panel: PanelBacklightObservation,
        main: PanelBacklightObservation,
    }

    impl Fixture {
        fn new() -> Self {
            Self {
                panel: PanelBacklightObservation {
                    brightness: 92,
                    actual_brightness: 92,
                    max_brightness: 235,
                    kind: "raw".into(),
                },
                main: PanelBacklightObservation {
                    brightness: 12,
                    actual_brightness: 12,
                    max_brightness: 255,
                    kind: "raw".into(),
                },
            }
        }

        fn evidence(&self) -> ScreenpadTrialEvidence<'_> {
            ScreenpadTrialEvidence {
                product_name: "ROG Zephyrus Duo 16 GX650RX_GX650RX",
                panel_path: Path::new(PANEL),
                main_path: Path::new(MAIN),
                panel: &self.panel,
                main: &self.main,
                session_type: "x11",
                session_active: true,
                session_owner_is_caller: true,
                session_seat: "seat0",
                device_seat: Some("seat0"),
            }
        }
    }

    #[test]
    fn proposes_only_the_previously_observed_nonzero_transition() {
        let fixture = Fixture::new();
        assert_eq!(
            propose_screenpad_trial(&fixture.evidence()).expect("exact fake trial"),
            ScreenpadTrialProposal {
                subsystem: "backlight",
                device_name: "asus_screenpad",
                baseline: 92,
                requested: 160,
                duration_seconds: 3,
            }
        );
    }

    #[test]
    fn refuses_drift_in_both_backlights_and_unknown_native_ranges() {
        let mut fixture = Fixture::new();
        fixture.panel.actual_brightness = 91;
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
        fixture = Fixture::new();
        fixture.main.brightness = 13;
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
        fixture = Fixture::new();
        fixture.panel.max_brightness = 255;
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
        fixture = Fixture::new();
        fixture.panel.brightness = 0;
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
        fixture = Fixture::new();
        fixture.main.actual_brightness = 13;
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
        fixture = Fixture::new();
        fixture.panel.kind = "firmware".into();
        assert!(propose_screenpad_trial(&fixture.evidence()).is_err());
    }

    #[test]
    fn refuses_other_sessions_and_devices() {
        let fixture = Fixture::new();
        let mut evidence = fixture.evidence();
        evidence.product_name = "other model";
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.panel_path = Path::new("/sys/class/backlight/amdgpu_bl0");
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.session_active = false;
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.session_owner_is_caller = false;
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.device_seat = Some("seat1");
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.session_type = "wayland";
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.session_seat = "seat1";
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.main_path = Path::new("/sys/class/backlight/asus_screenpad");
        assert!(propose_screenpad_trial(&evidence).is_err());
        evidence = fixture.evidence();
        evidence.device_seat = None; // logind accepts a device with no ID_SEAT property.
        assert!(propose_screenpad_trial(&evidence).is_ok());
    }
}
