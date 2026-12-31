//! Local GTK gestures only. This workspace has no physical NumberPad adapter.
#[cfg(all(test, target_os = "linux"))]
mod ipc;
#[cfg(test)]
mod render;
#[cfg(test)]
mod replay;
mod surface;
use super::gui_widgets::{card, page, page_intro};
use duo_control::draw::{
    CanvasError,
    simulation::{Event, Mode, Refusal, Session, Snapshot},
};
use libadwaita::{self as adw, glib, gtk, gtk::gdk, prelude::*};
use std::{
    cell::{Cell, RefCell},
    rc::Rc,
};
use surface::{BOUNDS, Surface};

const IDLE: Snapshot = Snapshot {
    all_up: true,
    keys_released: true,
    idle: true,
    suppressed: false,
    slot: 0,
};
const ACTIVE: Snapshot = Snapshot {
    suppressed: true,
    ..IDLE
};

// The offline owner alternates two slots, but only one contact may draw at a time.
fn simulated_session() -> Session {
    Session::new(BOUNDS, 2).expect("fixed positive simulation bounds")
}

pub(super) struct Workspace {
    pub(super) page: gtk::Box,
    area: gtk::DrawingArea,
    mode: gtk::Button,
    next: gtk::Button,
    undo: gtk::Button,
    clear: gtk::Button,
    sample: gtk::Button,
    guide: gtk::CheckButton,
    width: gtk::DropDown,
    status: gtk::Label,
    confirmation: gtk::Box,
    cancel: gtk::Button,
    confirm: gtk::Button,
    session: RefCell<Session>,
    origin: Cell<Option<(Surface, f64, f64)>>,
    example: Cell<bool>,
    #[cfg(all(test, target_os = "linux"))]
    streaming: Cell<bool>,
}

fn button(text: &str) -> gtk::Button {
    gtk::Button::builder()
        .label(text)
        .height_request(44)
        .build()
}

// GTK 4.8 treats FlowBox as a selection grid. For a wrapping toolbar, tab
// through the controls instead of focusing cells or skipping their contents.
mod toolbar_box {
    use super::{glib, gtk};
    use gtk::{prelude::*, subclass::prelude::*};

    #[derive(Default)]
    pub struct Toolbar;

