#[cfg(feature = "experimental-display-writes")]
use clap::Parser;
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::watchdog::WatchdogWorkerArgs;
use duo_control::numberpad_service::{self, ServiceObservation};
use duo_control::{
    backlight::sysfs::CandidateEvidence,
    display::{DisplayOutput, panel_backlight::PanelBacklightObservation},
    input::TouchpadInventory,
};
use libadwaita::{self as adw, glib, gtk, prelude::*};
use std::cell::RefCell;
use std::io;
use std::rc::Rc;

#[cfg(target_os = "linux")]
mod gui_x11_peer;

#[cfg(feature = "experimental-touch-routing")]
mod gui_touch;

#[cfg(all(target_os = "linux", feature = "experimental-numberpad-writes"))]
#[path = "gui_numberpad_x11.rs"]
mod numberpad_x11;

#[cfg(feature = "desktop-alpha")]
mod gui_drawing;
mod gui_inventory;
mod gui_numberpad;
use gui_diagnostics::{numberpad_service_text, touchpad_text};
use gui_numberpad::NumberPadView;
mod gui_widgets;
use gui_widgets::scroll_page;
#[cfg(feature = "experimental-numberpad-writes")]
use gui_widgets::{page, page_intro};
mod gui_diagnostics;
mod gui_refresh;
use gui_refresh::{FocusRefresh, RefreshTracker, ServiceRefreshTracker, Surface};
mod gui_settings;
#[cfg(feature = "desktop-alpha")]
mod gui_shortcut;
#[cfg(feature = "experimental-numberpad-writes")]
use gui_settings::START_PAGES;
use gui_settings::theme_selector;
#[cfg(any(
    feature = "experimental-writes",
    all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    )
))]
mod gui_brightness;
mod gui_keyboard;
mod gui_lower;
mod gui_pad_page;
#[cfg(not(feature = "experimental-numberpad-writes"))]
mod gui_sketch;
use gui_keyboard::KeyboardPage;
use gui_lower::LowerPage;
use gui_pad_page::PadPage;
#[cfg(any(
    feature = "experimental-writes",
    feature = "experimental-display-writes"
))]
struct ActionContext<'a> {
    window: &'a adw::ApplicationWindow,
    refresh: &'a gtk::Button,
    tracker: &'a Rc<RefCell<RefreshTracker>>,
    action_pending: &'a Rc<std::cell::Cell<bool>>,
    #[cfg(any(
        feature = "desktop-alpha",
        all(
            feature = "experimental-display-writes",
            feature = "experimental-screenpad-brightness"
        )
    ))]
    edits: &'a Rc<std::cell::Cell<usize>>,
}
enum Observation {
    Keyboard(
        io::Result<Vec<CandidateEvidence>>,
        String,
        Result<(), String>,
    ),
    Touchpads(io::Result<TouchpadInventory>, String),
    NumberPadService(io::Result<Vec<ServiceObservation>>),
    NumberPadControl(io::Result<NumberPadView>),
    Display(
        io::Result<Vec<DisplayOutput>>,
        io::Result<Option<PanelBacklightObservation>>,
        String,
        String,
        bool,
    ),
}

impl Observation {
    fn surface(&self) -> Option<Surface> {
        match self {
            Self::Keyboard(_, _, _) => Some(Surface::Keyboard),
            Self::Touchpads(_, _) => Some(Surface::Touchpads),
            Self::NumberPadService(_) | Self::NumberPadControl(_) => None,
            Self::Display(_, _, _, _, _) => Some(Surface::Display),
        }
    }
}

#[cfg(feature = "experimental-display-writes")]
#[derive(Parser)]
struct HiddenWorker {
    #[command(flatten)]
    request: WatchdogWorkerArgs,
}

struct Pages {
    kb: KeyboardPage,
    lower: LowerPage,
    pad: PadPage,
    #[cfg(feature = "desktop-alpha")]
    drawing: Rc<gui_drawing::Workspace>,
}

