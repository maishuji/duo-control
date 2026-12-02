use duo_control::backlight::sysfs::inventory_keyboard_led_candidates;
use duo_control::capabilities::{
    Availability, Candidate, CapabilityReport, HostEvidence, Inventory, Reason, Surface,
    observations::{observe_host, report_from_inventories},
};
use duo_control::display::panel_backlight::observe_screenpad_backlight;
use duo_control::display::{DisplayOutput, DisplayPosition};
use duo_control::input::{InputReadIssue, TouchpadInventory};
use std::path::Path;

fn host(manufacturer: &str, product: &str, session: &str) -> HostEvidence {
    HostEvidence {
        manufacturer: manufacturer.into(),
        product: product.into(),
        board: "GX650RX".into(),
        session: session.into(),
    }
}

#[test]
fn fake_host_and_missing_services_keep_surface_errors_independent() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/dmi_gx650rx");
    let host = observe_host(&root, "x11").expect("fake DMI is readable");
    assert_eq!(host.product, "ROG Zephyrus Duo 16 GX650RX_GX650RX");
    let report = report_from_inventories(
        host,
        &Err(std::io::Error::new(
            std::io::ErrorKind::PermissionDenied,
            "LED denied",
        )),
        &Ok(TouchpadInventory {
            candidates: vec![],
            unreadable_inputs: vec![],
        }),
        &Err(std::io::Error::new(
            std::io::ErrorKind::NotFound,
            "KScreen missing",
        )),
        &Ok(None),
    );
    assert_eq!(
        report.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::InventoryFailed("LED denied".into()))
    );
    assert_eq!(
        report.get(Surface::DisplayLayout).observation,
        Availability::Unavailable(Reason::InventoryFailed("KScreen missing".into()))
    );
    assert_eq!(
        report.get(Surface::ScreenpadBrightness).observation,
        Availability::Unavailable(Reason::Missing)
    );
    assert_eq!(
        report.get(Surface::NumberPad).observation,
        Availability::Unavailable(Reason::Missing)
    );
    assert_eq!(
        report.get(Surface::ScreenpadBrightness).action,
        Availability::Unavailable(Reason::NotValidated)
    );
}

#[test]
fn unknown_vendor_and_unreadable_dmi_do_not_claim_exact_host_identity() {
    let report = CapabilityReport::new(
        host("Other vendor", "ROG Zephyrus Duo 16 GX650RX_GX650RX", "x11"),
        [(
            Surface::KeyboardBrightness,
            Inventory::Candidates(vec![Candidate {
                identity: "asus::kbd_backlight".into(),
                evidence: "name only".into(),
            }]),
        )],
    );
    assert_eq!(
        report.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::ModelUnverified)
    );
    let missing = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/missing-dmi");
    assert!(observe_host(&missing, "x11").is_err());
}

#[test]
fn primary_only_display_and_unreadable_touchpad_are_not_lower_surface_support() {
    let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
    let host = observe_host(&fixtures.join("dmi_gx650rx"), "x11").expect("fake DMI");
    let report = report_from_inventories(
        host,
        &Ok(vec![]),
        &Ok(TouchpadInventory {
            candidates: vec![],
            unreadable_inputs: vec![InputReadIssue {
                input: "input7".into(),
                source: std::io::Error::new(std::io::ErrorKind::PermissionDenied, "unreadable"),
            }],
        }),
        &Ok(vec![DisplayOutput {
            name: "eDP".into(),
            connected: true,
            enabled: true,
            primary: true,
            priority: 1,
            scale: 1.0,
            rotation: 1,
            replication_source: 0,
            follow_preferred_mode: false,
            current_mode: None,
            position: DisplayPosition { x: 0, y: 0 },
        }]),
        &Ok(None),
    );
    assert_eq!(
        report.get(Surface::DisplayLayout).observation,
        Availability::Unavailable(Reason::IdentityUnverified)
    );
    assert_eq!(
        report.get(Surface::NumberPad).observation,
        Availability::Unavailable(Reason::IdentityUnverified)
    );
    assert!(
        report.get(Surface::NumberPad).candidates[0]
            .evidence
            .contains("unreadable")
    );
    assert_eq!(
        report.get(Surface::NumberPad).action,
        Availability::Unavailable(Reason::NotValidated)
    );
}

#[test]
fn existing_fake_led_and_panel_readbacks_remain_candidate_evidence_only() {
    let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
    let host = observe_host(&fixtures.join("dmi_gx650rx"), "x11").expect("fake DMI");
    let leds = inventory_keyboard_led_candidates(&fixtures.join("led_candidates"));
    let panel = observe_screenpad_backlight(&fixtures.join("display_backlight"));
    let report = report_from_inventories(
        host,
        &leds,
        &Ok(TouchpadInventory {
            candidates: vec![],
            unreadable_inputs: vec![],
        }),
        &Err(std::io::Error::new(
            std::io::ErrorKind::NotFound,
            "no session",
        )),
        &panel,
    );
    let keyboard = report.get(Surface::KeyboardBrightness);
    assert_eq!(
        keyboard.observation,
        Availability::Unavailable(Reason::Ambiguous)
    );
    assert_eq!(keyboard.candidates.len(), 2);
    let brightness = report.get(Surface::ScreenpadBrightness);
    assert_eq!(
        brightness.observation,
        Availability::Unavailable(Reason::IdentityUnverified)
    );
    assert!(
        brightness.candidates[0]
            .evidence
            .contains("requested 92 / 235, actual 92 / 235")
    );
    assert_eq!(
        brightness.action,
        Availability::Unavailable(Reason::NotValidated)
    );
}

