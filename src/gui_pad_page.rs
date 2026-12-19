//! NumberPad widgets shared by the inspection and alpha builds.
use super::gui_widgets::{card, details, page, page_intro, section};
use super::{
    Observation,
    gui_numberpad::{NumberPadView, PadBackend, request_numberpad_mode},
};
#[cfg(feature = "experimental-numberpad-writes")]
use super::{gui_numberpad::numberpad_button_label, gui_widgets::label_action};
use libadwaita::{gtk, prelude::*};
use std::{cell::Cell, io, rc::Rc, sync::mpsc::Sender};
pub(super) struct PadPage {
    mode: Rc<Cell<Option<(PadBackend, bool)>>>,
    pending: Rc<Cell<bool>>,
    action_id: Rc<Cell<u64>>,
    pub(super) numberpad_page: gtk::Box,
    #[cfg(feature = "experimental-numberpad-writes")]
    pub(super) intro: gtk::Box,
    pub(super) touchpad: gtk::Label,
    numberpad_state: gtk::Label,
    pub(super) numberpad_service_status: gtk::Label,
    numberpad_toggle: gtk::Button,
    numberpad_control_status: gtk::Label,
    numlock_consent: gtk::CheckButton,
}

impl PadPage {
    pub(super) fn new() -> Self {
        let (touchpad_section, touchpad) = section("Touchpad metadata");
        let numberpad_page = page();
        let _numberpad_intro = page_intro(
            &numberpad_page,
            "NumberPad",
            "Check the touchpad’s pointer or numeric input mode.",
        );
        let numberpad_overview = gtk::Box::new(gtk::Orientation::Vertical, 12);
        let numberpad_heading = gtk::Label::new(Some("NumberPad"));
        numberpad_heading.set_xalign(0.0);
        numberpad_heading.set_wrap(true);
        numberpad_heading.add_css_class("title-3");
        numberpad_heading.set_accessible_role(gtk::AccessibleRole::Heading);
        numberpad_overview.append(&numberpad_heading);
        let numberpad_state = gtk::Label::new(Some("Checking mode…"));
        numberpad_state.set_xalign(0.0);
        numberpad_state.set_wrap(true);
        numberpad_state.add_css_class("heading");
        numberpad_overview.append(&numberpad_state);
        let numberpad_control_status = gtk::Label::new(None);
        numberpad_control_status.set_xalign(0.0);
        numberpad_control_status.set_wrap(true);
        numberpad_overview.append(&numberpad_control_status);
        let numberpad_toggle = gtk::Button::with_label("Checking…");
        numberpad_toggle.set_halign(gtk::Align::Start);
        numberpad_toggle.set_sensitive(false);
        numberpad_toggle.add_css_class("suggested-action");
        numberpad_toggle.add_css_class("duo-primary");
        let numlock_consent = gtk::CheckButton::with_label("Also change system Num Lock");
        numlock_consent.set_tooltip_text(Some("This changes Num Lock for all keyboards, including external keyboards, for this request."));
        numlock_consent.set_visible(false);
        #[cfg(feature = "experimental-numberpad-writes")]
        {
            numberpad_overview.append(&numlock_consent);
            numberpad_overview.append(&numberpad_toggle);
        }
        numberpad_page.append(&card(&numberpad_overview));

        let numberpad_service_status =
            gtk::Label::new(Some("Reading external NumberPad service status…"));
        numberpad_service_status.set_xalign(0.0);
        numberpad_service_status.set_wrap(true);
        numberpad_service_status.set_selectable(true);
        touchpad_section.prepend(&numberpad_service_status);
        if !cfg!(feature = "experimental-numberpad-writes") {
            numberpad_page.append(&details(
                "Touchpad identification details",
                &touchpad_section,
            ));
        }

        Self {
            mode: Rc::new(Cell::new(None)),
            pending: Rc::new(Cell::new(false)),
            action_id: Rc::new(Cell::new(0)),
            numberpad_page,
            #[cfg(feature = "experimental-numberpad-writes")]
            intro: _numberpad_intro,
            touchpad,
            numberpad_state,
            numberpad_service_status,
            numberpad_toggle,
            numberpad_control_status,
            numlock_consent,
        }
    }
}

impl PadPage {
    pub(super) fn connect(&self, sender: Sender<(u64, Observation)>) -> impl Fn() + use<> {
        let request_numberpad = {
            let sender = sender.clone();
            let pending = self.pending.clone();
            let action_id = self.action_id.clone();
            let status = self.numberpad_state.clone();
            let toggle = self.numberpad_toggle.downgrade();
            Rc::new(move |desired: Option<(PadBackend, bool)>| {
                if pending.replace(true) {
                    return;
                }
                let next_id = action_id.get().wrapping_add(1);
                action_id.set(next_id);
                if let Some(toggle) = toggle.upgrade() {
                    toggle.set_sensitive(false);
                }
                status.set_text(if desired.is_some() {
                    "Changing mode…"
                } else {
                    "Checking mode…"
                });
                let sender = sender.clone();
                std::thread::spawn(move || {
                    let result = std::panic::catch_unwind(|| request_numberpad_mode(desired))
                        .unwrap_or_else(|_| {
                            Err(io::Error::other(
                                "NumberPad worker stopped. Mode uncertain.",
                            ))
                        });
                    let _ = sender.send((next_id, Observation::NumberPadControl(result)));
                });
            })
        };
        #[cfg(feature = "experimental-numberpad-writes")]
        {
            let toggle_request = request_numberpad.clone();
            let toggle_mode = self.mode.clone();
            let consent = self.numlock_consent.clone();
            let toggle = self.numberpad_toggle.downgrade();
            let pending = self.pending.clone();
            self.numlock_consent.connect_toggled(move |check| {
                if let Some(button) = toggle.upgrade() {
                    button.set_sensitive(check.is_active() && !pending.get());
                }
            });
            self.numberpad_toggle.connect_clicked(move |_| {
                if let Some((backend, enabled)) = toggle_mode.get() {
                    if backend == PadBackend::SystemNumLock && !consent.is_active() {
                        return;
                    }
                    consent.set_active(false);
                    toggle_request(Some((backend, !enabled)));
                }
            });
        }
        move || request_numberpad(None)
    }
    pub(super) fn pending(&self) -> Rc<Cell<bool>> {
        self.pending.clone()
    }
    pub(super) fn receive(&self, id: u64, result: io::Result<NumberPadView>) {
        if id != self.action_id.get() {
            return;
        }
        self.pending.set(false);
        let (backend, enabled, detail) = match result {
            Ok(view) => (view.backend, view.enabled, view.detail),
            Err(error) => (
                PadBackend::Service,
                None,
                format!("{error}. Refresh to check again."),
            ),
        };
        self.mode.set(enabled.map(|mode| (backend, mode)));
        let legacy = backend == PadBackend::SystemNumLock;
        self.numlock_consent.set_active(false);
        self.numlock_consent
            .set_visible(legacy && enabled.is_some());
        self.numberpad_state.set_text(match enabled {
            Some(true) => "Driver reports · Numeric mode",
            Some(false) => "Driver reports · Pointer mode",
            None => "Mode unavailable",
        });
        self.numberpad_control_status.set_text(&detail);
        #[cfg(feature = "experimental-numberpad-writes")]
        {
            label_action(
                &self.numberpad_toggle,
                numberpad_button_label(enabled),
                "NumberPad",
            );
            self.numberpad_toggle
                .set_sensitive(enabled.is_some() && !legacy);
        }
    }
}
