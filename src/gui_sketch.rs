//! Offline drawing demonstration for the notebook build.
use super::gui_widgets::{card, page};
use duo_control::draw::{Canvas, PadBounds};
use libadwaita::{gtk, prelude::*};
use std::{cell::RefCell, rc::Rc};
pub(super) fn sketch_page() -> gtk::Box {
    let sketch_page = page();
    let sketch_box = gtk::Box::new(gtk::Orientation::Vertical, 12);
    let sketch_title = gtk::Label::new(Some("Offline sketch demonstration"));
    sketch_title.set_xalign(0.0);
    sketch_title.add_css_class("title-3");
    sketch_box.append(&sketch_title);
    let sketch_hint = gtk::Label::new(Some(
        "Draw with the on-screen pointer inside this uncalibrated rectangle. This does not read the NumberPad, change its mode, recognize handwriting or insert text. Nothing is saved.",
    ));
    sketch_hint.set_xalign(0.0);
    sketch_hint.set_wrap(true);
    sketch_box.append(&sketch_hint);
    let drawing = gtk::DrawingArea::new();
    drawing.set_content_width(480);
    drawing.set_content_height(260);
    drawing.update_property(&[gtk::accessible::Property::Label(
        "Offline sketch demonstration rectangle",
    )]);
    let sketch_state = Canvas::new(PadBounds {
        min_x: 0,
        max_x: 1000,
        min_y: 0,
        max_y: 1000,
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
                            cr.arc(
                                first.x * f64::from(width),
                                first.y * f64::from(height),
                                2.0,
                                0.0,
                                std::f64::consts::TAU,
                            );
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
                    let to_axis = |point: f64, length: i32| {
                        (point / f64::from(length) * 1000.0).round() as i32
                    };
                    if area.width() > 0
                        && area.height() > 0
                        && for_begin
                            .borrow_mut()
                            .start(0, to_axis(x, area.width()), to_axis(y, area.height()))
                            .is_ok()
                    {
                        area.queue_draw();
                    }
                }
            });
            let for_move = canvas.clone();
            let move_drawing = drawing.downgrade();
            let move_start = start;
            drag.connect_drag_update(move |_, dx, dy| {
                if let Some(area) = move_drawing.upgrade()
                    && area.width() > 0
                    && area.height() > 0
                {
                    let (x, y) = move_start.get();
                    let to_axis = |point: f64, length: i32| {
                        (point / f64::from(length) * 1000.0).round() as i32
                    };
                    if for_move
                        .borrow_mut()
                        .move_to(
                            0,
                            to_axis(x + dx, area.width()),
                            to_axis(y + dy, area.height()),
                        )
                        .is_ok()
                    {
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
                if for_undo.borrow_mut().undo().is_ok() {
                    undo_drawing.queue_draw();
                }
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
    sketch_page
}