#[test]
fn exact_host_evidence_does_not_authorize_a_write() {
    let report = CapabilityReport::new(
        host(
            "ASUSTeK COMPUTER INC.",
            "ROG Zephyrus Duo 16 GX650RX_GX650RX",
            "KDE X11",
        ),
        [(
            Surface::ScreenpadBrightness,
            Inventory::Candidates(vec![Candidate {
                identity: "asus_screenpad".into(),
                evidence: "raw backlight, requested 92/235, actual 92/235".into(),
            }]),
        )],
    );
    let screenpad = report.get(Surface::ScreenpadBrightness);
    assert_eq!(
        screenpad.observation,
        Availability::Unavailable(Reason::IdentityUnverified)
    );
    assert_eq!(
        screenpad.action,
        Availability::Unavailable(Reason::NotValidated)
    );
    assert_eq!(screenpad.candidates.len(), 1);
    assert_eq!(
        report.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::NotInvestigated)
    );
}

#[test]
fn unknown_model_never_inherits_gx650rx_candidate_support() {
    let report = CapabilityReport::new(
        host("ASUSTeK COMPUTER INC.", "Other Duo", "KDE X11"),
        [(
            Surface::KeyboardBrightness,
            Inventory::Candidates(vec![Candidate {
                identity: "asus::kbd_backlight".into(),
                evidence: "same LED name".into(),
            }]),
        )],
    );
    let keyboard = report.get(Surface::KeyboardBrightness);
    assert_eq!(
        keyboard.observation,
        Availability::Unavailable(Reason::ModelUnverified)
    );
    assert_eq!(
        keyboard.action,
        Availability::Unavailable(Reason::NotValidated)
    );
    assert_eq!(keyboard.candidates.len(), 1);
}

#[test]
fn ambiguity_and_inventory_failure_are_explicit() {
    let report = CapabilityReport::new(
        host(
            "ASUSTeK COMPUTER INC.",
            "ROG Zephyrus Duo 16 GX650RX_GX650RX",
            "",
        ),
        [
            (
                Surface::KeyboardBrightness,
                Inventory::Candidates(vec![
                    Candidate {
                        identity: "led0".into(),
                        evidence: "candidate".into(),
                    },
                    Candidate {
                        identity: "led1".into(),
                        evidence: "candidate".into(),
                    },
                ]),
            ),
            (
                Surface::DisplayLayout,
                Inventory::Failed("KScreen service unavailable".into()),
            ),
        ],
    );
    assert_eq!(
        report.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::Ambiguous)
    );
    assert_eq!(
        report.get(Surface::DisplayLayout).observation,
        Availability::Unavailable(Reason::InventoryFailed(
            "KScreen service unavailable".into()
        ))
    );
    assert_eq!(
        report.get(Surface::DisplayLayout).action,
        Availability::Unavailable(Reason::NotValidated)
    );
}

#[test]
fn changed_board_and_duplicate_inventory_never_select_a_candidate() {
    let mut evidence = host(
        "ASUSTeK COMPUTER INC.",
        "ROG Zephyrus Duo 16 GX650RX_GX650RX",
        "KDE X11",
    );
    evidence.board = "GX650R".into();
    let wrong_board = CapabilityReport::new(
        evidence.clone(),
        [(
            Surface::KeyboardBrightness,
            Inventory::Candidates(vec![Candidate {
                identity: "led0".into(),
                evidence: "name only".into(),
            }]),
        )],
    );
    assert_eq!(
        wrong_board.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::ModelUnverified)
    );
    let report = CapabilityReport::new(
        evidence,
        [
            (
                Surface::KeyboardBrightness,
                Inventory::Candidates(vec![Candidate {
                    identity: "led0".into(),
                    evidence: "name only".into(),
                }]),
            ),
            (
                Surface::KeyboardBrightness,
                Inventory::Candidates(vec![Candidate {
                    identity: "led1".into(),
                    evidence: "name only".into(),
                }]),
            ),
        ],
    );
    assert_eq!(
        report.get(Surface::KeyboardBrightness).observation,
        Availability::Unavailable(Reason::Ambiguous)
    );
    assert_eq!(
        report.get(Surface::KeyboardBrightness).action,
        Availability::Unavailable(Reason::NotValidated)
    );
}

#[test]
fn denial_and_changed_inventory_are_separate_read_only_snapshots() {
    let evidence = host(
        "ASUSTeK COMPUTER INC.",
        "ROG Zephyrus Duo 16 GX650RX_GX650RX",
        "KDE X11",
    );
    let denied = CapabilityReport::new(
        evidence.clone(),
        [(
            Surface::ScreenpadBrightness,
            Inventory::Failed("permission denied".into()),
        )],
    );
    assert_eq!(
        denied.get(Surface::ScreenpadBrightness).observation,
        Availability::Unavailable(Reason::InventoryFailed("permission denied".into()))
    );
    let changed = CapabilityReport::new(
        evidence,
        [(Surface::ScreenpadBrightness, Inventory::Candidates(vec![]))],
    );
    assert_eq!(
        changed.get(Surface::ScreenpadBrightness).observation,
        Availability::Unavailable(Reason::Missing)
    );
    assert_eq!(
        denied.get(Surface::ScreenpadBrightness).action,
        changed.get(Surface::ScreenpadBrightness).action
    );
}

#[test]
fn every_surface_is_present_without_guessing_numberpad_state() {
    let report = CapabilityReport::new(host("", "", ""), []);
    assert_eq!(report.surfaces().len(), 4);
    assert_eq!(
        report.get(Surface::NumberPad).observation,
        Availability::Unavailable(Reason::NotInvestigated)
    );
    assert_eq!(
        report.get(Surface::NumberPad).action,
        Availability::Unavailable(Reason::NotValidated)
    );
}
