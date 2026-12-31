use super::gui_diagnostics::*;
#[cfg(feature = "experimental-display-writes")]
use super::gui_lower::display_trial_eligibility;
#[cfg(feature = "experimental-display-writes")]
use super::gui_lower::plan_gui_trial;
use super::gui_widgets::action_name;
use super::*;
use duo_control::backlight::sysfs::inventory_keyboard_led_candidates;
use duo_control::capabilities::HostEvidence;
use duo_control::capabilities::{CapabilityReport, Inventory, Surface as CapabilitySurface};
use duo_control::display::panel_backlight::observe_screenpad_backlight;
use std::path::Path;
#[cfg(feature = "experimental-writes")]
use {
    super::gui_keyboard::keyboard_trial_target,
    duo_control::capabilities::observations::observe_host,
};
#[cfg(feature = "experimental-writes")]
use {
    super::gui_keyboard::{KeyboardOutcome, keyboard_action_request, keyboard_channel_outcome},
    duo_control::backlight::sysfs::TriggerState,
};

// Keep GTK checks on one test thread. No application activation or inventory workers.
#[cfg(feature = "experimental-writes")]
#[test]
#[ignore = "requires a GTK display; uses a fake brightness writer"]
fn slider_keeps_latest_edit_while_writer_is_busy() {
    adw::init().expect("GTK display");
    gui_brightness::check_pending_slider_edits();
    #[cfg(feature = "desktop-alpha")]
    {
        check_sidebar_navigation();
        check_display_controls_are_released();
    }
}

#[cfg(feature = "desktop-alpha")]
fn check_display_controls_are_released() {
    let weak = {
        let lower = LowerPage::new();
        let window = adw::ApplicationWindow::builder().build();
        lower.connect_actions(&ActionContext {
            window: &window,
            refresh: &gtk::Button::new(),
            tracker: &Rc::default(),
            action_pending: &Rc::default(),
            edits: &Rc::default(),
        });
        window.destroy();
        lower.timed_off.downgrade()
    };
    let wait = glib::MainLoop::new(None, false);
    let stop = wait.clone();
    glib::timeout_add_local_once(std::time::Duration::from_millis(250), move || stop.quit());
    wait.run();
    assert!(
        weak.upgrade().is_none(),
        "display callbacks retained the timed button"
    );
}

