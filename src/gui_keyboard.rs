//! Keyboard page, keyboard eligibility checks and write lifecycle.
#[cfg(feature = "desktop-alpha")]
use super::gui_brightness::auto_apply_brightness;
use super::gui_diagnostics::{keyboard_overview_text, keyboard_text};
use super::gui_widgets::{card, details, page, page_intro, section};
use libadwaita::{gtk, prelude::*};
#[cfg(any(
    feature = "experimental-writes",
    feature = "experimental-numberpad-writes"
))]
use std::{cell::Cell, rc::Rc};
#[cfg(feature = "experimental-writes")]
use {
    super::gui_brightness::keyboard_brightness_scale,
    super::gui_settings::remember_keyboard_level,
    duo_control::{
        backlight::{
            asusd::AsusdBackend,
            service::{BacklightService, WriteOutcome},
            sysfs::{CandidateEvidence, TriggerState, inventory_keyboard_led_candidates},
        },
        capabilities::{HostEvidence, observations::observe_host},
    },
    libadwaita::glib,
    std::{cell::RefCell, io, path::Path},
};
#[cfg(not(feature = "experimental-writes"))]
use {duo_control::backlight::sysfs::CandidateEvidence, std::io};
#[cfg(feature = "experimental-writes")]
pub(super) enum KeyboardOutcome {
    Applied(WriteOutcome),
    Refused(String),
    Uncertain(String),
}

#[cfg(feature = "experimental-writes")]
pub(super) fn keyboard_channel_outcome(
    received: Result<KeyboardOutcome, std::sync::mpsc::TryRecvError>,
) -> Option<KeyboardOutcome> {
    match received {
        Ok(outcome) => Some(outcome),
        Err(std::sync::mpsc::TryRecvError::Disconnected) => Some(KeyboardOutcome::Uncertain(
            "worker ended without a result".into(),
        )),
        Err(std::sync::mpsc::TryRecvError::Empty) => None,
    }
}

#[cfg(feature = "experimental-writes")]
fn run_keyboard_trial(level: u32) -> KeyboardOutcome {
    // Recheck from scratch on the worker; the GUI's earlier inventory is never write authority.
    let host = observe_host(
        Path::new("/sys/class/dmi/id"),
        &std::env::var("XDG_SESSION_TYPE").unwrap_or_default(),
    );
    let candidates = inventory_keyboard_led_candidates(Path::new("/sys/class/leds"));
    if let Err(reason) = keyboard_trial_target(&candidates, &host, level) {
        return KeyboardOutcome::Refused(reason.into());
    }
    let backend = match AsusdBackend::connect() {
        Ok(backend) => backend,
        Err(error) => {
            return KeyboardOutcome::Refused(format!("asusd compatibility unavailable: {error}"));
        }
    };
    let mut service = match BacklightService::new(backend.max_brightness(), backend) {
        Ok(service) => service,
        Err(error) => {
            return KeyboardOutcome::Refused(format!("invalid asusd brightness range: {error:?}"));
        }
    };
    match service.set(level) {
        Ok(outcome) => KeyboardOutcome::Applied(outcome),
        Err(error) => KeyboardOutcome::Uncertain(format!("{error:?}")),
    }
}

#[cfg(feature = "experimental-writes")]
pub(super) fn keyboard_action_request(
    eligible: bool,
    pending: bool,
    refreshing: bool,
    level: i32,
) -> Result<u32, &'static str> {
    if !eligible {
        return Err("keyboard control unavailable");
    }
    if pending || refreshing {
        return Err("another action or refresh is pending");
    }
    u32::try_from(level)
        .ok()
        .filter(|level| *level <= 3)
        .ok_or("brightness level must be 0 through 3")
}

