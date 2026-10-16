#[cfg(feature = "experimental-display-writes")]
use clap::Parser;
use duo_control::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState,
    inventory_keyboard_led_candidates,
};
use duo_control::display::panel_backlight::{
    PanelBacklightObservation, observe_screenpad_backlight,
};
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::watchdog::WatchdogWorkerArgs;
use duo_control::display::{DisplayOutput, inventory_displays};
use duo_control::input::{TouchpadInventory, inventory_touchpads};
use libadwaita::{self as adw, glib, gtk, prelude::*};
use std::cell::RefCell;
use std::io;
use std::path::Path;
use std::rc::Rc;

#[derive(Clone, Copy)]
enum Surface {
    Keyboard,
    Touchpads,
    Display,
}

impl Surface {
    fn bit(self) -> u8 {
        match self {
            Self::Keyboard => 1,
            Self::Touchpads => 2,
            Self::Display => 4,
        }
    }
}

#[derive(Default)]
struct RefreshTracker {
    generation: u64,
    pending: u8,
}

impl RefreshTracker {
    fn begin(&mut self) -> Option<u64> {
        if self.busy() {
            return None;
        }
        self.generation = self.generation.wrapping_add(1);
        self.pending = Surface::Keyboard.bit() | Surface::Touchpads.bit() | Surface::Display.bit();
        Some(self.generation)
    }

    fn receive(&mut self, generation: u64, surface: Surface) -> bool {
        let bit = surface.bit();
        if generation != self.generation || self.pending & bit == 0 {
            return false;
        }
        self.pending &= !bit;
        true
    }

    fn busy(&self) -> bool {
        self.pending != 0
    }
}

enum Observation {
    Keyboard(io::Result<Vec<CandidateEvidence>>),
    Touchpads(io::Result<TouchpadInventory>),
    Display(
        io::Result<Vec<DisplayOutput>>,
        io::Result<Option<PanelBacklightObservation>>,
    ),
}

impl Observation {
    fn surface(&self) -> Surface {
        match self {
            Self::Keyboard(_) => Surface::Keyboard,
            Self::Touchpads(_) => Surface::Touchpads,
            Self::Display(_, _) => Surface::Display,
        }
    }
}

fn level_error(error: &LedReadError) -> String {
    match error {
        LedReadError::Io { attribute, source } => format!("cannot read {attribute}: {source}"),
        LedReadError::InvalidNumber(attribute) => format!("invalid {attribute} value"),
        LedReadError::InvalidRange(_) => "invalid native brightness range".into(),
        LedReadError::InvalidLevel(_) => "observed level outside native range".into(),
    }
}

fn trigger_error(error: &TriggerReadError) -> String {
    match error {
        TriggerReadError::Io(source) => format!("cannot read trigger: {source}"),
        TriggerReadError::InvalidFormat => "invalid trigger format".into(),
    }
}

fn keyboard_text(result: io::Result<Vec<CandidateEvidence>>) -> String {
    match result {
        Err(error) => format!("Cannot read keyboard LEDs: {error}"),
        Ok(candidates) if candidates.is_empty() => "No keyboard LED candidates found.".into(),
        Ok(candidates) => {
            let count = candidates.len();
            let mut lines = vec![format!(
                "{count} candidate(s); identity unverified{}.",
                if count > 1 {
                    "; selection ambiguous"
                } else {
                    ""
                }
            )];
            for candidate in candidates {
                lines.push(candidate.name);
                lines.push(match candidate.level {
                    Ok(level) => format!("  Level: {} / {}", level.observed.value(), level.max),
                    Err(error) => format!("  Level unavailable: {}", level_error(&error)),
                });
                lines.push(match candidate.trigger {
                    Ok(TriggerState::Active(trigger)) => {
                        format!("  Trigger: {trigger}")
                    }
                    Ok(TriggerState::Missing) => "  Trigger attribute missing".into(),
                    Err(error) => format!("  Trigger unavailable: {}", trigger_error(&error)),
                });
                lines.push(match candidate.driver {
                    Ok(driver) => format!("  Driver: {driver}"),
                    Err(error) => format!("  Driver unavailable: {error}"),
                });
                lines.push(match candidate.usb_interface {
                    Ok(usb) => format!(
                        "  USB interface: {}:{} class {}/{}/{}",
                        usb.vendor_id,
                        usb.product_id,
                        usb.interface_class,
                        usb.interface_subclass,
                        usb.interface_protocol
                    ),
                    Err(error) => format!("  USB interface unavailable: {error}"),
                });
            }
            lines.join("\n")
        }
    }
}

