//! Lower-screen page, timed trial and feature-gated display mutations.
#[cfg(all(
    feature = "experimental-display-writes",
    feature = "experimental-screenpad-brightness"
))]
use super::gui_brightness::auto_apply_brightness;
use super::gui_diagnostics::{display_text, lower_brightness_text, lower_output_summary};
#[cfg(feature = "experimental-touch-routing")]
use super::gui_touch;
use super::gui_widgets::{card, details, page, page_intro, section};
use duo_control::display::panel_backlight::PanelBacklightObservation;
#[cfg(all(
    feature = "experimental-display-writes",
    feature = "experimental-screenpad-brightness"
))]
use duo_control::display::screenpad_brightness::{MAX_LEVEL, MIN_LEVEL};
#[cfg(feature = "experimental-display-power")]
use duo_control::display::watchdog::set_lower_screen_power;
use libadwaita::{gtk, prelude::*};
#[cfg(feature = "experimental-display-writes")]
use {super::gui_widgets::label_action, duo_control::display::watchdog::lower_screen_power_state};
#[cfg(not(feature = "experimental-display-writes"))]
use {duo_control::display::DisplayOutput, std::io};
#[cfg(feature = "experimental-display-writes")]
use {
    duo_control::display::{
        DisplayOutput, DisplayRestorePoint, inventory_displays, plan_display_disable,
        watchdog::{temporarily_disable_output, validate_gx650rx_lower_layout},
    },
    libadwaita::glib,
    std::{cell::Cell, io, rc::Rc},
};
#[cfg(feature = "experimental-display-writes")]
enum TrialOutcome {
    Restored,
    #[cfg(feature = "experimental-display-power")]
    Power(io::Result<()>, bool),
    #[cfg(all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    ))]
    Brightness(io::Result<u32>),
    Refused(io::Error),
    WatchdogFailed(io::Error),
}

#[cfg(feature = "experimental-display-writes")]
pub(super) fn plan_gui_trial(
    outputs: &[DisplayOutput],
    confirmed_name: &str,
    session: &str,
) -> io::Result<DisplayRestorePoint> {
    if session != "x11" {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "timed GUI trial requires an X11 session",
        ));
    }
    // No connector name alone establishes panel identity; a new session requires the owner's confirmation.
    if confirmed_name != "DisplayPort-0" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "only the owner-confirmed DisplayPort-0 mapping is eligible",
        ));
    }
    let point = plan_display_disable(outputs, confirmed_name).map_err(|error| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("cannot plan timed display trial: {error:?}"),
        )
    })?;
    validate_gx650rx_lower_layout(outputs)?;
    Ok(point)
}

#[cfg(feature = "experimental-display-writes")]
pub(super) fn display_trial_eligibility(
    result: &io::Result<Vec<DisplayOutput>>,
    session: &str,
) -> Result<(), String> {
    let outputs = result.as_ref().map_err(|error| error.to_string())?;
    plan_gui_trial(outputs, "DisplayPort-0", session)
        .map(|_| ())
        .map_err(|error| error.to_string())
}

pub(super) struct LowerPage {
    #[cfg(all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    ))]
    panel_available: Cell<bool>,
    pub(super) lower_page: gtk::Box,
    #[cfg(feature = "experimental-numberpad-writes")]
    pub(super) intro: gtk::Box,
    #[cfg(feature = "experimental-numberpad-writes")]
    pub(super) display_details: gtk::Expander,
    lower_status: gtk::Label,
    display: gtk::Label,
    lower_outputs: gtk::Label,
    #[cfg(any(
        feature = "experimental-display-writes",
        feature = "experimental-numberpad-writes"
    ))]
    pub(super) timed_off: gtk::Button,
    #[cfg(feature = "experimental-display-writes")]
    display_eligible: Rc<Cell<bool>>,
    #[cfg(feature = "experimental-display-writes")]
    power_state: Rc<Cell<Option<bool>>>,
    #[cfg(feature = "experimental-display-writes")]
    power: gtk::Button,
    #[cfg(feature = "experimental-display-writes")]
    confirmation: gtk::CheckButton,
    #[cfg(feature = "experimental-display-writes")]
    trial_status: gtk::Label,
    #[cfg(feature = "experimental-display-writes")]
    display_eligibility_status: gtk::Label,
    #[cfg(all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    ))]
    panel_feedback: gtk::Label,
    #[cfg(all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    ))]
    panel_level: gtk::Scale,
}