#[cfg(feature = "experimental-writes")]
pub(super) fn keyboard_trial_target(
    candidates: &io::Result<Vec<CandidateEvidence>>,
    host: &io::Result<HostEvidence>,
    level: u32,
) -> Result<u32, &'static str> {
    let host = host
        .as_ref()
        .map_err(|_| "GX650RX DMI identity unavailable")?;
    if host.manufacturer != "ASUSTeK COMPUTER INC."
        || host.product != "ROG Zephyrus Duo 16 GX650RX_GX650RX"
        || host.board != "GX650RX"
    {
        return Err("not the recorded GX650RX DMI configuration");
    }
    let candidates = candidates
        .as_ref()
        .map_err(|_| "keyboard inventory unavailable")?;
    let [candidate] = candidates.as_slice() else {
        return Err("exactly one keyboard LED candidate is required");
    };
    let valid_usb = candidate.usb_interface.as_ref().is_ok_and(|usb| {
        usb.vendor_id == "0b05"
            && usb.product_id == "19b6"
            && usb.interface_class == "03"
            && usb.interface_subclass == "01"
            && usb.interface_protocol == "01"
    });
    if candidate.name != "asus::kbd_backlight" {
        return Err("keyboard LED name is not the exact GX650RX candidate");
    }
    if !candidate
        .driver
        .as_ref()
        .is_ok_and(|driver| driver == "asus")
    {
        return Err("ASUS HID keyboard driver unavailable or unexpected");
    }
    if !valid_usb {
        return Err("ASUS USB keyboard interface unavailable or unexpected");
    }
    if !matches!(candidate.trigger.as_ref(), Ok(TriggerState::Active(name)) if name == "none") {
        return Err("keyboard LED trigger must be readable and none");
    }
    if !matches!(candidate.level.as_ref(), Ok(value) if value.max == 3) {
        return Err("native keyboard brightness range unavailable or unexpected");
    }
    if level > 3 {
        return Err("brightness level must be 0 through 3");
    }
    Ok(level)
}

pub(super) struct KeyboardPage {
    pub(super) keyboard_page: gtk::Box,
    #[cfg(feature = "experimental-numberpad-writes")]
    pub(super) intro: gtk::Box,
    #[cfg(feature = "experimental-numberpad-writes")]
    pub(super) keyboard_details: gtk::Expander,
    keyboard_overview: gtk::Label,
    keyboard: gtk::Label,
    #[cfg(any(
        feature = "experimental-writes",
        feature = "experimental-numberpad-writes"
    ))]
    pub(super) keyboard_restore: Rc<Cell<u32>>,
    #[cfg(feature = "experimental-writes")]
    keyboard_eligible: Rc<Cell<bool>>,
    #[cfg(feature = "experimental-writes")]
    keyboard_switch: gtk::Switch,
    #[cfg(feature = "experimental-writes")]
    keyboard_level: gtk::Scale,
    #[cfg(feature = "experimental-writes")]
    keyboard_action_status: gtk::Label,
    #[cfg(feature = "experimental-writes")]
    keyboard_eligibility_status: gtk::Label,
    #[cfg(all(feature = "experimental-writes", not(feature = "desktop-alpha")))]
    keyboard_controls: gtk::Box,
}