    #[glib::object_subclass]
    impl ObjectSubclass for Toolbar {
        const NAME: &'static str = "DuoDrawingToolbar";
        type Type = super::DrawingToolbar;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for Toolbar {}
    impl BoxImpl for Toolbar {}
    impl WidgetImpl for Toolbar {
        fn focus(&self, direction: gtk::DirectionType) -> bool {
            use gtk::DirectionType::{TabBackward, TabForward};
            if !matches!(direction, TabBackward | TabForward) {
                return self.parent_focus(direction);
            }
            let Some(row) = self.obj().first_child() else {
                return false;
            };
            let backwards = direction == TabBackward;
            let mut cell = row.focus_child().or_else(|| {
                if backwards {
                    row.last_child()
                } else {
                    row.first_child()
                }
            });
            while let Some(item) = cell {
                if item
                    .first_child()
                    .is_some_and(|control| control.child_focus(direction))
                {
                    return true;
                }
                cell = if backwards {
                    item.prev_sibling()
                } else {
                    item.next_sibling()
                };
            }
            false
        }
    }
}

glib::wrapper! {
    pub struct DrawingToolbar(ObjectSubclass<toolbar_box::Toolbar>)
        @extends gtk::Box, gtk::Widget,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget, gtk::Orientable;
}

fn toolbar(items: &[&gtk::Widget]) -> DrawingToolbar {
    let row = gtk::FlowBox::builder()
        .selection_mode(gtk::SelectionMode::None)
        .min_children_per_line(1)
        .max_children_per_line(items.len() as u32)
        .column_spacing(6)
        .row_spacing(4)
        .build();
    for item in items {
        let child = gtk::FlowBoxChild::new();
        child.set_focusable(false);
        child.set_child(Some(*item));
        row.insert(&child, -1);
    }
    let toolbar: DrawingToolbar = glib::Object::builder()
        .property("orientation", gtk::Orientation::Vertical)
        .build();
    toolbar.append(&row);
    toolbar
}

impl Workspace {
    pub(super) fn new() -> Rc<Self> {
        let page = page();
        page.set_spacing(12);
        page_intro(
            &page,
            "Drawing",
            "Simulation only. Your physical NumberPad is unchanged. Nothing is saved or converted to text.",
        );
        let mode = button("Start drawing");
        mode.add_css_class("suggested-action");
        mode.add_css_class("duo-primary");
        let next = button("Next character (Ctrl+Enter)");
        let undo = button("Undo (Ctrl+Z)");
        let clear = button("Clear drawing…");
        page.append(&toolbar(&[
            mode.upcast_ref(),
            next.upcast_ref(),
            undo.upcast_ref(),
            clear.upcast_ref(),
        ]));
        let confirmation = gtk::Box::new(gtk::Orientation::Vertical, 4);
        let warning = gtk::Label::new(Some("Clear all strokes? This cannot be undone."));
        warning.set_wrap(true);
        confirmation.append(&warning);
        let cancel = button("Cancel");
        let confirm = button("Clear all");
        confirm.add_css_class("destructive-action");
        confirmation.append(&toolbar(&[cancel.upcast_ref(), confirm.upcast_ref()]));
        confirmation.set_visible(false);
        page.append(&confirmation);
        let body = gtk::Box::new(gtk::Orientation::Vertical, 6);
        let status = gtk::Label::builder().xalign(0.).wrap(true).build();
        status.set_accessible_role(gtk::AccessibleRole::Status);
        body.append(&status);
        let area = gtk::DrawingArea::builder()
            .content_height(288)
            .hexpand(true)
            .vexpand(true)
            .build();
        area.update_property(&[gtk::accessible::Property::Label(
            "Simulated writing surface",
        )]);
        body.append(&area);
        page.append(&card(&body));
        let guide = gtk::CheckButton::with_label("Square guide");
        guide.set_active(true);
        let width = gtk::DropDown::from_strings(&["Thin", "Medium", "Thick"]);
        width.set_selected(1);
        width.update_property(&[gtk::accessible::Property::Label("Ink width")]);
        let ink = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        ink.append(&gtk::Label::new(Some("Ink width")));
        ink.append(&width);
        let sample = button("Show example");
        page.append(&toolbar(&[
            guide.upcast_ref(),
            ink.upcast_ref(),
            sample.upcast_ref(),
        ]));
        let ui = Rc::new(Self {
            page,
            area,
            mode,
            next,
            undo,
            clear,
            sample,
            guide,
            width,
            status,
            confirmation,
            cancel,
            confirm,
            session: RefCell::new(simulated_session()),
            origin: Cell::new(None),
            example: Cell::new(false),
            #[cfg(all(test, target_os = "linux"))]
            streaming: Cell::new(false),
        });
        ui.connect();
        ui.refresh("Start drawing to practise, or show an example.");
        ui
    }