impl Pages {
    fn new() -> Self {
        Self {
            kb: KeyboardPage::new(),
            lower: LowerPage::new(),
            pad: PadPage::new(),
            #[cfg(feature = "desktop-alpha")]
            drawing: gui_drawing::Workspace::new(),
        }
    }
}

#[cfg(feature = "experimental-numberpad-writes")]
fn sidebar_navigation(pages: &Pages) -> (gtk::Box, gtk::ListBox, gtk::Box) {
    let Pages { kb, lower, pad, .. } = pages;
    let body = gtk::Box::new(gtk::Orientation::Horizontal, 0);
    let sidebar = gtk::ListBox::new();
    sidebar.add_css_class("navigation-sidebar");
    sidebar.update_property(&[gtk::accessible::Property::Label("Control sections")]);
    sidebar.set_selection_mode(gtk::SelectionMode::Single);
    for title in START_PAGES.into_iter().chain(["Settings"]) {
        let label = gtk::Label::new(Some(title));
        label.set_xalign(0.0);
        label.set_margin_start(12);
        label.set_margin_end(12);
        label.set_margin_top(10);
        label.set_margin_bottom(10);
        sidebar.append(&label);
    }
    let content = gtk::Box::new(gtk::Orientation::Vertical, 0);
    let overview = gtk::Label::new(Some("Overview"));
    overview.set_xalign(0.0);
    overview.set_margin_start(24);
    overview.set_margin_top(20);
    overview.add_css_class("title-1");
    overview.set_accessible_role(gtk::AccessibleRole::Heading);
    content.append(&overview);
    let sections = [
        kb.keyboard_page.clone(),
        lower.lower_page.clone(),
        pad.numberpad_page.clone(),
    ];
    let intros = [kb.intro.clone(), lower.intro.clone(), pad.intro.clone()];
    for section in &sections {
        content.append(section);
    }
    #[cfg(feature = "desktop-alpha")]
    let drawing = pages.drawing.clone();
    #[cfg(feature = "desktop-alpha")]
    content.append(&drawing.page);
    let settings = page();
    page_intro(
        &settings,
        "Settings",
        "Changes apply immediately and are saved when you close Duo Control.",
    );
    content.append(&settings);
    let settings_page = settings.clone();
    let scroll = scroll_page(&content);
    scroll.set_hexpand(true);
    let adjustment = scroll.vadjustment();
    let keyboard_details = kb.keyboard_details.clone();
    let display_details = lower.display_details.clone();
    let timed_detail = lower.timed_off.clone();
    sidebar.connect_row_selected(move |_, row| {
        let index = row.map_or(0, |row| row.index());
        let compact = index == 0;
        #[cfg(feature = "desktop-alpha")]
        drawing.show(index == START_PAGES.len() as i32 - 1);
        settings_page.set_visible(index == START_PAGES.len() as i32);
        overview.set_visible(compact);
        keyboard_details.set_visible(!compact);
        display_details.set_visible(!compact);
        timed_detail.set_visible(!compact);
        for (id, section) in sections.iter().enumerate() {
            section.set_visible(compact || index == id as i32 + 1);
            intros[id].set_visible(!compact);
            section.set_margin_bottom(if compact { 0 } else { 24 });
        }
        adjustment.set_value(0.0);
    });

    content.set_margin_bottom(20);
    body.append(&sidebar);
    body.append(&gtk::Separator::new(gtk::Orientation::Vertical));
    body.append(&scroll);
    (body, sidebar, settings)
}