impl LowerPage {
    pub(super) fn new() -> Self {
        let (display_section, display) = section("KScreen output inventory");
        let lower_page = page();
        let _lower_intro = page_intro(&lower_page, "Lower screen", "Manage the secondary display.");
        let (lower_section, lower_status) = section("Lower screen");
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        let panel_level = gtk::Scale::with_range(
            gtk::Orientation::Horizontal,
            f64::from(MIN_LEVEL),
            f64::from(MAX_LEVEL),
            1.0,
        );
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            let label = gtk::Label::new(Some("Brightness"));
            panel_level
                .set_tooltip_text(Some(&format!("Brightness range: {MIN_LEVEL}–{MAX_LEVEL}")));
            label.set_xalign(0.0);
            label.set_wrap(true);
            lower_section.append(&label);
            panel_level.update_property(&[gtk::accessible::Property::Label(&format!(
                "Target lower-screen brightness, native level {MIN_LEVEL} to {MAX_LEVEL}"
            ))]);
            panel_level.set_sensitive(false);
            panel_level.add_css_class("brightness");
            panel_level.set_digits(0);
            panel_level.set_round_digits(0);
            panel_level.set_draw_value(true);
            lower_section.append(&panel_level);
        }
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        let panel_feedback = gtk::Label::new(None);
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            panel_feedback.set_visible(false);
            panel_feedback
                .connect_label_notify(|label| label.set_visible(!label.text().is_empty()));
            panel_feedback.set_xalign(0.0);
            panel_feedback.set_wrap(true);
            lower_section.append(&panel_feedback);
            lower_section.append(&gtk::Separator::new(gtk::Orientation::Horizontal));
        }
        let timed_off = gtk::Button::with_label("Turn off for 3 seconds");
        timed_off.set_sensitive(false);
        timed_off.set_halign(gtk::Align::Start);
        timed_off.set_tooltip_text(Some(
            "Automatically restore the lower screen after three seconds",
        ));
        #[cfg(feature = "experimental-display-writes")]
        let trial_status = gtk::Label::new(None);
        #[cfg(feature = "experimental-display-writes")]
        {
            trial_status.set_wrap(true);
            trial_status.set_xalign(0.0);
            lower_section.append(&trial_status);
        }
        let lower_outputs = gtk::Label::new(Some("Reading connected KScreen outputs…"));
        lower_outputs.set_xalign(0.0);
        lower_outputs.set_wrap(true);
        lower_outputs.set_selectable(true);
        display_section.prepend(&lower_outputs);

        #[cfg(feature = "experimental-display-writes")]
        let display_eligibility_status = gtk::Label::new(Some("Checking display layout…"));
        #[cfg(feature = "experimental-display-writes")]
        {
            display_eligibility_status.set_xalign(0.0);
            display_eligibility_status.set_wrap(true);
            lower_section.append(&display_eligibility_status);
        }
        #[cfg(feature = "experimental-display-writes")]
        let confirmation =
            gtk::CheckButton::with_label("I confirm the lower screen is the one to turn off");
        #[cfg(feature = "experimental-display-writes")]
        {
            confirmation.set_sensitive(false);
            lower_section.append(&confirmation);
        }
        #[cfg(not(feature = "experimental-display-writes"))]
        {
            let unavailable = gtk::Label::new(Some("Timed off is not available in this build."));
            unavailable.set_wrap(true);
            lower_section.append(&unavailable);
        }
        #[cfg(feature = "experimental-display-writes")]
        let power = gtk::Button::with_label("Turn off");
        #[cfg(feature = "experimental-display-writes")]
        {
            power.set_halign(gtk::Align::Start);
            power.add_css_class("suggested-action");
            power.add_css_class("duo-primary");
            power.set_sensitive(false);
            #[cfg(feature = "experimental-display-power")]
            lower_section.append(&power);
        }
        lower_section.append(&timed_off);

        lower_page.append(&card(&lower_section));
        #[cfg(feature = "experimental-touch-routing")]
        {
            let controls = gtk::Box::new(gtk::Orientation::Vertical, 8);
            let button = gtk::Button::with_label("Touch destination…");
            button.set_halign(gtk::Align::Start);
            let hint = gtk::Label::new(Some(
                "Choose which screen receives finger touches from the lower screen.",
            ));
            hint.set_wrap(true);
            hint.set_xalign(0.0);
            controls.append(&button);
            controls.append(&hint);
            button.connect_clicked(move |button| {
                if let Some(window) = button.root().and_downcast::<gtk::Window>()
                    && let Err(error) = gui_touch::open(&window)
                {
                    hint.set_text(&format!("Touch destination unavailable: {error}"));
                }
            });
            lower_page.append(&card(&controls));
        }
        let display_details = details("Display diagnostics", &display_section);
        lower_page.append(&display_details);

        #[cfg(feature = "experimental-display-writes")]
        let power_state = Rc::new(std::cell::Cell::new(None::<bool>));
        #[cfg(feature = "experimental-display-writes")]
        let display_eligible = Rc::new(std::cell::Cell::new(false));
        Self {
            #[cfg(all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            ))]
            panel_available: Cell::new(false),
            lower_page,
            #[cfg(feature = "experimental-numberpad-writes")]
            intro: _lower_intro,
            #[cfg(feature = "experimental-numberpad-writes")]
            display_details,
            lower_status,
            display,
            lower_outputs,
            #[cfg(any(
                feature = "experimental-display-writes",
                feature = "experimental-numberpad-writes"
            ))]
            timed_off,
            #[cfg(feature = "experimental-display-writes")]
            display_eligible,
            #[cfg(feature = "experimental-display-writes")]
            power_state,
            #[cfg(feature = "experimental-display-writes")]
            power,
            #[cfg(feature = "experimental-display-writes")]
            confirmation,
            #[cfg(feature = "experimental-display-writes")]
            trial_status,
            #[cfg(feature = "experimental-display-writes")]
            display_eligibility_status,
            #[cfg(all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            ))]
            panel_feedback,
            #[cfg(all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            ))]
            panel_level,
        }
    }
}