    fn connect(self: &Rc<Self>) {
        for (button, action) in [
            (&self.mode, Self::toggle as fn(&Self)),
            (&self.next, Self::next_character),
            (&self.undo, Self::undo),
            (&self.clear, Self::ask_clear),
            (&self.cancel, Self::cancel_clear),
            (&self.confirm, Self::clear),
            (&self.sample, Self::sample),
        ] {
            let weak = Rc::downgrade(self);
            button.connect_clicked(move |_| {
                if let Some(ui) = weak.upgrade() {
                    action(&ui);
                }
            });
        }
        let area = self.area.downgrade();
        self.guide.connect_toggled(move |_| {
            if let Some(a) = area.upgrade() {
                a.queue_draw();
            }
        });
        let area = self.area.downgrade();
        self.width.connect_selected_notify(move |_| {
            if let Some(a) = area.upgrade() {
                a.queue_draw();
            }
        });
        let weak = Rc::downgrade(self);
        self.area.set_draw_func(move |area, cr, w, h| {
            if let Some(ui) = weak.upgrade() {
                let ink = match ui.width.selected() {
                    0 => 1.5,
                    2 => 6.,
                    _ => 3.,
                };
                if let Err(error) = Surface::fit(w, h).paint(
                    cr,
                    ui.session.borrow().canvas(),
                    area.style_context().color(),
                    ui.guide.is_active(),
                    ink,
                ) {
                    eprintln!("Drawing failed: {error}");
                }
            }
        });
        let weak = Rc::downgrade(self);
        self.area.connect_resize(move |_, w, h| {
            if let Some(ui) = weak.upgrade()
                && ui
                    .origin
                    .get()
                    .is_some_and(|(s, _, _)| s != Surface::fit(w, h))
            {
                ui.stop("Size changed. Unfinished stroke discarded.");
            }
        });
        let drag = gtk::GestureDrag::new();
        drag.set_button(1);
        drag.set_propagation_phase(gtk::PropagationPhase::Capture);
        let weak = Rc::downgrade(self);
        drag.connect_drag_begin(move |gesture, x, y| {
            if let Some(ui) = weak.upgrade()
                && ui.begin(x, y)
            {
                gesture.set_state(gtk::EventSequenceState::Claimed);
            }
        });
        let weak = Rc::downgrade(self);
        drag.connect_drag_update(move |_, x, y| {
            if let Some(ui) = weak.upgrade() {
                ui.motion(x, y, false);
            }
        });
        let weak = Rc::downgrade(self);
        drag.connect_drag_end(move |_, x, y| {
            if let Some(ui) = weak.upgrade() {
                ui.motion(x, y, true);
            }
        });
        let weak = Rc::downgrade(self);
        drag.connect_cancel(move |_, _| {
            if let Some(ui) = weak.upgrade()
                && ui.origin.get().is_some()
            {
                ui.stop("Input interrupted. Unfinished stroke discarded.");
            }
        });
        self.area.add_controller(drag);
    }

    pub(super) fn show(&self, visible: bool) {
        if !visible {
            self.stop("Drawing stopped.");
        }
        self.page.set_visible(visible);
    }

    pub(super) fn attach(self: &Rc<Self>, window: &adw::ApplicationWindow) {
        self.attach_window(window.upcast_ref());
    }

    fn attach_window(self: &Rc<Self>, window: &gtk::Window) {
        let weak = Rc::downgrade(self);
        window.connect_is_active_notify(move |window| {
            if !window.is_active()
                && let Some(ui) = weak.upgrade()
            {
                ui.focus_lost();
            }
        });
        let keys = gtk::EventControllerKey::new();
        keys.set_propagation_phase(gtk::PropagationPhase::Capture);
        let weak = Rc::downgrade(self);
        keys.connect_key_pressed(move |_, key, _, state| {
            if let Some(ui) = weak.upgrade()
                && ui.key(key, state)
            {
                glib::Propagation::Stop
            } else {
                glib::Propagation::Proceed
            }
        });
        window.add_controller(keys);
    }

    fn focus_lost(&self) {
        self.stop("Drawing stopped when the window lost focus.");
    }

    fn local_input(&self) -> bool {
        #[cfg(all(test, target_os = "linux"))]
        {
            !self.streaming.get()
        }
        #[cfg(not(all(test, target_os = "linux")))]
        {
            true
        }
    }

    fn key(&self, key: gdk::Key, state: gdk::ModifierType) -> bool {
        if !self.page.is_mapped() {
            return false;
        }
        if key == gdk::Key::Escape
            && (!self.local_input() || self.active() || self.confirmation.get_visible())
        {
            self.cancel_drawing();
            true
        } else if key == gdk::Key::z
            && state & gtk::accelerator_get_default_mod_mask() == gdk::ModifierType::CONTROL_MASK
            && !self.confirmation.get_visible()
        {
            self.undo();
            true
        } else if matches!(key, gdk::Key::Return | gdk::Key::KP_Enter)
            && state & gtk::accelerator_get_default_mod_mask() == gdk::ModifierType::CONTROL_MASK
            && self.active()
            && !self.confirmation.get_visible()
        {
            self.next_character();
            true
        } else {
            false
        }
    }