impl KeyboardPage {
    pub(super) fn new() -> Self {
        let keyboard_page = page();
        let _keyboard_intro =
            page_intro(&keyboard_page, "Keyboard", "Adjust the keyboard backlight.");
        let keyboard_controls = gtk::Box::new(gtk::Orientation::Vertical, 12);
        let keyboard_heading = gtk::Label::new(Some("Keyboard backlight"));
        keyboard_heading.set_xalign(0.0);
        keyboard_heading.add_css_class("title-3");
        keyboard_heading.set_accessible_role(gtk::AccessibleRole::Heading);
        let keyboard_row = gtk::Box::new(gtk::Orientation::Horizontal, 12);
        keyboard_heading.set_hexpand(true);
        keyboard_heading.set_wrap(true);
        keyboard_row.append(&keyboard_heading);
        keyboard_controls.append(&keyboard_row);
        #[cfg(any(
            feature = "experimental-writes",
            feature = "experimental-numberpad-writes"
        ))]
        let keyboard_restore = Rc::new(std::cell::Cell::new(2_u32));
        #[cfg(feature = "experimental-writes")]
        let keyboard_switch = gtk::Switch::new();
        let keyboard_overview = gtk::Label::new(Some("Reading keyboard state…"));
        keyboard_overview.set_xalign(0.0);
        keyboard_overview.set_wrap(true);
        keyboard_controls.append(&keyboard_overview);
        #[cfg(feature = "experimental-writes")]
        let keyboard_eligibility_status = gtk::Label::new(Some("Checking keyboard availability…"));
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_eligibility_status.set_xalign(0.0);
            keyboard_eligibility_status.set_wrap(true);
            keyboard_eligibility_status.add_css_class("dim-label");
            keyboard_controls.append(&keyboard_eligibility_status);
        }
        #[cfg(not(feature = "experimental-writes"))]
        {
            let hint = gtk::Label::new(Some(
                "This build cannot change keyboard brightness. Close it and run make gui-keyboard to enable keyboard controls.",
            ));
            hint.set_xalign(0.0);
            hint.set_wrap(true);
            hint.set_selectable(true);
            keyboard_controls.append(&hint);
        }
        let (keyboard_section, keyboard) = section("Keyboard LED evidence");
        #[cfg(feature = "experimental-writes")]
        let keyboard_level = keyboard_brightness_scale();
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_switch.set_valign(gtk::Align::Center);
            keyboard_switch.set_sensitive(false);
            keyboard_switch
                .update_property(&[gtk::accessible::Property::Label("Keyboard backlight")]);
            keyboard_row.append(&keyboard_switch);
            let slider = keyboard_level.downgrade();
            let restore = keyboard_restore.clone();
            keyboard_switch.connect_active_notify(move |switch| {
                // Programmatic readback happens with both controls disabled.
                if switch.is_sensitive()
                    && let Some(slider) = slider.upgrade()
                {
                    slider.set_value(if switch.is_active() {
                        f64::from(restore.get())
                    } else {
                        0.0
                    });
                }
            });
            keyboard_level.add_css_class("brightness");
            keyboard_level.set_sensitive(false);
            keyboard_level.set_digits(0);
            keyboard_level.set_round_digits(0);
            keyboard_level.set_draw_value(true);
            keyboard_level.set_value(2.0);
            keyboard_level.add_mark(0.0, gtk::PositionType::Bottom, Some("Off"));
            keyboard_level.add_mark(1.0, gtk::PositionType::Bottom, None);
            keyboard_level.add_mark(2.0, gtk::PositionType::Bottom, None);
            keyboard_level.add_mark(3.0, gtk::PositionType::Bottom, Some("Max"));

            keyboard_level.update_property(&[gtk::accessible::Property::Label(
                "Native keyboard brightness level (0 to 3)",
            )]);
            keyboard_controls.append(&keyboard_level);
        }
        #[cfg(feature = "experimental-writes")]
        let keyboard_action_status = gtk::Label::new(None);
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_action_status.set_visible(false);
            keyboard_action_status
                .connect_label_notify(|label| label.set_visible(!label.text().is_empty()));
            keyboard_action_status.set_wrap(true);
            keyboard_action_status.set_xalign(0.0);
            keyboard_controls.append(&keyboard_action_status);
        }
        keyboard_page.append(&card(&keyboard_controls));
        let keyboard_details = details("Keyboard diagnostics", &keyboard_section);
        keyboard_page.append(&keyboard_details);

        #[cfg(feature = "experimental-writes")]
        let keyboard_eligible = Rc::new(std::cell::Cell::new(false));
        Self {
            keyboard_page,
            #[cfg(feature = "experimental-numberpad-writes")]
            intro: _keyboard_intro,
            #[cfg(feature = "experimental-numberpad-writes")]
            keyboard_details,
            keyboard_overview,
            keyboard,
            #[cfg(any(
                feature = "experimental-writes",
                feature = "experimental-numberpad-writes"
            ))]
            keyboard_restore,
            #[cfg(feature = "experimental-writes")]
            keyboard_eligible,
            #[cfg(feature = "experimental-writes")]
            keyboard_switch,
            #[cfg(feature = "experimental-writes")]
            keyboard_level,
            #[cfg(feature = "experimental-writes")]
            keyboard_action_status,
            #[cfg(feature = "experimental-writes")]
            keyboard_eligibility_status,
            #[cfg(all(feature = "experimental-writes", not(feature = "desktop-alpha")))]
            keyboard_controls,
        }
    }
}