// Keep the display lock alive on normal window closure, even after a helper timeout.
#[cfg(all(
    feature = "experimental-display-writes",
    any(
        feature = "experimental-display-power",
        feature = "experimental-screenpad-brightness"
    )
))]
fn hold_for_display_worker(widget: &impl IsA<gtk::Widget>, worker: std::thread::JoinHandle<()>) {
    let Some(app) = widget
        .root()
        .and_then(|root| root.downcast::<gtk::Window>().ok())
        .and_then(|window| window.application())
    else {
        return;
    };
    let hold = app.hold();
    glib::timeout_add_local(std::time::Duration::from_millis(100), move || {
        let _keep_alive = &hold;
        if !worker.is_finished() {
            return glib::ControlFlow::Continue;
        }
        #[cfg(feature = "experimental-screenpad-brightness")]
        if duo_control::display::screenpad_brightness::writer_pending() {
            return glib::ControlFlow::Continue;
        }
        glib::ControlFlow::Break
    });
}

#[cfg(feature = "experimental-display-writes")]
impl LowerPage {
    pub(super) fn connect_actions(&self, ctx: &super::ActionContext) {
        let Self {
            timed_off,
            display_eligible,
            power_state,
            power,
            confirmation,
            trial_status,
            #[cfg(feature = "experimental-screenpad-brightness")]
            panel_feedback,
            #[cfg(feature = "experimental-screenpad-brightness")]
            panel_level,
            ..
        } = self;
        let window = ctx.window;
        let refresh = ctx.refresh;
        let tracker = ctx.tracker;
        let action_pending = ctx.action_pending;
        #[cfg(feature = "experimental-screenpad-brightness")]
        let edits = ctx.edits;
        let (action_sender, action_receiver) = std::sync::mpsc::channel::<TrialOutcome>();
        let pending = action_pending.clone();
        let enabled_button = timed_off.downgrade();
        let toggled_pending = pending.clone();
        let toggled_tracker = tracker.clone();
        let toggled_eligible = display_eligible.clone();
        let toggled_power = power.downgrade();
        let toggled_power_state = power_state.clone();
        let update_power_controls = move |check: &gtk::CheckButton| {
            if let Some(button) = toggled_power.upgrade() {
                button.set_sensitive(
                    toggled_power_state
                        .get()
                        .is_some_and(|on| !on || check.is_active())
                        && !toggled_pending.get()
                        && !toggled_tracker.borrow().busy(),
                );
            }
            if let Some(button) = enabled_button.upgrade() {
                button.set_sensitive(
                    check.is_active()
                        && toggled_eligible.get()
                        && !toggled_pending.get()
                        && !toggled_tracker.borrow().busy(),
                );
            }
        };
        confirmation.connect_toggled(update_power_controls.clone());
        let receiving_pending = pending.clone();
        let receiving_button = timed_off.clone();
        let receiving_power = power.clone();
        let receiving_confirmation = confirmation.clone();
        let receiving_refresh = refresh.clone();
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        let receiving_panel_feedback = panel_feedback.clone();
        #[cfg(feature = "experimental-screenpad-brightness")]
        let failed_panel = panel_level.downgrade();
        let receiving_status = trial_status.clone();
        let receiving_window = window.downgrade();
        glib::timeout_add_local(std::time::Duration::from_millis(100), move || {
            if receiving_window.upgrade().is_none() {
                return glib::ControlFlow::Break;
            }
            if let Ok(result) = action_receiver.try_recv() {
                receiving_pending.set(false);
                receiving_refresh.set_sensitive(true);
                #[cfg(all(
                    feature = "experimental-display-writes",
                    feature = "experimental-screenpad-brightness"
                ))]
                if let TrialOutcome::Brightness(result) = result {
                    match result {
                        Ok(_) => update_power_controls(&receiving_confirmation),
                        Err(error) => {
                            #[cfg(feature = "experimental-screenpad-brightness")]
                            if let Some(panel) = failed_panel.upgrade() {
                                panel.set_sensitive(false);
                            }
                            receiving_panel_feedback.set_text(&format!("Brightness change not confirmed: {error}. Check the panel and refresh before retrying."));
                            receiving_refresh.emit_clicked();
                        }
                    }
                    return glib::ControlFlow::Continue;
                }
                receiving_button.set_sensitive(false);
                receiving_power.set_sensitive(false);
                receiving_confirmation.set_active(false);
                receiving_confirmation.set_sensitive(true);
                let message = match result {
                    #[cfg(feature = "experimental-display-power")]
                    TrialOutcome::Power(Ok(()), true) => "Lower screen on.".to_owned(),
                    #[cfg(feature = "experimental-display-power")]
                    TrialOutcome::Power(Ok(()), false) => {
                        "Lower screen off. Select Turn on to restore it.".to_owned()
                    }
                    #[cfg(feature = "experimental-display-power")]
                    TrialOutcome::Power(Err(error), _) => format!(
                        "Could not confirm the screen change: {error}. Check the display in KDE if needed."
                    ),
                    #[cfg(all(
                        feature = "experimental-display-writes",
                        feature = "experimental-screenpad-brightness"
                    ))]
                    TrialOutcome::Brightness(_) => return glib::ControlFlow::Continue,
                    TrialOutcome::Restored => "Lower screen restored.".to_owned(),
                    TrialOutcome::Refused(error) => format!("Screen was not turned off: {error}"),
                    TrialOutcome::WatchdogFailed(error) => format!(
                        "Watchdog failed: {error}. Restoration may be uncertain; verify the lower output in KDE."
                    ),
                };
                receiving_status.set_text(&message);
                receiving_refresh.emit_clicked();
            }
            glib::ControlFlow::Continue
        });
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            let applying = pending.clone();
            let status = panel_feedback.clone();
            let refresh = refresh.clone();
            let tracker = tracker.clone();
            let sender = action_sender.clone();
            let power = power.clone();
            let timed = timed_off.clone();
            auto_apply_brightness(
                panel_level,
                window,
                edits.clone(),
                action_pending.clone(),
                move |slider| {
                    if applying.get() || tracker.borrow().busy() {
                        return;
                    }
                    let level = slider.value().round() as u32;
                    applying.set(true);
                    power.set_sensitive(false);
                    timed.set_sensitive(false);
                    refresh.set_sensitive(false);
                    status.set_text("");
                    let sender = sender.clone();
                    let worker = std::thread::spawn(move || {
                        let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
                        let result = std::panic::catch_unwind(|| {
                            duo_control::display::screenpad_brightness::set_brightness(
                                level, &session,
                            )
                        })
                        .unwrap_or_else(|_| {
                            Err(io::Error::other(
                                "Brightness worker stopped. Outcome uncertain.",
                            ))
                        });
                        let _ = sender.send(TrialOutcome::Brightness(result));
                    });
                    hold_for_display_worker(slider, worker);
                },
            );
        }
        #[cfg(feature = "experimental-screenpad-brightness")]
        let prepare_power = {
            let edits = edits.clone();
            let panel = panel_level.downgrade();
            move |status: &gtk::Label| {
                if edits.get() != 0 {
                    status.set_text(
                        "Wait for brightness to finish, then try the display change again.",
                    );
                    return false;
                }
                if let Some(panel) = panel.upgrade() {
                    panel.set_sensitive(false);
                }
                true
            }
        };
        let action_confirmation = confirmation.clone();
        let action_eligible = display_eligible.clone();
        let action_status = trial_status.clone();
        let action_tracker = tracker.clone();
        let action_refresh = refresh.clone();
        #[cfg(feature = "experimental-display-power")]
        {
            let power_pending = pending.clone();
            let power_mode = power_state.clone();
            let power_check = confirmation.clone();
            let power_tracker = tracker.clone();
            let power_refresh = refresh.clone();
            let power_status = trial_status.clone();
            let power_timed = timed_off.downgrade();
            #[cfg(feature = "experimental-screenpad-brightness")]
            let prepare_power = prepare_power.clone();
            let power_sender = action_sender.clone();
            power.connect_clicked(move |button| {
                let Some(on) = power_mode.get() else { return };
                if (on && !power_check.is_active())
                    || power_pending.get()
                    || power_tracker.borrow().busy()
                {
                    return;
                }
                #[cfg(feature = "experimental-screenpad-brightness")]
                if !prepare_power(&power_status) {
                    return;
                }
                power_pending.set(true);
                power_check.set_active(false);
                button.set_sensitive(false);
                if let Some(button) = power_timed.upgrade() {
                    button.set_sensitive(false);
                }
                power_refresh.set_sensitive(false);
                power_status.set_text("Applying display change…");
                let sender = power_sender.clone();
                let worker = std::thread::spawn(move || {
                    let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
                    let result = std::panic::catch_unwind(|| set_lower_screen_power(!on, &session))
                        .unwrap_or_else(|_| {
                            Err(io::Error::other(
                                "Display worker stopped. Outcome uncertain.",
                            ))
                        });
                    let _ = sender.send(TrialOutcome::Power(result, !on));
                });
                hold_for_display_worker(button, worker);
            });
        }
        let timed_power = power.downgrade();
        timed_off.connect_clicked(move |button| {
            if !action_confirmation.is_active()
                || !action_eligible.get()
                || pending.get()
                || action_tracker.borrow().busy()
            {
                return;
            }
            #[cfg(feature = "experimental-screenpad-brightness")]
            if !prepare_power(&action_status) {
                return;
            }
            action_confirmation.set_active(false);
            action_confirmation.set_sensitive(false);
            pending.set(true);
            if let Some(button) = timed_power.upgrade() {
                button.set_sensitive(false);
            }
            button.set_sensitive(false);
            action_refresh.set_sensitive(false);
            action_status.set_text(
                "Turning off the lower screen. Restoration will be attempted after three seconds.",
            );
            let sender = action_sender.clone();
            std::thread::spawn(move || {
                let result = std::panic::catch_unwind(|| {
                    let trial = (|| {
                        let outputs = inventory_displays()?;
                        let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
                        plan_gui_trial(&outputs, "DisplayPort-0", &session)
                    })();
                    match trial {
                        Ok(point) => match temporarily_disable_output(
                            &point,
                            std::time::Duration::from_secs(3),
                            true,
                        ) {
                            Ok(()) => TrialOutcome::Restored,
                            Err(error) => TrialOutcome::WatchdogFailed(error),
                        },
                        Err(error) => TrialOutcome::Refused(error),
                    }
                })
                .unwrap_or_else(|_| {
                    TrialOutcome::WatchdogFailed(io::Error::other("Display worker stopped"))
                });
                let _ = sender.send(result);
            });
        });
    }
}