fn build_window(
    app: &adw::Application,
    refresh: &gtk::Button,
    pages: &Pages,
) -> adw::ApplicationWindow {
    #[cfg(feature = "experimental-numberpad-writes")]
    let (navigation, sidebar, settings) = sidebar_navigation(pages);
    #[cfg(not(feature = "experimental-numberpad-writes"))]
    let navigation = {
        let Pages { kb, lower, pad } = pages;
        let tabs = gtk::Notebook::new();
        tabs.append_page(
            &scroll_page(&kb.keyboard_page),
            Some(&gtk::Label::new(Some("Keyboard"))),
        );
        tabs.append_page(
            &scroll_page(&lower.lower_page),
            Some(&gtk::Label::new(Some("Lower screen"))),
        );
        tabs.append_page(
            &scroll_page(&pad.numberpad_page),
            Some(&gtk::Label::new(Some("NumberPad"))),
        );
        tabs.append_page(
            &scroll_page(&gui_sketch::sketch_page()),
            Some(&gtk::Label::new(Some("Sketch demo"))),
        );
        tabs
    };

    let header = adw::HeaderBar::new();
    header.set_show_start_title_buttons(false);
    header.set_show_end_title_buttons(false);
    header.pack_start(refresh);
    let close_button = gtk::Button::from_icon_name("window-close-symbolic");
    close_button.set_tooltip_text(Some("Close window"));
    close_button.update_property(&[gtk::accessible::Property::Label("Close window")]);
    header.pack_end(&close_button);

    let layout = gtk::Box::new(gtk::Orientation::Vertical, 0);
    layout.append(&header);
    layout.append(&navigation);
    let window = adw::ApplicationWindow::builder()
        .application(app)
        .title(if cfg!(feature = "experimental-display-writes") {
            "Duo Control"
        } else if cfg!(feature = "experimental-writes") {
            "Duo Control — keyboard control"
        } else if cfg!(feature = "experimental-numberpad-writes") {
            "Duo Control — NumberPad control"
        } else {
            "Duo Control — read-only"
        })
        .default_width(800)
        .default_height(580)
        .content(&layout)
        .build();
    #[cfg(feature = "desktop-alpha")]
    pages.drawing.attach(&window);
    let theme = theme_selector(&window);
    #[cfg(not(feature = "experimental-numberpad-writes"))]
    header.pack_end(&theme);
    #[cfg(feature = "experimental-numberpad-writes")]
    gui_settings::attach(
        &window,
        &settings,
        &sidebar,
        &pages.kb.keyboard_restore,
        theme,
    );
    let close_window = window.downgrade();
    close_button.connect_clicked(move |_| {
        if let Some(window) = close_window.upgrade() {
            window.close();
        }
    });

    window
}

fn main() {
    #[cfg(feature = "desktop-alpha")]
    gui_shortcut::dispatch();
    #[cfg(feature = "experimental-touch-routing")]
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("__touch-preview")) {
        if let Err(error) = gui_touch::worker() {
            println!("{error}");
            std::process::exit(1);
        }
        return;
    }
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
        .application_id(if cfg!(feature = "desktop-alpha") {
            "io.github.duo_control.DuoControl.Alpha"
        } else {
            "io.github.duo_control.DuoControl"
        })
        .build();

    app.connect_activate(activate);
    app.run();
}