#[cfg(feature = "experimental-writes")]
impl KeyboardPage {
    pub(super) fn connect_actions(&self, ctx: &super::ActionContext) {
        let Self {
            keyboard_restore,
            keyboard_eligible,
            keyboard_switch,
            keyboard_level,
            keyboard_action_status,
            #[cfg(not(feature = "desktop-alpha"))]
            keyboard_controls,
            ..
        } = self;
        let window = ctx.window;
        let refresh = ctx.refresh;
        let tracker = ctx.tracker;
        let action_pending = ctx.action_pending;
        #[cfg(feature = "desktop-alpha")]
        let edits = ctx.edits;
        let results = Rc::new(RefCell::new(
            None::<std::sync::mpsc::Receiver<KeyboardOutcome>>,
        ));
        let result_pending = action_pending.clone();
        let result_refresh = refresh.clone();
        let result_status = keyboard_action_status.clone();
        let result_level = keyboard_level.clone();
        let result_switch = keyboard_switch.clone();
        let result_restore = keyboard_restore.clone();
        let result_window = window.downgrade();
        let receiving_results = results.clone();
        glib::timeout_add_local(std::time::Duration::from_millis(100), move || {
            if result_window.upgrade().is_none() {
                return glib::ControlFlow::Break;
            }
            let outcome = receiving_results
                .borrow()
                .as_ref()
                .and_then(|receiver| keyboard_channel_outcome(receiver.try_recv()));
            if let Some(result) = outcome {
                receiving_results.borrow_mut().take();
                result_pending.set(false);
                result_refresh.set_sensitive(true);
                let message = match result {
                    KeyboardOutcome::Applied(outcome) => {
                        result_restore.set(remember_keyboard_level(
                            result_restore.get(),
                            outcome.observed,
                        ));
                        // The switch is still insensitive, so this cannot move the slider.
                        result_switch.set_active(outcome.observed != 0);
                        result_switch.set_sensitive(true);
                        return glib::ControlFlow::Continue;
                    }
                    KeyboardOutcome::Refused(reason) => {
                        format!("No keyboard write started: {reason}")
                    }
                    KeyboardOutcome::Uncertain(reason) => format!(
                        "Keyboard write outcome uncertain: {reason}. \
                    Do not retry automatically; inspect status and decide manually."
                    ),
                };
                result_level.set_sensitive(false);
                result_status.set_text(&message);
                result_refresh.emit_clicked();
            }
            glib::ControlFlow::Continue
        });
        let apply_pending = action_pending.clone();
        let apply_tracker = tracker.clone();
        let apply_refresh = refresh.clone();
        let apply_status = keyboard_action_status.clone();
        let apply_eligible = keyboard_eligible.clone();
        let apply_results = results.clone();
        let apply_switch = keyboard_switch.clone();
        let submit_keyboard = move |apply_level: &gtk::Scale| {
            let level = match keyboard_action_request(
                apply_eligible.get(),
                apply_pending.get(),
                apply_tracker.borrow().busy(),
                apply_level.value().round() as i32,
            ) {
                Ok(level) => level,
                Err(reason) => {
                    apply_status.set_text(&format!("No keyboard write started: {reason}"));
                    return;
                }
            };
            apply_switch.set_sensitive(false);

            apply_pending.set(true);
            apply_refresh.set_sensitive(false);
            apply_status.set_text("");
            let (sender, receiver) = std::sync::mpsc::channel();
            *apply_results.borrow_mut() = Some(receiver);
            std::thread::spawn(move || {
                let _ = sender.send(run_keyboard_trial(level));
            });
        };
        #[cfg(feature = "desktop-alpha")]
        auto_apply_brightness(
            keyboard_level,
            window,
            edits.clone(),
            action_pending.clone(),
            submit_keyboard,
        );
        #[cfg(not(feature = "desktop-alpha"))]
        {
            let confirm = gtk::CheckButton::with_label("Confirm this keyboard brightness change");
            let apply = gtk::Button::with_label("Apply brightness");
            apply.set_sensitive(false);
            keyboard_controls.append(&confirm);
            keyboard_controls.append(&apply);
            let reset = confirm.clone();
            keyboard_level.connect_value_changed(move |_| reset.set_active(false));
            let reset = confirm.clone();
            keyboard_level.connect_sensitive_notify(move |_| reset.set_active(false));
            let button = apply.downgrade();
            confirm.connect_toggled(move |check| {
                if let Some(button) = button.upgrade() {
                    button.set_sensitive(check.is_active());
                }
            });
            let level = keyboard_level.clone();
            apply.connect_clicked(move |_| {
                if confirm.is_active() && level.is_sensitive() {
                    confirm.set_active(false);
                    submit_keyboard(&level);
                }
            });
        }
    }
}