fn touchpad_text(result: io::Result<TouchpadInventory>) -> String {
    match result {
        Err(error) => format!("Cannot read touchpad metadata: {error}"),
        Ok(inventory) => {
            let mut lines = vec!["NumberPad state unverified; no toggle available.".to_owned()];
            if inventory.candidates.is_empty() {
                lines.push("No touchpad-name candidates found.".into());
            }
            for candidate in inventory.candidates {
                lines.push(format!("{}: {}", candidate.input, candidate.name));
                lines.push(match candidate.hid {
                    Ok(hid) => format!("  HID: {} ({}), driver {}", hid.name, hid.id, hid.driver),
                    Err(error) => format!("  HID metadata unavailable: {error}"),
                });
            }
            for issue in inventory.unreadable_inputs {
                lines.push(format!(
                    "{}: name unreadable: {}",
                    issue.input, issue.source
                ));
            }
            lines.join("\n")
        }
    }
}

fn display_text(result: io::Result<Vec<DisplayOutput>>) -> String {
    match result {
        Err(error) => format!("KDE display inventory unavailable: {error}"),
        Ok(outputs) if outputs.is_empty() => "No display outputs reported by KScreen.".into(),
        Ok(outputs) => {
            let mut lines =
                vec!["KScreen connector names; physical Duo panel not selected.".to_owned()];
            for output in outputs {
                lines.push(format!(
                    "{}: {}, {}, {}",
                    output.name,
                    if output.connected {
                        "connected"
                    } else {
                        "disconnected"
                    },
                    if output.enabled {
                        "enabled"
                    } else {
                        "disabled"
                    },
                    if output.primary {
                        "primary"
                    } else {
                        "not primary"
                    },
                ));
                lines.push(match output.current_mode {
                    Some(mode) => format!(
                        "  Mode: {}×{} @ {:.2} Hz (session ID {})",
                        mode.width, mode.height, mode.refresh_rate_hz, mode.id
                    ),
                    None => "  No current mode".into(),
                });
                lines.push(format!(
                    "  Position: {},{}",
                    output.position.x, output.position.y
                ));
                lines.push(format!("  Priority: {}", output.priority));
                lines.push(format!("  Scale: {}", output.scale));
                lines.push(format!("  Rotation: {}", output.rotation));
                lines.push(format!(
                    "  Replication source: {}",
                    output.replication_source
                ));
                lines.push(format!(
                    "  Follow preferred mode: {}",
                    output.follow_preferred_mode
                ));
            }
            lines.join("\n")
        }
    }
}

fn lower_brightness_text(result: io::Result<Option<PanelBacklightObservation>>) -> String {
    match result {
        Ok(Some(value)) => format!(
            "ScreenPad backlight candidate: requested {} / {}, actual {} / {} ({}). Lower-panel identity and write behavior unverified; brightness control unavailable.",
            value.brightness,
            value.max_brightness,
            value.actual_brightness,
            value.max_brightness,
            value.kind
        ),
        Ok(None) => "No ScreenPad backlight candidate; brightness control unavailable.".into(),
        Err(error) => format!(
            "Cannot read ScreenPad backlight candidate: {error}; brightness control unavailable."
        ),
    }
}

fn section(title: &str) -> (gtk::Box, gtk::Label) {
    let container = gtk::Box::new(gtk::Orientation::Vertical, 6);
    let heading = gtk::Label::new(Some(title));
    heading.set_xalign(0.0);
    heading.add_css_class("heading");
    heading.set_accessible_role(gtk::AccessibleRole::Heading);
    let detail = gtk::Label::new(Some("Loading…"));
    detail.set_xalign(0.0);
    detail.set_wrap(true);
    detail.set_selectable(true);
    container.append(&heading);
    container.append(&detail);
    (container, detail)
}

#[cfg(feature = "experimental-display-writes")]
#[derive(Parser)]
struct HiddenWorker {
    #[command(flatten)]
    request: WatchdogWorkerArgs,
}