impl LowerPage {
    pub(super) fn begin_refresh(&self) {
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            self.panel_level.set_sensitive(false);
        }
        #[cfg(feature = "experimental-display-writes")]
        {
            self.display_eligible.set(false);
            self.display_eligibility_status
                .set_text("Checking the current X11 KScreen layout…");
            self.confirmation.set_active(false);
            self.confirmation.set_sensitive(false);
            self.timed_off.set_sensitive(false);
            self.power.set_sensitive(false);
        }
        self.display.set_text("Loading…");
        self.lower_status.set_text("Loading…");
        self.lower_outputs
            .set_text("Reading connected KScreen outputs…");
    }
    pub(super) fn observe(
        &self,
        result: io::Result<Vec<DisplayOutput>>,
        backlight: io::Result<Option<PanelBacklightObservation>>,
        layout_summary: String,
        panel_summary: String,
        panel_writable: bool,
    ) {
        self.lower_outputs.set_text(&lower_output_summary(&result));
        #[cfg(feature = "experimental-display-writes")]
        {
            let eligibility = display_trial_eligibility(
                &result,
                &std::env::var("XDG_SESSION_TYPE").unwrap_or_default(),
            );
            let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
            let power_mode = result
                .as_ref()
                .ok()
                .and_then(|outputs| lower_screen_power_state(outputs, &session).ok());
            #[cfg(feature = "experimental-screenpad-brightness")]
            let (power_mode, eligibility) =
                if duo_control::display::screenpad_brightness::writer_pending() {
                    (
                        None,
                        Err("Brightness helper still running. Wait, then refresh.".to_owned()),
                    )
                } else {
                    (power_mode, eligibility)
                };
            self.power_state.set(power_mode);
            label_action(
                &self.power,
                match power_mode {
                    Some(true) => "Turn off",
                    Some(false) => "Turn on",
                    None => "Unavailable",
                },
                "lower screen",
            );
            self.display_eligible.set(eligibility.is_ok());
            self.display_eligibility_status
                .set_visible(eligibility.is_err());
            self.display_eligibility_status
                .set_text(&match eligibility {
                    Ok(()) => "Ready to use.".to_owned(),
                    Err(_) if power_mode == Some(false) => "The lower screen is off.".to_owned(),
                    Err(reason) => format!("Screen-off unavailable: {reason}"),
                });
        }
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            self.panel_available.set(
                panel_writable
                    && !duo_control::display::screenpad_brightness::writer_pending()
                    && backlight.as_ref().is_ok_and(|panel| panel.is_some()),
            );
            if let Ok(Some(value)) = &backlight {
                self.panel_level.set_value(f64::from(
                    value.actual_brightness.clamp(MIN_LEVEL, MAX_LEVEL),
                ));
            }
        }
        self.lower_status
            .set_visible(!(panel_writable && matches!(&backlight, Ok(Some(_)))));
        self.lower_status.set_text(&match &backlight {
            Ok(Some(panel)) if panel_writable => format!(
                "Brightness · {} / {}",
                panel.actual_brightness, panel.max_brightness
            ),
            Ok(Some(_)) => "Lower-screen brightness is read-only on this configuration.".to_owned(),
            _ => "Lower-screen brightness is unavailable.".to_owned(),
        });
        self.display.set_text(&format!(
            "{}\n\n{layout_summary}\n\n{}\n{panel_summary}",
            display_text(result),
            lower_brightness_text(backlight),
        ));
    }
    #[cfg(feature = "experimental-display-writes")]
    pub(super) fn update_sensitivity(&self, idle: bool) {
        #[cfg(all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        ))]
        {
            let ready = idle && self.panel_available.get();
            self.panel_level.set_sensitive(ready);
        }
        self.confirmation
            .set_sensitive(idle && self.display_eligible.get());
        self.power.set_sensitive(
            idle && self
                .power_state
                .get()
                .is_some_and(|on| !on || self.confirmation.is_active()),
        );
        self.timed_off
            .set_sensitive(idle && self.display_eligible.get() && self.confirmation.is_active());
    }
}