    fn active(&self) -> bool {
        self.session.borrow().mode() == Mode::Draw
    }

    fn refresh(&self, message: &str) {
        let (count, previous) = {
            let session = self.session.borrow();
            let canvas = session.canvas();
            (canvas.completed().len(), !canvas.previous().is_empty())
        };
        let active = self.active();
        let editing =
            self.local_input() && !self.confirmation.get_visible() && self.origin.get().is_none();
        self.mode.set_label(if !self.local_input() {
            "Cancel stream (Esc)"
        } else if active {
            "Exit drawing (Esc)"
        } else {
            "Start drawing"
        });
        self.mode
            .set_sensitive(active || !self.confirmation.get_visible());
        self.area
            .set_cursor_from_name(if active { Some("crosshair") } else { None });
        // Stay focusable on an empty canvas; activation then explains itself.
        self.next.set_sensitive(
            active && !self.confirmation.get_visible() && self.origin.get().is_none(),
        );
        self.undo.set_sensitive(editing && (count > 0 || previous));
        self.clear.set_sensitive(editing && (count > 0 || previous));
        self.sample.set_sensitive(editing && count == 0);
        let mode = if active {
            "Drawing"
        } else if !self.local_input() {
            "Waiting for input"
        } else {
            "Ready"
        };
        let message = if self.local_input() || !message.is_empty() {
            message
        } else {
            "Editing is disabled until the stream ends. Cancel to edit finished strokes."
        };
        let plural = if count == 1 { "" } else { "s" };
        let sample = if self.example.get() {
            "Example · "
        } else {
            ""
        };
        self.status.set_text(&format!(
            "{sample}{mode} · {count} stroke{plural}. {message}"
        ));
        self.area.queue_draw();
    }

    fn cancel_drawing(&self) {
        self.stop(if self.local_input() {
            "Drawing stopped."
        } else {
            "Stream cancelled. Finished strokes kept."
        });
    }

    fn toggle(&self) {
        if self.active() || !self.local_input() {
            self.cancel_drawing();
            return;
        }
        let result = self.session.borrow_mut().enter(Mode::Draw, ACTIVE);
        if let Err(e) = result {
            self.fail(e);
            return;
        }
        self.refresh("Drag or use one finger inside the frame. Lift between strokes.");
    }

    fn stop(&self, message: &str) {
        if self.local_input()
            && !self.active()
            && !self.confirmation.get_visible()
            && self.session.borrow().mode() != Mode::Recovering
        {
            return;
        }
        #[cfg(all(test, target_os = "linux"))]
        self.streaming.set(false);
        self.origin.set(None);
        self.confirmation.set_visible(false);
        let mut session = self.session.borrow_mut();
        session.interrupt();
        // Only this synthetic owner can acknowledge restoration synchronously.
        if session.mode() == Mode::Recovering && session.restore(IDLE, true).is_err() {
            drop(session);
            self.refresh("Could not reset the simulation.");
            return;
        }
        drop(session);
        self.refresh(message);
    }

    fn fail(&self, error: Refusal) {
        let message = match error {
            Refusal::Ink(CanvasError::CapacityReached) => {
                "Drawing full. Undo or clear strokes to continue."
            }
            Refusal::Busy => "Lift your finger first.",
            _ => "Input interrupted. Start drawing again.",
        };
        if self.session.borrow().mode() == Mode::Recovering {
            self.stop(message);
        } else {
            self.refresh(message);
        }
    }

    fn feed(&self, events: &[Event]) -> bool {
        let result = events
            .iter()
            .try_for_each(|e| self.session.borrow_mut().feed(*e));
        if let Err(e) = result {
            self.fail(e);
            return false;
        }
        self.area.queue_draw();
        true
    }

