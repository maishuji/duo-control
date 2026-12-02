//! Pure preflight for a possible single ScreenPad trial; this module cannot write hardware.

use super::panel_backlight::{PanelBacklightObservation, read_backlight_directory};
use std::io;
use std::path::{Path, PathBuf};

/// Read-only paths and values collected sequentially from a supplied sysfs root.
#[derive(Debug)]
pub struct ScreenpadTrialHostObservation {
    pub product_name: String,
    pub panel_path: PathBuf,
    pub main_path: PathBuf,
    pub panel: PanelBacklightObservation,
    pub main: PanelBacklightObservation,
}

/// Check DMI and backlight directories beneath a supplied root without writing.
///
/// Directory symlinks are resolved, but the root and attribute files are not
/// authenticated or confined here. Reads are not atomic; this is not a write gate.
pub fn observe_trial_host(sys_root: &Path) -> io::Result<ScreenpadTrialHostObservation> {
    let root = std::fs::canonicalize(sys_root)?;
    let product_name = std::fs::read_to_string(root.join("class/dmi/id/product_name"))?
        .trim()
        .to_owned();
    if product_name != "ROG Zephyrus Duo 16 GX650RX_GX650RX" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "unexpected DMI product",
        ));
    }
    let backlights = root.join("class/backlight");
    let panel_path = std::fs::canonicalize(backlights.join("asus_screenpad"))?;
    let main_path = std::fs::canonicalize(backlights.join("amdgpu_bl0"))?;
    if panel_path != root.join("devices/platform/asus-nb-wmi/backlight/asus_screenpad")
        || main_path
            != root.join(
                "devices/pci0000:00/0000:00:08.1/0000:06:00.0/drm/card0/card0-eDP-1/amdgpu_bl0",
            )
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "backlight sysfs ancestry changed",
        ));
    }
    let panel = read_backlight_directory(&panel_path)?;
    let main = read_backlight_directory(&main_path)?;
    Ok(ScreenpadTrialHostObservation {
        product_name,
        panel_path,
        main_path,
        panel,
        main,
    })
}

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

    struct FakeSysfs(PathBuf);

    impl FakeSysfs {
        fn new() -> Self {
            use std::sync::atomic::{AtomicUsize, Ordering};
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let path = std::env::temp_dir().join(format!(
                "duo-screenpad-read-test-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            std::fs::create_dir(&path).expect("unique private test directory");
            let root = Self(path);
            let panel = root.0.join(PANEL.trim_start_matches("/sys/"));
            let main = root.0.join(MAIN.trim_start_matches("/sys/"));
            std::fs::create_dir_all(&panel).expect("panel fixture");
            std::fs::create_dir_all(&main).expect("main fixture");
            let dmi = root.0.join("class/dmi/id");
            std::fs::create_dir_all(&dmi).expect("dmi fixture");
            std::fs::write(
                dmi.join("product_name"),
                "ROG Zephyrus Duo 16 GX650RX_GX650RX\n",
            )
            .expect("product fixture");
            for (dir, level, maximum) in [(&panel, 92, 235), (&main, 12, 255)] {
                std::fs::write(dir.join("brightness"), format!("{level}\n"))
                    .expect("brightness fixture");
                std::fs::write(dir.join("actual_brightness"), format!("{level}\n"))
                    .expect("actual fixture");
                std::fs::write(dir.join("max_brightness"), format!("{maximum}\n"))
                    .expect("max fixture");
                std::fs::write(dir.join("type"), "raw\n").expect("type fixture");
            }
            let class = root.0.join("class/backlight");
            std::fs::create_dir_all(&class).expect("class fixture");
            std::os::unix::fs::symlink(&panel, class.join("asus_screenpad"))
                .expect("screenpad class link");
            std::os::unix::fs::symlink(&main, class.join("amdgpu_bl0")).expect("main class link");
            root
        }
    }

    impl Drop for FakeSysfs {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn observes_only_resolved_exact_backlights_and_dmi_without_writing() {
        let fake = FakeSysfs::new();
        let host = observe_trial_host(&fake.0).expect("read fake sysfs");
        assert_eq!(host.product_name, "ROG Zephyrus Duo 16 GX650RX_GX650RX");
        assert_eq!(
            host.panel_path,
            fake.0.join(PANEL.trim_start_matches("/sys/"))
        );
        assert_eq!(
            host.main_path,
            fake.0.join(MAIN.trim_start_matches("/sys/"))
        );
        assert_eq!(
            (
                host.panel.brightness,
                host.panel.actual_brightness,
                host.panel.max_brightness
            ),
            (92, 92, 235)
        );
        assert_eq!(
            (host.main.brightness, host.main.actual_brightness),
            (12, 12)
        );
    }

    #[test]
    fn refuses_an_absent_or_remapped_backlight() {
        let fake = FakeSysfs::new();
        let class = fake.0.join("class/backlight");
        std::fs::remove_file(class.join("asus_screenpad")).expect("remove fixture link");
        assert!(observe_trial_host(&fake.0).is_err());
        std::os::unix::fs::symlink(
            fake.0.join(MAIN.trim_start_matches("/sys/")),
            class.join("asus_screenpad"),
        )
        .expect("remap fixture link");
        assert!(observe_trial_host(&fake.0).is_err());
    }

    #[test]
    fn rejects_unexpected_product_or_malformed_backlight_readback() {
        let fake = FakeSysfs::new();
        std::fs::write(fake.0.join("class/dmi/id/product_name"), "other model\n")
            .expect("change fake DMI");
        assert!(observe_trial_host(&fake.0).is_err());
        std::fs::write(
            fake.0.join("class/dmi/id/product_name"),
            "ROG Zephyrus Duo 16 GX650RX_GX650RX\n",
        )
        .expect("restore fake DMI");
        std::fs::write(
            fake.0
                .join(PANEL.trim_start_matches("/sys/"))
                .join("actual_brightness"),
            "not-a-number\n",
        )
        .expect("change fake readback");
        assert!(observe_trial_host(&fake.0).is_err());
    }

    #[test]
    fn refuses_corrupt_or_out_of_range_main_panel_readings() {
        let fake = FakeSysfs::new();
        let actual = fake
            .0
            .join(MAIN.trim_start_matches("/sys/"))
            .join("actual_brightness");
        std::fs::write(&actual, "broken\n").expect("corrupt fake main readback");
        assert_eq!(
            observe_trial_host(&fake.0).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
        std::fs::write(&actual, "256\n").expect("overflow fake main readback");
        assert_eq!(
            observe_trial_host(&fake.0).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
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
