#[cfg(feature = "experimental-display-writes")]
use clap::Parser;
#[cfg(feature = "experimental-writes")]
use duo_control::backlight::asusd::AsusdBackend;
#[cfg(feature = "experimental-writes")]
use duo_control::backlight::service::{BacklightService, WriteOutcome};
use duo_control::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState,
    inventory_keyboard_led_candidates,
};
use duo_control::capabilities::observations::{
    display_inventory, keyboard_inventory, observe_host, screenpad_inventory, touchpad_inventory,
};
use duo_control::capabilities::{
    Availability, CapabilityReport, HostEvidence, Inventory, Reason, Surface as CapabilitySurface,
    SurfaceCapability,
};
use duo_control::display::panel_backlight::{
    PanelBacklightObservation, observe_screenpad_backlight,
};
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::watchdog::{WatchdogWorkerArgs, temporarily_disable_output};
use duo_control::display::{DisplayOutput, inventory_displays};
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::{DisplayRestorePoint, plan_display_disable};
use duo_control::draw::{Canvas, PadBounds};
use duo_control::input::{TouchpadInventory, inventory_touchpads};
use duo_control::numberpad_control::{self, RequestResult};
use duo_control::numberpad_service::{self, ServiceObservation};
use libadwaita::{self as adw, glib, gtk, prelude::*};
use std::cell::RefCell;
use std::io;
use std::path::Path;
use std::rc::Rc;

#[cfg(target_os = "linux")]
mod gui_x11_peer;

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

#[derive(Default)]
struct ServiceRefreshTracker {
    generation: u64,
    pending: Option<u64>,
}

impl ServiceRefreshTracker {
    fn begin(&mut self) -> Option<u64> {
        if self.pending.is_some() {
            return None;
        }
        self.generation = self.generation.wrapping_add(1);
        self.pending = Some(self.generation);
        self.pending
    }

    fn receive(&mut self, generation: u64) -> bool {
        if self.pending != Some(generation) {
            return false;
        }
        self.pending = None;
        true
    }
}

#[cfg(feature = "experimental-writes")]
enum KeyboardOutcome {
    Applied(WriteOutcome),
    Refused(String),
    Uncertain(String),
}

#[cfg(feature = "experimental-writes")]
fn keyboard_channel_outcome(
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

#[cfg(feature = "experimental-display-writes")]
enum TrialOutcome {
    Restored,
    Refused(io::Error),
    WatchdogFailed(io::Error),
}

enum Observation {
    Keyboard(
        io::Result<Vec<CandidateEvidence>>,
        String,
        Result<(), String>,
    ),
    Touchpads(io::Result<TouchpadInventory>, String),
    NumberPadService(io::Result<Vec<ServiceObservation>>),
    NumberPadControl(Result<RequestResult, String>),
    Display(
        io::Result<Vec<DisplayOutput>>,
        io::Result<Option<PanelBacklightObservation>>,
        String,
        String,
    ),
}

impl Observation {
    fn surface(&self) -> Option<Surface> {
        match self {
            Self::Keyboard(_, _, _) => Some(Surface::Keyboard),
            Self::Touchpads(_, _) => Some(Surface::Touchpads),
            Self::NumberPadService(_) | Self::NumberPadControl(_) => None,
            Self::Display(_, _, _, _) => Some(Surface::Display),
        }
    }
}

fn capability_summary(capability: &SurfaceCapability, host: &HostEvidence) -> String {
    let observation = match &capability.observation {
        Availability::Available => {
            "LED candidate observed; current built-in mapping not reverified by this inventory"
                .to_owned()
        }
        Availability::Unavailable(Reason::NotInvestigated) => "Not investigated".to_owned(),
        Availability::Unavailable(Reason::ModelUnverified) => {
            "Model not verified for this candidate; metadata only".to_owned()
        }
        Availability::Unavailable(Reason::Missing) => {
            "No candidates observed; support is unknown".to_owned()
        }
        Availability::Unavailable(Reason::Ambiguous) => {
            "Candidate selection ambiguous; metadata only".to_owned()
        }
        Availability::Unavailable(Reason::IdentityUnverified) => {
            "Candidate metadata only; association with this surface unverified".to_owned()
        }
        Availability::Unavailable(Reason::InventoryFailed(error)) => {
            format!("Inventory unavailable: {error}")
        }
        Availability::Unavailable(Reason::NotValidated) => "Observation not validated".to_owned(),
    };
    let historical_keyboard = if capability.surface == CapabilitySurface::KeyboardBrightness
        && host.manufacturer == "ASUSTeK COMPUTER INC."
        && host.product == "ROG Zephyrus Duo 16 GX650RX_GX650RX"
        && host.board == "GX650RX"
    {
        "\nProject record, one GX650RX unit: owner-confirmed 2 → 1 → 2 keyboard brightness via Duo Control/asusd (2026-10-11); earlier asusctl low/med trial also confirmed. Matching DMI does not prove this is the same unit or current LED. These tests are not a current writer approval, full-range test, or lifecycle acceptance."
    } else {
        ""
    };
    let action = if cfg!(feature = "experimental-writes")
        && capability.surface == CapabilitySurface::KeyboardBrightness
    {
        "Action: not validated for release; the opt-in experimental keyboard control requires fresh checks and per-attempt confirmation."
    } else {
        "Action: not validated in read-only foundation."
    };
    format!("Current inventory: {observation}.{historical_keyboard}\n{action}")
}

fn snapshot_summary(surface: CapabilitySurface, inventory: Inventory) -> String {
    let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
    let host = observe_host(Path::new("/sys/class/dmi/id"), &session);
    let (host, host_error) = match host {
        Ok(host) => (host, None),
        Err(error) => (
            duo_control::capabilities::HostEvidence {
                manufacturer: String::new(),
                product: String::new(),
                board: String::new(),
                session,
            },
            Some(error.to_string()),
        ),
    };
    let report = CapabilityReport::new(host, [(surface, inventory)]);
    let detail = capability_summary(report.get(surface), &report.host);
    match host_error {
        Some(error) => format!("{detail} DMI unavailable: {error}"),
        None => detail,
    }
}

#[cfg(feature = "experimental-writes")]
fn keyboard_action_request(
    confirmed: bool,
    pending: bool,
    refreshing: bool,
    level: i32,
) -> Result<u32, &'static str> {
    if !confirmed {
        return Err("confirm one keyboard action");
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
fn keyboard_trial_target(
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
                "{count} candidate(s); current built-in mapping not reverified{}.",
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

fn numberpad_service_text(result: &io::Result<Vec<ServiceObservation>>) -> String {
    let detail = match result {
        Err(error) => format!("External NumberPad service status unavailable: {error}"),
        Ok(services) if services.is_empty() => "No loaded NumberPad service instance observed in this user's systemd manager. It may be stopped, unloaded, or absent; this does not prove the driver is uninstalled.".into(),
        Ok(services) => {
            let mut lines = vec![if services.len() > 1 {
                "Multiple loaded NumberPad service instances; no owner selected.".to_owned()
            } else {
                "External NumberPad service".to_owned()
            }];
            for service in services {
                let state = match (service.active_state.as_str(), service.sub_state.as_str()) {
                    ("active", "running") => "Running".to_owned(),
                    ("inactive", _) => "Stopped".to_owned(),
                    ("failed", _) => "Failed".to_owned(),
                    (active, sub) => format!("{active}/{sub}"),
                };
                lines.push(format!("{}: {state} ({}/{})", service.unit, service.active_state, service.sub_state));
            }
            lines.join("\n")
        }
    };
    format!("{detail}\nService health only: pad activation and key output are not observed.")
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

#[cfg(feature = "experimental-display-writes")]
fn plan_gui_trial(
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
    let primaries = outputs
        .iter()
        .filter(|output| output.connected && output.enabled && output.primary)
        .collect::<Vec<_>>();
    let [primary] = primaries.as_slice() else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "exactly one active primary output is required",
        ));
    };
    if primary.name != "eDP"
        || primary
            .current_mode
            .as_ref()
            .is_none_or(|mode| mode.width != 3840 || mode.height != 2400)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "primary eDP does not match the confirmed GX650RX X11 layout",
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
    let output = outputs
        .iter()
        .find(|output| output.name == confirmed_name)
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "lower output missing"))?;
    if output
        .current_mode
        .as_ref()
        .is_none_or(|mode| mode.width != 3840 || mode.height != 1100)
        || output.position.x != 0
        || output.position.y != 2400
        || output.replication_source != 0
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "lower output layout does not match the confirmed GX650RX X11 layout",
        ));
    }
    Ok(point)
}