    fn begin(&self, x: f64, y: f64) -> bool {
        if !self.local_input() || !self.active() || self.confirmation.get_visible() {
            return false;
        }
        let surface = Surface::fit(self.area.width(), self.area.height());
        let Some((px, py)) = surface.coordinates(x, y) else {
            self.refresh("Start inside the frame.");
            return false;
        };
        if !self.feed(&[
            Event::Tracking(0),
            Event::X(px),
            Event::Y(py),
            Event::Report,
        ]) {
            return false;
        }
        self.origin.set(Some((surface, x, y)));
        self.next.set_sensitive(false);
        self.undo.set_sensitive(false);
        self.clear.set_sensitive(false);
        self.sample.set_sensitive(false);
        true
    }

    fn motion(&self, dx: f64, dy: f64, end: bool) {
        let Some((surface, x, y)) = self.origin.get() else {
            return;
        };
        let Some((px, py)) = surface.coordinates(x + dx, y + dy) else {
            self.stop("Left the frame. Unfinished stroke discarded.");
            return;
        };
        if !self.feed(&[Event::X(px), Event::Y(py), Event::Report]) {
            return;
        }
        if end && self.feed(&[Event::Tracking(-1), Event::Report]) {
            self.origin.set(None);
            self.example.set(false);
            self.refresh("");
        }
    }

    // Allowed during a stream: the owner keeps sending reports, not characters.
    fn next_character(&self) {
        let result = self.session.borrow_mut().next_character();
        match result {
            Ok(true) => {
                self.example.set(false);
                self.refresh(if self.local_input() {
                    "Next character. Undo brings the last one back."
                } else {
                    "Next character. The last one is kept."
                });
            }
            Ok(false) => self.refresh("Draw a character first."),
            Err(e) => self.fail(e),
        }
    }

    fn undo(&self) {
        if !self.local_input() {
            return;
        }
        let restoring = self.session.borrow().canvas().completed().is_empty();
        let result = self.session.borrow_mut().undo();
        match result {
            Ok(removed) => {
                if self.session.borrow().canvas().completed().is_empty() {
                    self.example.set(false);
                }
                self.refresh(if removed && restoring {
                    "Last character restored."
                } else if removed {
                    "Stroke removed."
                } else {
                    "Nothing to undo."
                });
            }
            Err(e) => self.fail(e),
        }
    }

    fn ask_clear(&self) {
        if !self.local_input() {
            return;
        }
        if self.origin.get().is_some() {
            self.refresh("Lift your finger before clearing.");
            return;
        }
        self.confirmation.set_visible(true);
        self.refresh("");
        self.cancel.grab_focus();
    }
    fn cancel_clear(&self) {
        self.confirmation.set_visible(false);
        self.refresh("Kept all strokes.");
        self.clear.grab_focus();
    }
    fn clear(&self) {
        if !self.confirmation.get_visible() {
            return;
        }
        self.confirmation.set_visible(false);
        let result = self.session.borrow_mut().clear_confirmed();
        if let Err(e) = result {
            self.fail(e);
            return;
        }
        self.example.set(false);
        self.refresh("Drawing cleared.");
        self.mode.grab_focus();
    }
    fn sample(&self) {
        if !self.local_input()
            || self.origin.get().is_some()
            || !self.session.borrow().canvas().completed().is_empty()
        {
            return;
        }
        let was_active = self.active();
        if !was_active {
            self.toggle();
        }
        use Event::*;
        for (x, y, x2, y2) in [(400, 440, 1100, 440), (750, 160, 750, 840)] {
            if !self.feed(&[
                Tracking(0),
                X(x),
                Y(y),
                Report,
                X(x2),
                Y(y2),
                Report,
                Tracking(-1),
                Report,
            ]) {
                return;
            }
        }
        self.example.set(true);
        if was_active {
            self.refresh("Two crossing strokes.");
        } else {
            self.stop("Two crossing strokes.");
        }
    }
}