#[cfg(feature = "desktop-alpha")]
fn check_sidebar_navigation() {
    let pages = Pages::new();
    let (_body, sidebar, settings) = sidebar_navigation(&pages);
    let controls = [
        &pages.kb.keyboard_page,
        &pages.lower.lower_page,
        &pages.pad.numberpad_page,
    ];
    for index in [0, 1, 2, 3, 4, 5, 0] {
        let row = sidebar.row_at_index(index).expect("navigation row");
        sidebar.select_row(Some(&row));
        assert_eq!(settings.get_visible(), index == 5);
        assert_eq!(START_PAGES.get(4), Some(&"Drawing"));
        assert_eq!(pages.drawing.page.get_visible(), index == 4);
        assert_eq!(pages.kb.keyboard_details.get_visible(), index != 0);
        assert_eq!(pages.lower.timed_off.get_visible(), index != 0);
        for (i, section) in controls.iter().enumerate() {
            assert_eq!(section.get_visible(), index == 0 || index == i as i32 + 1);
        }
    }
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn timed_trial_rejects_unknown_session_primary_and_drifted_lower_layout() {
    let mut primary = sample_display("eDP", 3840, 2400, 0);
    primary.primary = true;
    let lower = sample_display("DisplayPort-0", 3840, 1100, 2400);
    let layout = [primary.clone(), lower.clone()];
    assert!(plan_gui_trial(&layout, "DisplayPort-0", "x11").is_ok());
    assert!(plan_gui_trial(&layout, "DisplayPort-0", "wayland").is_err());
    assert!(plan_gui_trial(&layout, "eDP", "x11").is_err());
    let mut drifted = lower;
    drifted.position.y = 0;
    assert!(plan_gui_trial(&[primary.clone(), drifted], "DisplayPort-0", "x11").is_err());
    primary.primary = false;
    assert!(plan_gui_trial(&[primary, layout[1].clone()], "DisplayPort-0", "x11").is_err());
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn timed_display_restore_preserves_hdmi_offset() {
    let hdmi = sample_display("HDMI-1-0", 1920, 1080, 0);
    let mut primary = sample_display("eDP", 3840, 2400, 0);
    primary.primary = true;
    primary.position.x = 1920;
    let mut lower = sample_display("DisplayPort-0", 3840, 1100, 2400);
    lower.position.x = 1920;
    let point = plan_gui_trial(&[hdmi, primary, lower], "DisplayPort-0", "x11")
        .expect("aligned panels with HDMI to the left");
    assert_eq!(point.position.x, 1920);
    assert_eq!(point.position.y, 2400);
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn matching_ratio_alone_does_not_identify_lower_panel() {
    let mut primary = sample_display("eDP", 3840, 2400, 0);
    primary.primary = true;
    let lower = sample_display("DisplayPort-0", 3840, 1100, 2400);
    let matching_external = sample_display("HDMI-1-0", 1920, 550, 0);
    assert!(plan_gui_trial(&[primary, lower, matching_external], "DisplayPort-0", "x11").is_err());
}

#[cfg(feature = "experimental-display-writes")]
fn sample_display(name: &str, width: u32, height: u32, y: i64) -> DisplayOutput {
    DisplayOutput {
        name: name.into(),
        connected: true,
        enabled: true,
        primary: false,
        priority: 2,
        scale: 1.0,
        rotation: 1,
        replication_source: 0,
        follow_preferred_mode: false,
        current_mode: Some(duo_control::display::DisplayMode {
            id: "test-mode".into(),
            width,
            height,
            refresh_rate_hz: 60.0,
        }),
        position: duo_control::display::DisplayPosition { x: 0, y },
    }
}

#[test]
fn presenter_keeps_unknown_models_and_failed_surfaces_unavailable() {
    let host = duo_control::capabilities::HostEvidence {
        manufacturer: "ASUSTeK COMPUTER INC.".into(),
        product: "Other Duo".into(),
        board: "Other".into(),
        session: "x11".into(),
    };
    let report = CapabilityReport::new(
        host,
        [
            (
                CapabilitySurface::KeyboardBrightness,
                Inventory::Candidates(vec![duo_control::capabilities::Candidate {
                    identity: "asus::kbd_backlight".into(),
                    evidence: "name only".into(),
                }]),
            ),
            (
                CapabilitySurface::DisplayLayout,
                Inventory::Failed("KScreen unavailable".into()),
            ),
        ],
    );
    let keyboard = capability_summary(
        report.get(CapabilitySurface::KeyboardBrightness),
        &report.host,
    );
    let display = capability_summary(report.get(CapabilitySurface::DisplayLayout), &report.host);
    assert!(keyboard.contains("Model not verified"));
    assert!(keyboard.contains("Action: not validated"));
    assert!(display.contains("KScreen unavailable"));
    assert!(display.contains("Action: not validated"));
}

#[cfg(feature = "experimental-writes")]
#[test]
fn worker_disconnect_is_uncertain_not_a_permanent_pending_action() {
    let (sender, receiver) = std::sync::mpsc::channel::<KeyboardOutcome>();
    assert!(keyboard_channel_outcome(receiver.try_recv()).is_none());
    drop(sender);
    assert!(matches!(
        keyboard_channel_outcome(receiver.try_recv()),
        Some(KeyboardOutcome::Uncertain(_))
    ));
}

#[cfg(feature = "experimental-writes")]
#[test]
fn keyboard_gui_requires_idle_eligible_native_request() {
    assert_eq!(
        keyboard_action_request(false, false, false, 1),
        Err("keyboard control unavailable")
    );
    assert!(keyboard_action_request(true, true, false, 1).is_err());
    assert!(keyboard_action_request(true, false, true, 1).is_err());
    assert!(keyboard_action_request(true, false, false, -1).is_err());
    assert!(keyboard_action_request(true, false, false, 4).is_err());
    assert_eq!(keyboard_action_request(true, false, false, 0), Ok(0));
    assert_eq!(keyboard_action_request(true, false, false, 3), Ok(3));
}

#[cfg(feature = "experimental-writes")]
#[test]
fn keyboard_gui_refuses_ambiguous_missing_or_changed_host_evidence() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/led_candidates");
    let host = observe_host(
        &Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/dmi_gx650rx"),
        "x11",
    );
    let mut candidates = inventory_keyboard_led_candidates(&root).expect("fake LEDs");
    assert!(keyboard_trial_target(&inventory_keyboard_led_candidates(&root), &host, 1).is_err());
    candidates.truncate(1);
    assert_eq!(
        keyboard_trial_target(&Ok(candidates), &host, 1),
        Err("ASUS USB keyboard interface unavailable or unexpected")
    );
    assert!(keyboard_trial_target(&Ok(Vec::new()), &host, 1).is_err());
    assert!(keyboard_trial_target(&Err(io::Error::other("denied")), &host, 1).is_err());
    assert!(keyboard_trial_target(&Ok(Vec::new()), &Err(io::Error::other("no DMI")), 1).is_err());
    let mut valid = inventory_keyboard_led_candidates(&root)
        .expect("fake LEDs")
        .remove(0);
    valid.usb_interface = Ok(duo_control::backlight::sysfs::UsbInterfaceEvidence {
        vendor_id: "0b05".into(),
        product_id: "19b6".into(),
        interface_class: "03".into(),
        interface_subclass: "01".into(),
        interface_protocol: "01".into(),
    });
    let mut valid = Ok(vec![valid]);
    assert_eq!(keyboard_trial_target(&valid, &host, 1), Ok(1));
    assert_eq!(
        keyboard_trial_target(&valid, &host, 4),
        Err("brightness level must be 0 through 3")
    );
    let wrong_host = Ok(HostEvidence {
        board: "other".into(),
        ..host.as_ref().expect("fake DMI").clone()
    });
    assert!(keyboard_trial_target(&valid, &wrong_host, 1).is_err());
    let only = valid
        .as_mut()
        .expect("fake LEDs")
        .first_mut()
        .expect("one LED");
    only.trigger = Ok(TriggerState::Active("timer".into()));
    assert_eq!(
        keyboard_trial_target(&valid, &host, 1),
        Err("keyboard LED trigger must be readable and none")
    );
}

#[test]
fn recorded_keyboard_trial_is_reported_without_promising_current_writer_support() {
    let host = HostEvidence {
        manufacturer: "ASUSTeK COMPUTER INC.".into(),
        product: "ROG Zephyrus Duo 16 GX650RX_GX650RX".into(),
        board: "GX650RX".into(),
        session: "x11".into(),
    };
    let report = CapabilityReport::new(
        host.clone(),
        [(
            CapabilitySurface::KeyboardBrightness,
            Inventory::Candidates(vec![duo_control::capabilities::Candidate {
                identity: "asus::kbd_backlight".into(),
                evidence: "LED name only".into(),
            }]),
        )],
    );
    let message = capability_summary(
        report.get(CapabilitySurface::KeyboardBrightness),
        &report.host,
    );
    assert!(message.contains("owner-confirmed"));
    assert!(message.contains("2 → 1 → 2"));
    assert!(message.contains("asusd"));
    assert!(message.contains("Matching DMI does not prove this is the same unit"));
    assert!(message.contains("not a current writer approval"));
    let no_led = CapabilityReport::new(
        host.clone(),
        [(
            CapabilitySurface::KeyboardBrightness,
            Inventory::Candidates(vec![]),
        )],
    );
    assert!(
        capability_summary(
            no_led.get(CapabilitySurface::KeyboardBrightness),
            &no_led.host
        )
        .contains("owner-confirmed")
    );
    let different_model = CapabilityReport::new(
        HostEvidence {
            product: "Other Duo".into(),
            ..host.clone()
        },
        [(
            CapabilitySurface::KeyboardBrightness,
            Inventory::Candidates(vec![]),
        )],
    );
    assert!(
        !capability_summary(
            different_model.get(CapabilitySurface::KeyboardBrightness),
            &different_model.host
        )
        .contains("owner-confirmed")
    );
    let different_board = CapabilityReport::new(
        HostEvidence {
            board: "Other".into(),
            ..host
        },
        [(
            CapabilitySurface::KeyboardBrightness,
            Inventory::Candidates(vec![]),
        )],
    );
    assert!(
        !capability_summary(
            different_board.get(CapabilitySurface::KeyboardBrightness),
            &different_board.host
        )
        .contains("owner-confirmed")
    );
}

#[test]
fn screenpad_candidate_does_not_enable_unverified_brightness_control() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/display_backlight");
    let text = lower_brightness_text(observe_screenpad_backlight(&root));
    assert!(text.contains("requested 92 / 235, actual 92 / 235"));
    assert!(text.contains("identity and write behavior unverified"));
    assert!(text.contains("control unavailable"));
}

#[test]
fn absent_screenpad_does_not_claim_zero_brightness() {
    assert!(lower_brightness_text(Ok(None)).contains("No ScreenPad backlight candidate"));
}

#[test]
fn numberpad_service_errors_and_absence_do_not_claim_pad_state() {
    let unavailable = numberpad_service_text(&Err(io::Error::other("session bus denied")));
    assert!(unavailable.contains("unavailable"));
    assert!(unavailable.contains("session bus denied"));
    let absent = numberpad_service_text(&Ok(vec![]));
    assert!(absent.contains("No loaded"));
    assert!(absent.contains("not prove the driver is uninstalled"));
}

#[test]
fn numberpad_service_health_is_not_pad_activation() {
    for (active, sub, expected) in [
        ("active", "running", "Running"),
        ("inactive", "dead", "Stopped"),
        ("failed", "failed", "Failed"),
        ("activating", "start", "activating/start"),
        ("active", "exited", "active/exited"),
    ] {
        let text = numberpad_service_text(&Ok(vec![ServiceObservation {
            unit: "asus_numberpad_driver@test.service".into(),
            active_state: active.into(),
            sub_state: sub.into(),
        }]));
        assert!(text.contains(expected), "{text}");
        assert!(text.contains("asus_numberpad_driver@test.service"));
        assert!(text.contains("activation and key output are not observed"));
    }
}

#[test]
fn numberpad_service_multiple_instances_do_not_select_an_owner() {
    let text = numberpad_service_text(&Ok(["a", "b"]
        .map(|instance| ServiceObservation {
            unit: format!("asus_numberpad_driver@{instance}.service"),
            active_state: "active".into(),
            sub_state: "running".into(),
        })
        .to_vec()));
    assert!(text.contains("Multiple"));
    assert!(text.contains("no owner selected"));
    assert!(text.contains("@a.service"));
    assert!(text.contains("@b.service"));
}

#[test]
fn lower_output_summary_keeps_missing_layout_observable() {
    assert!(
        lower_output_summary(&Err(io::Error::other("KScreen unavailable")))
            .contains("KScreen unavailable")
    );
    assert!(lower_output_summary(&Ok(vec![])).contains("No connected"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_confirmation_requires_fresh_eligible_layout() {
    let mut primary = sample_display("eDP", 3840, 2400, 0);
    primary.primary = true;
    let lower = sample_display("DisplayPort-0", 3840, 1100, 2400);
    assert!(display_trial_eligibility(&Ok(vec![primary.clone(), lower.clone()]), "x11").is_ok());
    assert!(display_trial_eligibility(&Ok(vec![primary, lower]), "wayland").is_err());
    assert!(display_trial_eligibility(&Ok(vec![]), "x11").is_err());
    assert!(
        display_trial_eligibility(&Err(io::Error::other("KScreen unavailable")), "x11").is_err()
    );
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn lower_output_summary_never_maps_panel_from_connector_name_alone() {
    let mut primary = sample_display("eDP", 3840, 2400, 0);
    primary.primary = true;
    let lower = sample_display("DisplayPort-0", 3840, 1100, 2400);
    let summary = lower_output_summary(&Ok(vec![primary, lower]));
    assert!(summary.contains("eDP"));
    assert!(summary.contains("DisplayPort-0"));
    assert!(summary.contains("owner confirmation"));
}

#[test]
fn keyboard_overview_is_brief_and_never_guesses_a_target() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/led_candidates");
    let inventory = inventory_keyboard_led_candidates(&root);
    assert!(keyboard_overview_text(&inventory).contains("Multiple keyboard LED candidates"));
    let mut candidates = inventory.expect("fake LEDs");
    candidates.truncate(1);
    let overview = keyboard_overview_text(&Ok(candidates));
    assert!(overview.contains("2 / 3"));
    assert!(overview.contains("candidate"));
    assert!(!overview.contains("DisplayPort"));
    assert!(keyboard_overview_text(&Ok(vec![])).contains("No keyboard LED candidate"));
    assert!(keyboard_overview_text(&Err(io::Error::other("denied"))).contains("denied"));
}

#[test]
fn empty_keyboard_inventory_does_not_claim_a_device() {
    assert_eq!(
        keyboard_text(Ok(vec![])),
        "No keyboard LED candidates found."
    );
}

#[test]
fn keyboard_fixture_reports_observed_level_without_selecting_ambiguous_candidates() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/led_candidates");
    let text = keyboard_text(inventory_keyboard_led_candidates(&root));
    assert!(
        text.contains(
            "2 candidate(s); current built-in mapping not reverified; selection ambiguous"
        )
    );
    assert!(text.contains("asus::kbd_backlight"));
    assert!(text.contains("Level: 2 / 3"));
    assert!(text.contains("Trigger: none"));
    assert!(text.contains("vendor::kbd_backlight"));
    assert!(text.contains("Level unavailable: invalid native brightness range"));
    assert!(!text.contains("InvalidRange("));
    assert!(!text.contains("Ok(BacklightStatus"));
}

#[test]
fn touchpad_candidate_error_does_not_hide_numberpad_uncertainty() {
    let text = touchpad_text(Ok(TouchpadInventory {
        candidates: vec![duo_control::input::TouchpadCandidateEvidence {
            input: "input2".into(),
            name: "Generic Touchpad".into(),
            hid: Err(io::Error::new(io::ErrorKind::NotFound, "missing uevent")),
        }],
        unreadable_inputs: vec![],
    }));
    assert!(text.contains("NumberPad state unverified"));
    assert!(text.contains("input2: Generic Touchpad"));
    assert!(text.contains("HID metadata unavailable: missing uevent"));
}

#[test]
fn display_observations_do_not_claim_the_duo_panel() {
    let text = display_text(Ok(vec![DisplayOutput {
        name: "DisplayPort-0".into(),
        connected: true,
        enabled: true,
        primary: false,
        priority: 2,
        scale: 1.0,
        rotation: 1,
        replication_source: 0,
        follow_preferred_mode: false,
        current_mode: Some(duo_control::display::DisplayMode {
            id: "session-id".into(),
            width: 3840,
            height: 1100,
            refresh_rate_hz: 60.02,
        }),
        position: duo_control::display::DisplayPosition { x: 0, y: 2400 },
    }]));
    assert!(text.contains("physical Duo panel not selected"));
    assert!(text.contains("DisplayPort-0: connected, enabled, not primary"));
    assert!(text.contains("3840×1100 @ 60.02 Hz"));
    assert!(text.contains("Priority: 2"));
    assert!(text.contains("Scale: 1"));
    assert!(text.contains("Rotation: 1"));
    assert!(text.contains("Replication source: 0"));
    assert!(text.contains("Follow preferred mode: false"));
    assert!(!text.contains("Some(DisplayMode"));
}

#[test]
fn absent_keyboard_root_is_an_error_not_an_empty_inventory() {
    let missing = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/missing-leds");
    let text = keyboard_text(inventory_keyboard_led_candidates(&missing));
    assert!(text.starts_with("Cannot read keyboard LEDs:"));
    assert!(!text.contains("No keyboard LED candidates"));
}

#[test]
fn a_single_keyboard_candidate_is_still_unverified() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/led_candidates");
    let mut candidates = inventory_keyboard_led_candidates(&root).expect("LED fixture");
    candidates.truncate(1);
    let text = keyboard_text(Ok(candidates));
    assert!(text.contains("1 candidate(s); current built-in mapping not reverified"));
    assert!(!text.contains("selection ambiguous"));
}

#[test]
fn stalled_service_does_not_block_core_refresh_or_accumulate_queries() {
    let mut core = RefreshTracker::default();
    let mut service = ServiceRefreshTracker::default();
    let request = service.begin().expect("first service query");
    for _ in 0..3 {
        let id = core.begin().expect("core refresh stays available");
        for surface in [Surface::Keyboard, Surface::Touchpads, Surface::Display] {
            assert!(core.receive(id, surface));
        }
        assert!(
            !core.busy(),
            "pending service must not block other surfaces"
        );
        assert!(
            service.begin().is_none(),
            "coalesce pending service queries"
        );
    }
    assert!(!service.receive(request.wrapping_sub(1)));
    assert!(service.receive(request));
    assert!(!service.receive(request));
    let next = service.begin().expect("query again after completion");
    assert!(!service.receive(request));
    assert!(service.receive(next));
}

#[test]
fn overview_actions_identify_their_target_for_screen_readers() {
    assert_eq!(
        action_name("Turn off", "lower screen"),
        "Turn off lower screen"
    );
    assert_eq!(action_name("Turn on", "NumberPad"), "Turn on NumberPad");
}

#[test]
fn focus_refresh_waits_for_a_return_and_skips_pending_edits() {
    let mut focus = FocusRefresh::default();
    assert!(!focus.changed(true, true, 0));
    assert!(!focus.changed(false, true, 0));
    assert!(!focus.changed(true, true, 1));
    assert!(!focus.changed(false, true, 0));
    assert!(!focus.changed(true, false, 0));
    assert!(!focus.changed(false, true, 0));
    assert!(focus.changed(true, true, 0));
    assert!(!focus.changed(true, true, 0));
}

#[test]
fn refresh_accepts_each_surface_once_and_prevents_overlapping_workers() {
    let mut tracker = RefreshTracker::default();
    let first = tracker.begin().expect("start initial refresh");
    assert!(
        tracker.begin().is_none(),
        "do not spawn a second KScreen query"
    );
    assert!(tracker.receive(first, Surface::Keyboard));
    assert!(!tracker.receive(first, Surface::Keyboard));
    assert!(!tracker.receive(first.wrapping_sub(1), Surface::Display));
    assert!(tracker.busy());
    assert!(tracker.receive(first, Surface::Touchpads));
    assert!(tracker.receive(first, Surface::Display));
    assert!(!tracker.busy());
    let second = tracker
        .begin()
        .expect("allow next refresh after completion");
    assert!(!tracker.receive(first, Surface::Keyboard));
    assert!(tracker.receive(second, Surface::Keyboard));
}

#[test]
fn kscreen_error_does_not_hide_other_sections() {
    assert!(display_text(Err(io::Error::other("no session"))).contains("no session"));
    assert!(
        touchpad_text(Ok(TouchpadInventory {
            candidates: vec![],
            unreadable_inputs: vec![],
        }))
        .contains("NumberPad state unverified")
    );
}