#[cfg(feature = "experimental-display-writes")]
fn display_trial_eligibility(
    result: &io::Result<Vec<DisplayOutput>>,
    session: &str,
) -> Result<(), String> {
    let outputs = result.as_ref().map_err(|error| error.to_string())?;
    plan_gui_trial(outputs, "DisplayPort-0", session)
        .map(|_| ())
        .map_err(|error| error.to_string())
}

fn lower_output_summary(result: &io::Result<Vec<DisplayOutput>>) -> String {
    match result {
        Err(error) => {
            format!("KScreen layout unavailable: {error}. Cannot identify a lower output.")
        }
        Ok(outputs) => {
            let connected = outputs
                .iter()
                .filter(|output| output.connected)
                .map(|output| {
                    format!(
                        "{} ({}{})",
                        output.name,
                        if output.enabled {
                            "enabled"
                        } else {
                            "disabled"
                        },
                        if output.primary { ", primary" } else { "" },
                    )
                })
                .collect::<Vec<_>>();
            if connected.is_empty() {
                "No connected KScreen outputs observed. Cannot identify a lower output.".into()
            } else {
                format!(
                    "Connected KScreen outputs: {}. Connector names do not identify a physical panel; a timed trial requires owner confirmation of the mapping on this session.",
                    connected.join(", ")
                )
            }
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

fn gui_mode_text(keyboard_writes: bool, display_writes: bool) -> &'static str {
    match (keyboard_writes, display_writes) {
        (false, false) => {
            "READ-ONLY · No write controls in this build. For keyboard controls, close this window and run make gui-keyboard."
        }
        (true, false) => {
            "EXPERIMENTAL KEYBOARD · Select a native level and confirm each attempt. Hardware acceptance remains pending."
        }
        (false, true) => {
            "EXPERIMENTAL DISPLAY · Only the timed X11 action is available; keyboard control requires make gui-keyboard."
        }
        (true, true) => {
            "EXPERIMENTAL CONTROLS · Keyboard and X11 display actions each require separate confirmation."
        }
    }
}

fn keyboard_overview_text(result: &io::Result<Vec<CandidateEvidence>>) -> String {
    match result {
        Err(error) => format!("Keyboard inventory unavailable: {error}"),
        Ok(candidates) => match candidates.as_slice() {
            [] => "No keyboard LED candidate detected.".into(),
            [candidate] if candidate.name == "asus::kbd_backlight" => {
                match candidate.level.as_ref() {
                    Ok(level) => format!(
                        "Keyboard LED candidate · {} / {} · current readback",
                        level.observed.value(),
                        level.max
                    ),
                    Err(error) => format!(
                        "Keyboard LED candidate · level unavailable: {}",
                        level_error(error)
                    ),
                }
            }
            [_] => "Unrecognized keyboard LED candidate; control unavailable.".into(),
            _ => "Multiple keyboard LED candidates; control unavailable.".into(),
        },
    }
}

fn page() -> gtk::Box {
    let page = gtk::Box::new(gtk::Orientation::Vertical, 18);
    page.set_margin_top(18);
    page.set_margin_bottom(24);
    page.set_margin_start(24);
    page.set_margin_end(24);
    page
}

fn card(child: &gtk::Box) -> gtk::Frame {
    child.set_margin_top(16);
    child.set_margin_bottom(16);
    child.set_margin_start(16);
    child.set_margin_end(16);
    let frame = gtk::Frame::new(None);
    frame.set_child(Some(child));
    frame
}

fn details(title: &str, child: &gtk::Box) -> gtk::Expander {
    let expander = gtk::Expander::new(Some(title));
    expander.update_property(&[gtk::accessible::Property::Label(title)]);
    expander.set_child(Some(&card(child)));
    expander
}

fn scroll_page(page: &gtk::Box) -> gtk::ScrolledWindow {
    let scroll = gtk::ScrolledWindow::new();
    scroll.set_vexpand(true);
    scroll.set_policy(gtk::PolicyType::Never, gtk::PolicyType::Automatic);
    scroll.set_child(Some(page));
    scroll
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
        #[cfg(target_os = "linux")]
        if std::env::var_os("DUO_TEST_GUI_X11_PEER").as_deref()
            == Some(std::ffi::OsStr::new("READ_ONLY_LOCAL_X11"))
        {
            match gui_x11_peer::active_gtk_x11_peer() {
                Ok(peer) => eprintln!(
                    "GUI X11 socket peer: pid={} uid={} gid={} (read-only; session unbound)",
                    peer.pid, peer.uid, peer.gid
                ),
                Err(error) => eprintln!("GUI X11 socket peer unavailable: {error}"),
            }
        }
        if let Some(window) = app.windows().first() {
            window.present();
            return;
        }

        let refresh = gtk::Button::with_label("Refresh");
        refresh.set_tooltip_text(Some("Refresh hardware observations"));
        let keyboard_page = page();
        let keyboard_controls = gtk::Box::new(gtk::Orientation::Vertical, 12);
        let keyboard_heading = gtk::Label::new(Some("Keyboard backlight"));
        keyboard_heading.set_xalign(0.0);
        keyboard_heading.add_css_class("title-3");
        keyboard_controls.append(&keyboard_heading);
        let keyboard_overview = gtk::Label::new(Some("Reading keyboard state…"));
        keyboard_overview.set_xalign(0.0);
        keyboard_overview.set_wrap(true);
        keyboard_controls.append(&keyboard_overview);
        let historical_context = gtk::Label::new(Some("Project record: a 2 → 1 → 2 keyboard trial was confirmed on one GX650RX. That does not establish this session's identity; an experimental write rechecks it."));
        historical_context.set_xalign(0.0);
        historical_context.set_wrap(true);
        historical_context.add_css_class("dim-label");
        keyboard_controls.append(&historical_context);
        #[cfg(feature = "experimental-writes")]
        let keyboard_eligibility_status = gtk::Label::new(Some("Checking whether the experimental control is available…"));
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_eligibility_status.set_xalign(0.0);
            keyboard_eligibility_status.set_wrap(true);
            keyboard_eligibility_status.add_css_class("dim-label");
            keyboard_controls.append(&keyboard_eligibility_status);
        }
        #[cfg(not(feature = "experimental-writes"))]
        {
            let hint = gtk::Label::new(Some("This build cannot change keyboard brightness. Close it and run make gui-keyboard to open the experimental control."));
            hint.set_xalign(0.0);
            hint.set_wrap(true);
            hint.set_selectable(true);
            keyboard_controls.append(&hint);
        }
        let (keyboard_section, keyboard) = section("Keyboard LED evidence");
        let (touchpad_section, touchpad) = section("Touchpad metadata");
        let (display_section, display) = section("KScreen output inventory");
        #[cfg(feature = "experimental-writes")]
        let keyboard_level = gtk::SpinButton::with_range(0.0, 3.0, 1.0);
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_level.set_value(2.0);
            let level_label = gtk::Label::new(Some("Native keyboard level (0 off, 3 maximum):"));
            level_label.set_xalign(0.0);
            keyboard_controls.append(&level_label);
            keyboard_level.update_property(&[gtk::accessible::Property::Label("Native keyboard brightness level (0 to 3)")]);
            keyboard_controls.append(&keyboard_level);
        }
        #[cfg(feature = "experimental-writes")]
        let keyboard_confirmation = gtk::CheckButton::with_label("I authorize one experimental keyboard brightness change on this GX650RX");
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_confirmation.set_sensitive(false);
            keyboard_controls.append(&keyboard_confirmation);
        }
        #[cfg(feature = "experimental-writes")]
        let keyboard_apply = gtk::Button::with_label("Apply selected keyboard level once (experimental)");
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_apply.set_sensitive(false);
            keyboard_controls.append(&keyboard_apply);
        }
        #[cfg(feature = "experimental-writes")]
        let keyboard_action_status = gtk::Label::new(Some("Experimental build only. Closing the window during a request may interrupt it; the hardware outcome may still be uncertain. Inspect status before deciding what to do next."));
        #[cfg(feature = "experimental-writes")]
        {
            keyboard_action_status.set_wrap(true);
            keyboard_action_status.set_xalign(0.0);
            keyboard_controls.append(&keyboard_action_status);
        }
        keyboard_page.append(&card(&keyboard_controls));
        keyboard_page.append(&details("Device evidence and trial limits", &keyboard_section));

        let lower_page = page();
        let (lower_section, lower_status) = section("Lower screen");
        let brightness_scale = gtk::Scale::with_range(gtk::Orientation::Horizontal, 0.0, 1.0, 1.0);
        brightness_scale.set_sensitive(false);
        brightness_scale.update_property(&[gtk::accessible::Property::Label(
            "Lower-screen physical brightness unavailable",
        )]);
        lower_section.append(&brightness_scale);
        let timed_off = gtk::Button::with_label("Temporarily turn off lower screen (3 s)");
        timed_off.set_sensitive(false);
        lower_section.append(&timed_off);
        #[cfg(feature = "experimental-display-writes")]
        let trial_status = gtk::Label::new(Some("Timed action requires session-specific confirmation and a separate authorized trial."));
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
        lower_section.append(&lower_outputs);
        #[cfg(feature = "experimental-display-writes")]
        let display_eligibility_status = gtk::Label::new(Some("Waiting for a matching X11 KScreen layout before confirmation is available…"));
        #[cfg(feature = "experimental-display-writes")]
        {
            display_eligibility_status.set_xalign(0.0);
            display_eligibility_status.set_wrap(true);
            lower_section.append(&display_eligibility_status);
        }
        #[cfg(feature = "experimental-display-writes")]
        let confirmation = gtk::CheckButton::with_label("I confirm DisplayPort-0 is the lower screen on this X11 session; eDP stays on");
        #[cfg(feature = "experimental-display-writes")]
        {
            confirmation.set_sensitive(false);
            lower_section.append(&confirmation);
        }
        #[cfg(not(feature = "experimental-display-writes"))]
        {
            let unavailable = gtk::Label::new(Some("Timed off requires an experimental-display-writes build and explicit confirmation."));
            unavailable.set_wrap(true);
            lower_section.append(&unavailable);
        }
        lower_page.append(&card(&lower_section));
        lower_page.append(&details("KScreen output details", &display_section));

        let numberpad_page = page();
        let numberpad_overview = gtk::Box::new(gtk::Orientation::Vertical, 12);
        let numberpad_heading = gtk::Label::new(Some("Touchpad NumberPad"));
        numberpad_heading.set_xalign(0.0);
        numberpad_heading.add_css_class("title-3");
        numberpad_overview.append(&numberpad_heading);
        let numberpad_hint = gtk::Label::new(Some("The existing external driver owns NumberPad behavior; Duo Control has no toggle. On one recorded GX650RX, the owner confirmed manual operation. Service health below does not establish pad activation or key output."));
        numberpad_hint.set_xalign(0.0);
        numberpad_hint.set_wrap(true);
        numberpad_overview.append(&numberpad_hint);
        let numberpad_service_status = gtk::Label::new(Some("Reading external NumberPad service status…"));
        numberpad_service_status.set_xalign(0.0);
        numberpad_service_status.set_wrap(true);
        numberpad_service_status.set_selectable(true);
        numberpad_overview.append(&numberpad_service_status);
        let numberpad_control_status = gtk::Label::new(Some("Owner-bound NumberPad control is unavailable until an admitted endpoint is running."));
        numberpad_control_status.set_xalign(0.0);
        numberpad_control_status.set_wrap(true);
        numberpad_overview.append(&numberpad_control_status);
        let numberpad_confirmation = gtk::CheckButton::with_label(
            "I confirm this explicitly requests the selected NumberPad owner",
        );
        numberpad_overview.append(&numberpad_confirmation);
        let numberpad_actions = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        let numberpad_enable = gtk::Button::with_label("Enable NumberPad");
        let numberpad_disable = gtk::Button::with_label("Disable NumberPad");
        numberpad_enable.set_sensitive(false);
        numberpad_disable.set_sensitive(false);
        numberpad_actions.append(&numberpad_enable);
        numberpad_actions.append(&numberpad_disable);
        numberpad_overview.append(&numberpad_actions);
        numberpad_page.append(&card(&numberpad_overview));
        numberpad_page.append(&details("Touchpad identification details", &touchpad_section));

        let sketch_page = page();
        let sketch_box = gtk::Box::new(gtk::Orientation::Vertical, 12);
        let sketch_title = gtk::Label::new(Some("Offline sketch demonstration"));
        sketch_title.set_xalign(0.0);
        sketch_title.add_css_class("title-3");
        sketch_box.append(&sketch_title);
        let sketch_hint = gtk::Label::new(Some("Draw with the on-screen pointer inside this uncalibrated rectangle. This does not read the NumberPad, change its mode, recognize handwriting or insert text. Nothing is saved."));
        sketch_hint.set_xalign(0.0);
        sketch_hint.set_wrap(true);
        sketch_box.append(&sketch_hint);
        let drawing = gtk::DrawingArea::new();
        drawing.set_content_width(480);
        drawing.set_content_height(260);
        drawing.update_property(&[gtk::accessible::Property::Label("Offline sketch demonstration rectangle")]);
        let sketch_state = Canvas::new(PadBounds {
            min_x: 0, max_x: 1000, min_y: 0, max_y: 1000,
        });
        match sketch_state {
            Err(_) => sketch_box.append(&gtk::Label::new(Some("Sketch geometry unavailable."))),
            Ok(state) => {
                let canvas = Rc::new(RefCell::new(state));
                let for_paint = canvas.clone();
                drawing.set_draw_func(move |_, cr, width, height| {
                    cr.set_source_rgb(0.55, 0.55, 0.55);
                    cr.rectangle(1.0, 1.0, f64::from(width - 2), f64::from(height - 2));
                    let _ = cr.stroke();
                    cr.set_source_rgb(0.15, 0.55, 0.85);
                    cr.set_line_width(2.0);
                    let state = for_paint.borrow();
                    for stroke in state.completed().iter().chain(state.active()) {
                        if let Some(first) = stroke.0.first() {
                            if stroke.0.len() == 1 {
                                cr.arc(first.x * f64::from(width), first.y * f64::from(height), 2.0, 0.0, std::f64::consts::TAU);
                                let _ = cr.fill();
                            } else {
                                cr.move_to(first.x * f64::from(width), first.y * f64::from(height));
                                for point in stroke.0.iter().skip(1) {
                                    cr.line_to(point.x * f64::from(width), point.y * f64::from(height));
                                }
                                let _ = cr.stroke();
                            }
                        }
                    }
                });
                let drag = gtk::GestureDrag::new();
                drag.set_button(1);
                let start = Rc::new(std::cell::Cell::new((0.0, 0.0)));
                let for_begin = canvas.clone();
                let begin_drawing = drawing.downgrade();
                let begin_start = start.clone();
                drag.connect_drag_begin(move |_, x, y| {
                    if let Some(area) = begin_drawing.upgrade() {
                        begin_start.set((x, y));
                        let to_axis = |point: f64, length: i32| (point / f64::from(length) * 1000.0).round() as i32;
                        if area.width() > 0 && area.height() > 0
                            && for_begin.borrow_mut().start(0, to_axis(x, area.width()), to_axis(y, area.height())).is_ok() {
                            area.queue_draw();
                        }
                    }
                });
                let for_move = canvas.clone();
                let move_drawing = drawing.downgrade();
                let move_start = start;
                drag.connect_drag_update(move |_, dx, dy| {
                    if let Some(area) = move_drawing.upgrade()
                        && area.width() > 0 && area.height() > 0 {
                        let (x, y) = move_start.get();
                        let to_axis = |point: f64, length: i32| (point / f64::from(length) * 1000.0).round() as i32;
                        if for_move.borrow_mut().move_to(0, to_axis(x + dx, area.width()), to_axis(y + dy, area.height())).is_ok() {
                            area.queue_draw();
                        }
                    }
                });
                let for_end = canvas.clone();
                let end_drawing = drawing.downgrade();
                drag.connect_drag_end(move |_, _, _| {
                    let _ = for_end.borrow_mut().end(0);
                    if let Some(area) = end_drawing.upgrade() {
                        area.queue_draw();
                    }
                });
                let for_cancel = canvas.clone();
                let cancel_drawing = drawing.downgrade();
                drag.connect_cancel(move |_, _| {
                    for_cancel.borrow_mut().interrupt();
                    if let Some(area) = cancel_drawing.upgrade() {
                        area.queue_draw();
                    }
                });
                drawing.add_controller(drag);
                sketch_box.append(&drawing);
                let sketch_actions = gtk::Box::new(gtk::Orientation::Horizontal, 6);
                let undo = gtk::Button::with_label("Undo sketch stroke");
                let for_undo = canvas.clone();
                let undo_drawing = drawing.clone();
                undo.connect_clicked(move |_| {
                    if for_undo.borrow_mut().undo().is_ok() { undo_drawing.queue_draw(); }
                });
                let clear = gtk::Button::with_label("Clear sketch");
                clear.connect_clicked(move |_| {
                    canvas.borrow_mut().clear();
                    drawing.queue_draw();
                });
                sketch_actions.append(&undo);
                sketch_actions.append(&clear);
                sketch_box.append(&sketch_actions);
            }
        }
        sketch_page.append(&card(&sketch_box));

        let tabs = gtk::Notebook::new();
        tabs.append_page(&scroll_page(&keyboard_page), Some(&gtk::Label::new(Some("Keyboard"))));
        tabs.append_page(&scroll_page(&lower_page), Some(&gtk::Label::new(Some("Lower screen"))));
        tabs.append_page(&scroll_page(&numberpad_page), Some(&gtk::Label::new(Some("NumberPad"))));
        tabs.append_page(&scroll_page(&sketch_page), Some(&gtk::Label::new(Some("Sketch demo"))));

        let header = adw::HeaderBar::new();
        header.set_show_start_title_buttons(false);
        header.set_show_end_title_buttons(false);
        header.pack_start(&refresh);
        let close_button = gtk::Button::from_icon_name("window-close-symbolic");
        close_button.set_tooltip_text(Some("Close window"));
        close_button.update_property(&[gtk::accessible::Property::Label("Close window")]);
        header.pack_end(&close_button);

        let layout = gtk::Box::new(gtk::Orientation::Vertical, 0);
        layout.append(&header);
        let mode_banner = gtk::Label::new(Some(gui_mode_text(
            cfg!(feature = "experimental-writes"),
            cfg!(feature = "experimental-display-writes"),
        )));
        mode_banner.set_xalign(0.0);
        mode_banner.set_wrap(true);
        mode_banner.set_margin_top(12);
        mode_banner.set_margin_bottom(12);
        mode_banner.set_margin_start(24);
        mode_banner.set_margin_end(24);
        mode_banner.add_css_class("heading");
        layout.append(&mode_banner);
        layout.append(&tabs);
        let window = adw::ApplicationWindow::builder()
            .application(app)
            .title(if cfg!(feature = "experimental-display-writes") {
                "Duo Control — experimental X11 display control"
            } else if cfg!(feature = "experimental-writes") {
                "Duo Control — experimental keyboard control"
            } else {
                "Duo Control — read-only"
            })
            .default_width(800)
            .default_height(580)
            .content(&layout)
            .build();
        let close_window = window.downgrade();
        close_button.connect_clicked(move |_| {
            if let Some(window) = close_window.upgrade() {
                window.close();
            }
        });

        let tracker = Rc::new(RefCell::new(RefreshTracker::default()));
        let service_tracker = Rc::new(RefCell::new(ServiceRefreshTracker::default()));
        let action_pending = Rc::new(std::cell::Cell::new(false));
        let numberpad_pending = Rc::new(std::cell::Cell::new(false));
        let numberpad_action_id = Rc::new(std::cell::Cell::new(0_u64));
        #[cfg(feature = "experimental-writes")]
        let keyboard_eligible = Rc::new(std::cell::Cell::new(false));
        #[cfg(feature = "experimental-display-writes")]
        let display_eligible = Rc::new(std::cell::Cell::new(false));
        #[cfg(feature = "experimental-writes")]
        {
            let results = Rc::new(RefCell::new(None::<std::sync::mpsc::Receiver<KeyboardOutcome>>));
            let toggled_button = keyboard_apply.clone();
            let toggled_pending = action_pending.clone();
            let toggled_tracker = tracker.clone();
            let toggled_eligible = keyboard_eligible.clone();
            keyboard_confirmation.connect_toggled(move |check| {
                toggled_button.set_sensitive(
                    check.is_active()
                        && toggled_eligible.get()
                        && !toggled_pending.get()
                        && !toggled_tracker.borrow().busy(),
                );
            });
            let changed_confirmation = keyboard_confirmation.clone();
            keyboard_level.connect_value_changed(move |_| changed_confirmation.set_active(false));
            let result_pending = action_pending.clone();
            let result_button = keyboard_apply.clone();
            let result_confirmation = keyboard_confirmation.clone();
            let result_level = keyboard_level.clone();
            let result_refresh = refresh.clone();
            let result_status = keyboard_action_status.clone();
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
                    result_button.set_sensitive(false);
                    result_level.set_sensitive(true);
                    result_confirmation.set_active(false);
                    result_confirmation.set_sensitive(true);
                    result_refresh.set_sensitive(true);
                    result_status.set_text(&match result {
                        KeyboardOutcome::Applied(outcome) => format!("Keyboard requested {}, read back {}. Refreshing current status.", outcome.requested, outcome.observed),
                        KeyboardOutcome::Refused(reason) => format!("No keyboard write started: {reason}"),
                        KeyboardOutcome::Uncertain(reason) => format!("Keyboard write outcome uncertain: {reason}. Do not retry automatically; inspect status and decide manually."),
                    });
                    result_refresh.emit_clicked();
                }
                glib::ControlFlow::Continue
            });
            let apply_pending = action_pending.clone();
            let apply_tracker = tracker.clone();
            let apply_confirmation = keyboard_confirmation.clone();
            let apply_refresh = refresh.clone();
            let apply_status = keyboard_action_status.clone();
            let apply_level = keyboard_level.clone();
            let apply_eligible = keyboard_eligible.clone();
            let apply_results = results.clone();
            keyboard_apply.connect_clicked(move |button| {
                let level = match keyboard_action_request(
                    apply_confirmation.is_active() && apply_eligible.get(),
                    apply_pending.get(),
                    apply_tracker.borrow().busy(),
                    apply_level.value_as_int(),
                ) {
                    Ok(level) => level,
                    Err(reason) => {
                        apply_status.set_text(&format!("No keyboard write started: {reason}"));
                        return;
                    }
                };
                apply_confirmation.set_active(false);
                apply_confirmation.set_sensitive(false);
                apply_level.set_sensitive(false);
                apply_pending.set(true);
                button.set_sensitive(false);
                apply_refresh.set_sensitive(false);
                apply_status.set_text("Keyboard request in progress. Do not close the window: interruption may leave the result uncertain.");
                let (sender, receiver) = std::sync::mpsc::channel();
                *apply_results.borrow_mut() = Some(receiver);
                std::thread::spawn(move || {
                    let _ = sender.send(run_keyboard_trial(level));
                });
            });
        }
        #[cfg(feature = "experimental-display-writes")]
        {
            let (action_sender, action_receiver) = std::sync::mpsc::channel::<TrialOutcome>();
            let pending = action_pending.clone();
            let enabled_button = timed_off.clone();
            let toggled_pending = pending.clone();
            let toggled_tracker = tracker.clone();
            let toggled_eligible = display_eligible.clone();
            confirmation.connect_toggled(move |check| {
                enabled_button.set_sensitive(
                    check.is_active()
                        && toggled_eligible.get()
                        && !toggled_pending.get()
                        && !toggled_tracker.borrow().busy(),
                );
            });
            let receiving_pending = pending.clone();
            let receiving_button = timed_off.clone();
            let receiving_confirmation = confirmation.clone();
            let receiving_refresh = refresh.clone();
            let receiving_status = trial_status.clone();
            let receiving_window = window.downgrade();
            glib::timeout_add_local(std::time::Duration::from_millis(100), move || {
                if receiving_window.upgrade().is_none() {
                    return glib::ControlFlow::Break;
                }
                if let Ok(result) = action_receiver.try_recv() {
                    receiving_pending.set(false);
                    receiving_button.set_sensitive(false);
                    receiving_confirmation.set_active(false);
                    receiving_confirmation.set_sensitive(true);
                    receiving_refresh.set_sensitive(true);
                    let message = match result {
                        TrialOutcome::Restored => "Watchdog verified lower output restored; refreshing observed layout.".to_owned(),
                        TrialOutcome::Refused(error) => format!("No trial started: {error}"),
                        TrialOutcome::WatchdogFailed(error) => format!("Watchdog failed: {error}. Restoration may be uncertain; verify the lower output in KDE."),
                    };
                    receiving_status.set_text(&message);
                    receiving_refresh.emit_clicked();
                }
                glib::ControlFlow::Continue
            });
            let action_confirmation = confirmation.clone();
            let action_eligible = display_eligible.clone();
            let action_status = trial_status.clone();
            let action_tracker = tracker.clone();
            let action_refresh = refresh.clone();
            timed_off.connect_clicked(move |button| {
                if !action_confirmation.is_active() || !action_eligible.get() || pending.get() || action_tracker.borrow().busy() {
                    return;
                }
                action_confirmation.set_active(false);
                action_confirmation.set_sensitive(false);
                pending.set(true);
                button.set_sensitive(false);
                action_refresh.set_sensitive(false);
                action_status.set_text("Timed trial pending: watchdog must restore after 3 seconds. Do not turn off eDP.");
                let sender = action_sender.clone();
                std::thread::spawn(move || {
                    let trial = (|| {
                        let outputs = inventory_displays()?;
                        let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
                        plan_gui_trial(&outputs, "DisplayPort-0", &session)
                    })();
                    let result = match trial {
                        Ok(point) => match temporarily_disable_output(&point, std::time::Duration::from_secs(3), true) {
                            Ok(()) => TrialOutcome::Restored,
                            Err(error) => TrialOutcome::WatchdogFailed(error),
                        },
                        Err(error) => TrialOutcome::Refused(error),
                    };
                    let _ = sender.send(result);
                });
            });
        }
        let (sender, receiver) = std::sync::mpsc::channel::<(u64, Observation)>();
        let request_numberpad = {
            let sender = sender.clone();
            let pending = numberpad_pending.clone();
            let action_id = numberpad_action_id.clone();
            let confirmation = numberpad_confirmation.clone();
            let status = numberpad_control_status.clone();
            let enable_button = numberpad_enable.clone();
            let disable_button = numberpad_disable.clone();
            Rc::new(move |enabled: bool| {
                if !confirmation.is_active() {
                    status.set_text("Confirm the explicit NumberPad request before sending it.");
                    return;
                }
                let next_id = action_id.get().wrapping_add(1);
                action_id.set(next_id);
                pending.set(true);
                enable_button.set_sensitive(false);
                disable_button.set_sensitive(false);
                status.set_text("Requesting the selected NumberPad owner…");
                let sender = sender.clone();
                std::thread::spawn(move || {
                    let result = numberpad_control::connect()
                        .and_then(|connection| {
                            numberpad_control::snapshot(&connection).and_then(|snapshot| {
                                numberpad_control::set_enabled(
                                    &connection, enabled, &snapshot.instance, snapshot.generation,
                                )
                            })
                        })
                        .map_err(|error| error.to_string());
                    let _ = sender.send((next_id, Observation::NumberPadControl(result)));
                });
            })
        };
        let enable_request = request_numberpad.clone();
        numberpad_enable.connect_clicked(move |_| enable_request(true));
        let disable_request = request_numberpad.clone();
        numberpad_disable.connect_clicked(move |_| disable_request(false));
        let confirmation_enable = numberpad_enable.clone();
        let confirmation_disable = numberpad_disable.clone();
        let confirmation_pending = numberpad_pending.clone();
        numberpad_confirmation.connect_toggled(move |check| {
            let enabled = check.is_active() && !confirmation_pending.get();
            confirmation_enable.set_sensitive(enabled);
            confirmation_disable.set_sensitive(enabled);
        });
        let receiving_tracker = tracker.clone();
        let receiving_service_tracker = service_tracker.clone();
        let receiving_numberpad_action_id = numberpad_action_id.clone();
        let receiving_numberpad_pending = numberpad_pending.clone();
        let receiving_numberpad_status = numberpad_control_status.clone();
        let receiving_numberpad_confirmation = numberpad_confirmation.clone();
        let receiving_numberpad_enable = numberpad_enable.clone();
        let receiving_numberpad_disable = numberpad_disable.clone();
        let receiving_pending = action_pending.clone();
        let window_weak = window.downgrade();
        let receiving_refresh = refresh.clone();
        let loading_keyboard = keyboard.clone();
        let receiving_keyboard_overview = keyboard_overview.clone();
        #[cfg(feature = "experimental-writes")]
        let receiving_keyboard_level = keyboard_level.clone();
        #[cfg(feature = "experimental-writes")]
        let receiving_keyboard_confirmation = keyboard_confirmation.clone();
        #[cfg(feature = "experimental-writes")]
        let receiving_keyboard_eligible = keyboard_eligible.clone();
        #[cfg(feature = "experimental-writes")]
        let receiving_keyboard_apply = keyboard_apply.clone();
        #[cfg(feature = "experimental-writes")]
        let receiving_keyboard_eligibility = keyboard_eligibility_status.clone();
        let loading_touchpad = touchpad.clone();
        let receiving_numberpad_service = numberpad_service_status.clone();
        let loading_display = display.clone();
        let loading_lower = lower_status.clone();
        let loading_lower_outputs = lower_outputs.clone();
        #[cfg(feature = "experimental-display-writes")]
        let receiving_display_eligible = display_eligible.clone();
        #[cfg(feature = "experimental-display-writes")]
        let receiving_display_eligibility = display_eligibility_status.clone();
        #[cfg(feature = "experimental-display-writes")]
        let receiving_display_confirmation = confirmation.clone();
        #[cfg(feature = "experimental-display-writes")]
        let receiving_timed_off = timed_off.clone();
        let receiving_scale = brightness_scale.clone();
        glib::timeout_add_local(std::time::Duration::from_millis(50), move || {
            if window_weak.upgrade().is_none() {
                return glib::ControlFlow::Break;
            }
            while let Ok((id, observation)) = receiver.try_recv() {
                if let Observation::NumberPadControl(result) = observation {
                    if id != receiving_numberpad_action_id.get() {
                        continue;
                    }
                    receiving_numberpad_pending.set(false);
                    receiving_numberpad_confirmation.set_active(false);
                    receiving_numberpad_enable.set_sensitive(false);
                    receiving_numberpad_disable.set_sensitive(false);
                    match result {
                        Ok(result) => receiving_numberpad_status.set_text(&format!(
                            "NumberPad request: {} — {} (generation {}).",
                            result.outcome, result.reason, result.snapshot.generation,
                        )),
                        Err(error) => receiving_numberpad_status.set_text(&format!(
                            "NumberPad request unavailable: {error}. No retry was attempted.",
                        )),
                    }
                    continue;
                }
                let Some(surface) = observation.surface() else {
                    if let Observation::NumberPadService(result) = observation
                        && receiving_service_tracker.borrow_mut().receive(id)
                    {
                        receiving_numberpad_service.set_text(&numberpad_service_text(&result));
                    }
                    continue;
                };
                let mut tracker = receiving_tracker.borrow_mut();
                if !tracker.receive(id, surface) {
                    continue;
                }
                let refresh_complete = !tracker.busy();
                receiving_refresh.set_sensitive(refresh_complete && !receiving_pending.get());
                #[cfg(feature = "experimental-writes")]
                receiving_keyboard_confirmation.set_sensitive(
                    refresh_complete && !receiving_pending.get() && receiving_keyboard_eligible.get(),
                );
                drop(tracker);
                match observation {
                    Observation::Keyboard(result, summary, eligibility) => {
                        receiving_keyboard_overview.set_text(&keyboard_overview_text(&result));
                        #[cfg(feature = "experimental-writes")]
                        {
                            let eligible = eligibility.is_ok();
                            receiving_keyboard_eligibility.set_text(&match &eligibility {
                                Ok(()) => "Keyboard LED preflight matches this GX650RX. The asusd backend rechecks before writing; confirm one experimental action.".to_owned(),
                                Err(reason) => format!("Keyboard control unavailable: {reason}. No write requested."),
                            });
                            receiving_keyboard_eligible.set(eligible);
                            receiving_keyboard_confirmation.set_sensitive(
                                eligible
                                    && !receiving_pending.get()
                                    && !receiving_tracker.borrow().busy(),
                            );
                            receiving_keyboard_apply.set_sensitive(
                                eligible
                                    && receiving_keyboard_confirmation.is_active()
                                    && !receiving_pending.get()
                                    && !receiving_tracker.borrow().busy(),
                            );
                        }
                        #[cfg(not(feature = "experimental-writes"))]
                        let _ = eligibility;
                        #[cfg(feature = "experimental-writes")]
                        if !receiving_keyboard_confirmation.is_active()
                            && let Ok(candidates) = &result
                            && let [candidate] = candidates.as_slice()
                            && let Ok(level) = candidate.level.as_ref()
                        {
                            receiving_keyboard_level.set_value(f64::from(level.observed.value()));
                        }
                        keyboard.set_text(&format!("{}\n\n{summary}", keyboard_text(result)));
                    }
                    Observation::Touchpads(result, summary) => {
                        touchpad.set_text(&format!("{}\n\n{summary}", touchpad_text(result)));
                    }
                    Observation::NumberPadService(_) | Observation::NumberPadControl(_) => {}
                    Observation::Display(result, backlight, layout_summary, panel_summary) => {
                        loading_lower_outputs.set_text(&lower_output_summary(&result));
                        #[cfg(feature = "experimental-display-writes")]
                        {
                            let eligibility = display_trial_eligibility(
                                &result,
                                &std::env::var("XDG_SESSION_TYPE").unwrap_or_default(),
                            );
                            receiving_display_eligible.set(eligibility.is_ok());
                            receiving_display_eligibility.set_text(&match eligibility {
                                Ok(()) => "KScreen layout matches the guarded X11 trial shape. Physical panel mapping still requires your confirmation.".to_owned(),
                                Err(reason) => format!("Timed display confirmation unavailable: {reason}"),
                            });
                        }
                        display.set_text(&format!("{}\n\n{layout_summary}", display_text(result)));
                        if let Ok(Some(value)) = &backlight {
                            receiving_scale.set_range(0.0, f64::from(value.max_brightness));
                            receiving_scale.set_value(f64::from(value.actual_brightness));
                        } else {
                            receiving_scale.set_range(0.0, 1.0);
                            receiving_scale.set_value(0.0);
                        }
                        lower_status.set_text(&format!(
                            "{}\n\n{panel_summary}",
                            lower_brightness_text(backlight)
                        ));
                    }
                }
                #[cfg(feature = "experimental-display-writes")]
                {
                    receiving_display_confirmation.set_sensitive(
                        refresh_complete && !receiving_pending.get() && receiving_display_eligible.get(),
                    );
                    receiving_timed_off.set_sensitive(
                        refresh_complete
                            && !receiving_pending.get()
                            && receiving_display_eligible.get()
                            && receiving_display_confirmation.is_active(),
                    );
                }
            }
            glib::ControlFlow::Continue
        });

        #[cfg(feature = "experimental-writes")]
        let refreshing_keyboard_eligible = keyboard_eligible.clone();
        #[cfg(feature = "experimental-writes")]
        let refreshing_keyboard_apply = keyboard_apply.clone();
        #[cfg(feature = "experimental-writes")]
        let refreshing_keyboard_confirmation = keyboard_confirmation.clone();
        #[cfg(feature = "experimental-writes")]
        let refreshing_keyboard_eligibility = keyboard_eligibility_status.clone();
        let loading_keyboard_overview = keyboard_overview.clone();
        let refreshing_lower_outputs = lower_outputs.clone();
        let loading_numberpad_service = numberpad_service_status.clone();
        #[cfg(feature = "experimental-display-writes")]
        let refreshing_display_eligible = display_eligible.clone();
        #[cfg(feature = "experimental-display-writes")]
        let refreshing_display_eligibility = display_eligibility_status.clone();
        #[cfg(feature = "experimental-display-writes")]
        let refreshing_display_confirmation = confirmation.clone();
        #[cfg(feature = "experimental-display-writes")]
        let refreshing_timed_off = timed_off.clone();
        refresh.connect_clicked(move |button| {
            let Some(id) = tracker.borrow_mut().begin() else {
                return;
            };
            button.set_sensitive(false);
            #[cfg(feature = "experimental-display-writes")]
            {
                refreshing_display_eligible.set(false);
                refreshing_display_eligibility.set_text("Checking the current X11 KScreen layout…");
                refreshing_display_confirmation.set_active(false);
                refreshing_display_confirmation.set_sensitive(false);
                refreshing_timed_off.set_sensitive(false);
            }
            #[cfg(feature = "experimental-writes")]
            {
                refreshing_keyboard_eligible.set(false);
                refreshing_keyboard_eligibility.set_text("Checking current keyboard identity and trigger…");
                refreshing_keyboard_apply.set_sensitive(false);
                refreshing_keyboard_confirmation.set_active(false);
                refreshing_keyboard_confirmation.set_sensitive(false);
            }
            loading_keyboard_overview.set_text("Refreshing keyboard state…");
            loading_keyboard.set_text("Loading…");
            loading_touchpad.set_text("Loading…");
            loading_display.set_text("Loading…");
            loading_lower.set_text("Loading…");
            refreshing_lower_outputs.set_text("Reading connected KScreen outputs…");

            let keyboard_sender = sender.clone();
            std::thread::spawn(move || {
                let result = inventory_keyboard_led_candidates(Path::new("/sys/class/leds"));
                #[cfg(feature = "experimental-writes")]
                let eligibility = keyboard_trial_target(
                    &result,
                    &observe_host(
                        Path::new("/sys/class/dmi/id"),
                        &std::env::var("XDG_SESSION_TYPE").unwrap_or_default(),
                    ),
                    0,
                ).map(|_| ()).map_err(str::to_owned);
                #[cfg(not(feature = "experimental-writes"))]
                let eligibility = Err("read-only build".to_owned());
                let summary = snapshot_summary(
                    CapabilitySurface::KeyboardBrightness,
                    keyboard_inventory(&result),
                );
                let _ = keyboard_sender.send((id, Observation::Keyboard(result, summary, eligibility)));
            });
            let touchpad_sender = sender.clone();
            std::thread::spawn(move || {
                let result = inventory_touchpads(Path::new("/sys/class/input"));
                let summary =
                    snapshot_summary(CapabilitySurface::NumberPad, touchpad_inventory(&result));
                let _ = touchpad_sender.send((id, Observation::Touchpads(result, summary)));
            });
            if let Some(service_id) = service_tracker.borrow_mut().begin() {
                loading_numberpad_service.set_text("Reading external NumberPad service status…");
                let service_sender = sender.clone();
                std::thread::spawn(move || {
                    let result = numberpad_service::observe();
                    let _ = service_sender.send((service_id, Observation::NumberPadService(result)));
                });
            } else {
                loading_numberpad_service.set_text("Previous NumberPad service query is still in progress; no additional query started. Other observations refresh independently.");
            }
            let display_sender = sender.clone();
            std::thread::spawn(move || {
                let outputs = inventory_displays();
                let backlight = observe_screenpad_backlight(Path::new("/sys/class/backlight"));
                let layout_summary = snapshot_summary(
                    CapabilitySurface::DisplayLayout,
                    display_inventory(&outputs),
                );
                let panel_summary = snapshot_summary(
                    CapabilitySurface::ScreenpadBrightness,
                    screenpad_inventory(&backlight),
                );
                let _ = display_sender.send((
                    id,
                    Observation::Display(outputs, backlight, layout_summary, panel_summary),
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
        let display =
            capability_summary(report.get(CapabilitySurface::DisplayLayout), &report.host);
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
    fn keyboard_gui_requires_one_idle_confirmed_native_request() {
        assert_eq!(
            keyboard_action_request(false, false, false, 1),
            Err("confirm one keyboard action")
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
        assert!(
            keyboard_trial_target(&inventory_keyboard_led_candidates(&root), &host, 1).is_err()
        );
        candidates.truncate(1);
        assert_eq!(
            keyboard_trial_target(&Ok(candidates), &host, 1),
            Err("ASUS USB keyboard interface unavailable or unexpected")
        );
        assert!(keyboard_trial_target(&Ok(Vec::new()), &host, 1).is_err());
        assert!(keyboard_trial_target(&Err(io::Error::other("denied")), &host, 1).is_err());
        assert!(
            keyboard_trial_target(&Ok(Vec::new()), &Err(io::Error::other("no DMI")), 1).is_err()
        );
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
    fn mode_banner_identifies_the_build_and_keyboard_entry_point() {
        let read_only = gui_mode_text(false, false);
        assert!(read_only.contains("READ-ONLY"));
        assert!(read_only.contains("make gui-keyboard"));
        assert!(gui_mode_text(true, false).contains("EXPERIMENTAL KEYBOARD"));
        assert!(gui_mode_text(false, true).contains("EXPERIMENTAL DISPLAY"));
        assert!(gui_mode_text(true, true).contains("EXPERIMENTAL CONTROLS"));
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
        assert!(
            display_trial_eligibility(&Ok(vec![primary.clone(), lower.clone()]), "x11").is_ok()
        );
        assert!(display_trial_eligibility(&Ok(vec![primary, lower]), "wayland").is_err());
        assert!(display_trial_eligibility(&Ok(vec![]), "x11").is_err());
        assert!(
            display_trial_eligibility(&Err(io::Error::other("KScreen unavailable")), "x11")
                .is_err()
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
        assert!(text.contains(
            "2 candidate(s); current built-in mapping not reverified; selection ambiguous"
        ));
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