fn main() {
    #[cfg(feature = "experimental-display-writes")]
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("__display-watchdog")) {
        let result = HiddenWorker::try_parse_from(std::env::args_os().skip(1))
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidInput, error))
            .and_then(|worker| worker.request.run());
        if let Err(error) = result {
            eprintln!("display watchdog error: {error}");
            std::process::exit(1);
        }
        return;
    }

    let app = adw::Application::builder()
        .application_id("io.github.duo_control.DuoControl")
        .build();

    app.connect_activate(|app| {
        if let Some(window) = app.windows().first() {
            window.present();
            return;
        }

        let content = gtk::Box::new(gtk::Orientation::Vertical, 18);
        content.set_margin_top(24);
        content.set_margin_bottom(24);
        content.set_margin_start(24);
        content.set_margin_end(24);

        let refresh = gtk::Button::with_label("Refresh observations");
        content.append(&refresh);
        let (keyboard_section, keyboard) = section("Keyboard LED candidates");
        let (touchpad_section, touchpad) = section("Touchpad metadata");
        let (display_section, display) = section("Display outputs");
        content.append(&keyboard_section);
        content.append(&touchpad_section);
        content.append(&display_section);
        let (lower_section, lower_status) = section("Lower-screen controls (not yet verified)");
        let brightness_scale = gtk::Scale::with_range(gtk::Orientation::Horizontal, 0.0, 1.0, 1.0);
        brightness_scale.set_sensitive(false);
        brightness_scale.update_property(&[gtk::accessible::Property::Label(
            "Lower-screen physical brightness unavailable",
        )]);
        lower_section.append(&brightness_scale);
        content.append(&lower_section);

        let scroll = gtk::ScrolledWindow::new();
        scroll.set_vexpand(true);
        scroll.set_child(Some(&content));

        let header = adw::HeaderBar::new();
        header.set_show_start_title_buttons(false);
        header.set_show_end_title_buttons(false);
        let close_button = gtk::Button::from_icon_name("window-close-symbolic");
        close_button.set_tooltip_text(Some("Close window"));
        close_button.update_property(&[gtk::accessible::Property::Label("Close window")]);
        header.pack_end(&close_button);

        let layout = gtk::Box::new(gtk::Orientation::Vertical, 0);
        layout.append(&header);
        layout.append(&scroll);
        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title("Duo Control — read-only")
            .default_width(720)
            .default_height(560)
            .content(&layout)
            .build();
        let close_window = window.downgrade();
        close_button.connect_clicked(move |_| {
            if let Some(window) = close_window.upgrade() {
                window.close();
            }
        });

        let tracker = Rc::new(RefCell::new(RefreshTracker::default()));
        let (sender, receiver) = std::sync::mpsc::channel::<(u64, Observation)>();
        let receiving_tracker = tracker.clone();
        let window_weak = window.downgrade();
        let receiving_refresh = refresh.clone();
        let loading_keyboard = keyboard.clone();
        let loading_touchpad = touchpad.clone();
        let loading_display = display.clone();
        let loading_lower = lower_status.clone();
        let receiving_scale = brightness_scale.clone();
        glib::timeout_add_local(std::time::Duration::from_millis(50), move || {
            if window_weak.upgrade().is_none() {
                return glib::ControlFlow::Break;
            }
            while let Ok((id, observation)) = receiver.try_recv() {
                let mut tracker = receiving_tracker.borrow_mut();
                if !tracker.receive(id, observation.surface()) {
                    continue;
                }
                receiving_refresh.set_sensitive(!tracker.busy());
                drop(tracker);
                match observation {
                    Observation::Keyboard(result) => keyboard.set_text(&keyboard_text(result)),
                    Observation::Touchpads(result) => touchpad.set_text(&touchpad_text(result)),
                    Observation::Display(result, backlight) => {
                        display.set_text(&display_text(result));
                        if let Ok(Some(value)) = &backlight {
                            receiving_scale.set_range(0.0, f64::from(value.max_brightness));
                            receiving_scale.set_value(f64::from(value.actual_brightness));
                        }
                        lower_status.set_text(&lower_brightness_text(backlight));
                    }
                }
            }
            glib::ControlFlow::Continue
        });

        refresh.connect_clicked(move |button| {
            let Some(id) = tracker.borrow_mut().begin() else {
                return;
            };
            button.set_sensitive(false);
            loading_keyboard.set_text("Loading…");
            loading_touchpad.set_text("Loading…");
            loading_display.set_text("Loading…");
            loading_lower.set_text("Loading…");

            let keyboard_sender = sender.clone();
            std::thread::spawn(move || {
                let result = inventory_keyboard_led_candidates(Path::new("/sys/class/leds"));
                let _ = keyboard_sender.send((id, Observation::Keyboard(result)));
            });
            let touchpad_sender = sender.clone();
            std::thread::spawn(move || {
                let result = inventory_touchpads(Path::new("/sys/class/input"));
                let _ = touchpad_sender.send((id, Observation::Touchpads(result)));
            });
            let display_sender = sender.clone();
            std::thread::spawn(move || {
                let _ = display_sender.send((
                    id,
                    Observation::Display(
                        inventory_displays(),
                        observe_screenpad_backlight(Path::new("/sys/class/backlight")),
                    ),
                ));
            });
        });
        window.present();
        refresh.emit_clicked();
    });

    app.run();
}

#[cfg(test)]
mod tests {
    use super::*;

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
        assert!(text.contains("2 candidate(s); identity unverified; selection ambiguous"));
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
        assert!(text.contains("1 candidate(s); identity unverified"));
        assert!(!text.contains("selection ambiguous"));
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
}