impl KeyboardPage {
    pub(super) fn begin_refresh(&self) {
        #[cfg(feature = "experimental-writes")]
        {
            self.keyboard_eligible.set(false);
            self.keyboard_eligibility_status
                .set_text("Checking current keyboard identity and trigger…");
            self.keyboard_switch.set_sensitive(false);
            self.keyboard_level.set_sensitive(false);
        }
        self.keyboard_overview
            .set_text("Refreshing keyboard state…");
        self.keyboard.set_text("Loading…");
    }
    pub(super) fn observe(
        &self,
        result: io::Result<Vec<CandidateEvidence>>,
        summary: String,
        eligibility: Result<(), String>,
    ) {
        self.keyboard_overview
            .set_text(&keyboard_overview_text(&result));
        #[cfg(feature = "experimental-writes")]
        {
            let eligible = eligibility.is_ok();
            self.keyboard_overview.set_visible(!eligible);
            self.keyboard_eligibility_status.set_visible(!eligible);
            self.keyboard_eligibility_status
                .set_text(&match &eligibility {
                    Ok(()) => "Keyboard brightness control is available.".to_owned(),
                    Err(reason) => {
                        format!("Keyboard control unavailable: {reason}. No write requested.")
                    }
                });
            self.keyboard_eligible.set(eligible);
        }
        #[cfg(not(feature = "experimental-writes"))]
        let _ = eligibility;
        #[cfg(feature = "experimental-writes")]
        if let Ok(candidates) = &result
            && let [candidate] = candidates.as_slice()
            && let Ok(level) = candidate.level.as_ref()
        {
            let observed = level.observed.value();
            if self.keyboard_eligible.get() {
                self.keyboard_restore.set(remember_keyboard_level(
                    self.keyboard_restore.get(),
                    observed,
                ));
            }
            self.keyboard_switch.set_active(observed != 0);
            self.keyboard_level.set_value(f64::from(observed));
        }
        self.keyboard
            .set_text(&format!("{}\n\n{summary}", keyboard_text(result)));
    }
    #[cfg(feature = "experimental-writes")]
    pub(super) fn update_sensitivity(&self, idle: bool) {
        let ready = idle && self.keyboard_eligible.get();
        self.keyboard_level.set_sensitive(ready);
        self.keyboard_switch.set_sensitive(ready);
    }
}
