use duo_control::capabilities::{
    Availability, Candidate, CapabilityReport, HostEvidence, Inventory, Reason, Surface,
};

fn host(manufacturer: &str, product: &str, session: &str) -> HostEvidence {
    HostEvidence {
        manufacturer: manufacturer.into(),
        product: product.into(),
        board: "GX650RX".into(),
        session: session.into(),
    }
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
    assert_eq!(screenpad.observation, Availability::Available);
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