fn activate(app: &adw::Application) {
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
    let pages = Rc::new(Pages::new());
    let window = build_window(app, &refresh, &pages);
    let tracker = Rc::new(RefCell::new(RefreshTracker::default()));
    let service_tracker = Rc::new(RefCell::new(ServiceRefreshTracker::default()));
    let edits = Rc::new(std::cell::Cell::new(0_usize));
    let action_pending = Rc::new(std::cell::Cell::new(false));
    let numberpad_pending = pages.pad.pending();
    #[cfg(any(
        feature = "experimental-writes",
        feature = "experimental-display-writes"
    ))]
    let context = ActionContext {
        window: &window,
        refresh: &refresh,
        tracker: &tracker,
        action_pending: &action_pending,
        #[cfg(any(
            feature = "desktop-alpha",
            all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            )
        ))]
        edits: &edits,
    };
    #[cfg(feature = "experimental-writes")]
    pages.kb.connect_actions(&context);
    #[cfg(feature = "experimental-display-writes")]
    pages.lower.connect_actions(&context);
    let (sender, receiver) = std::sync::mpsc::channel::<(u64, Observation)>();
    let request_numberpad = pages.pad.connect(sender.clone());
    // The result timer owns the pages. The button must not keep its own handlers alive.
    let weak_pages = Rc::downgrade(&pages);
    let receiving_tracker = tracker.clone();
    let receiving_service_tracker = service_tracker.clone();
    let receiving_edits = edits.clone();
    let receiving_pending = action_pending.clone();
    let window_weak = window.downgrade();
    let receiving_refresh = refresh.clone();
    glib::timeout_add_local(std::time::Duration::from_millis(50), move || {
        if window_weak.upgrade().is_none() {
            return glib::ControlFlow::Break;
        }
        while let Ok((id, observation)) = receiver.try_recv() {
            if let Observation::NumberPadControl(result) = observation {
                pages.pad.receive(id, result);
                continue;
            }
            let Some(surface) = observation.surface() else {
                if let Observation::NumberPadService(result) = observation
                    && receiving_service_tracker.borrow_mut().receive(id)
                {
                    pages
                        .pad
                        .numberpad_service_status
                        .set_text(&numberpad_service_text(&result));
                }
                continue;
            };
            let mut tracker = receiving_tracker.borrow_mut();
            if !tracker.receive(id, surface) {
                continue;
            }
            let refresh_complete = !tracker.busy();
            receiving_refresh.set_sensitive(refresh_complete && !receiving_pending.get());
            drop(tracker);
            match observation {
                Observation::Keyboard(result, summary, eligibility) => {
                    pages.kb.observe(result, summary, eligibility)
                }
                Observation::Touchpads(result, summary) => {
                    pages
                        .pad
                        .touchpad
                        .set_text(&format!("{}\n\n{summary}", touchpad_text(result)));
                }
                Observation::NumberPadService(_) | Observation::NumberPadControl(_) => {}
                Observation::Display(
                    result,
                    backlight,
                    layout_summary,
                    panel_summary,
                    panel_writable,
                ) => pages.lower.observe(
                    result,
                    backlight,
                    layout_summary,
                    panel_summary,
                    panel_writable,
                ),
            }
            #[cfg(feature = "experimental-writes")]
            pages
                .kb
                .update_sensitivity(refresh_complete && !receiving_pending.get());
            #[cfg(feature = "experimental-display-writes")]
            pages
                .lower
                .update_sensitivity(refresh_complete && !receiving_pending.get());
        }
        let resume = receiving_tracker
            .borrow()
            .ready_to_resume(receiving_edits.get(), receiving_pending.get());
        if resume {
            receiving_refresh.emit_clicked();
        }
        glib::ControlFlow::Continue
    });
    let requested_edits = edits.clone();
    let requested_pending = action_pending.clone();
    refresh.connect_clicked(move |button| {
        let Some(pages) = weak_pages.upgrade() else {
            return;
        };
        let Some(id) = tracker
            .borrow_mut()
            .request(requested_edits.get(), requested_pending.get())
        else {
            return;
        };
        button.set_sensitive(false);
        pages.lower.begin_refresh();
        pages.kb.begin_refresh();
        pages.pad.touchpad.set_text("Loading…");
        gui_inventory::start(id, &sender);
        request_numberpad();
        if let Some(service_id) = service_tracker.borrow_mut().begin() {
            pages
                .pad
                .numberpad_service_status
                .set_text("Reading external NumberPad service status…");
            gui_inventory::spawn(
                service_id,
                &sender,
                || Observation::NumberPadService(numberpad_service::observe()),
                || {
                    Observation::NumberPadService(Err(io::Error::other(
                        "NumberPad service worker failed",
                    )))
                },
            );
        } else {
            pages.pad.numberpad_service_status.set_text(concat!(
                "Previous NumberPad service query is still in progress; ",
                "no additional query started. Other observations refresh independently."
            ));
        }
    });
    let focus = RefCell::new(FocusRefresh::default());
    let on_return = refresh.downgrade();
    window.connect_is_active_notify(move |window| {
        if let Some(button) = on_return.upgrade() {
            let ready = button.is_sensitive() && !action_pending.get() && !numberpad_pending.get();
            let refresh_now = focus
                .borrow_mut()
                .changed(window.is_active(), ready, edits.get());
            if refresh_now {
                button.emit_clicked();
            }
        }
    });
    window.present();
    refresh.emit_clicked();
}
#[cfg(test)]
#[path = "gui_tests.rs"]
mod tests;
