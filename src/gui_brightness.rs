//! Debounce only user edits and keep the latest value while a writer is busy.
#[cfg(any(
    feature = "desktop-alpha",
    test,
    all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    )
))]
use libadwaita::{self as adw, glib};
use libadwaita::{gtk, prelude::*};
#[cfg(all(test, feature = "experimental-writes"))]
use std::cell::RefCell;
#[cfg(any(
    feature = "desktop-alpha",
    test,
    all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    )
))]
use std::rc::Rc;
#[cfg(any(
    feature = "desktop-alpha",
    all(test, feature = "experimental-writes"),
    all(
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness"
    )
))]
pub(super) fn auto_apply_brightness(
    slider: &gtk::Scale,
    window: &adw::ApplicationWindow,
    edits: Rc<std::cell::Cell<usize>>,
    busy: Rc<std::cell::Cell<bool>>,
    apply: impl Fn(&gtk::Scale) + 'static,
) {
    let timer = Rc::new(std::cell::Cell::new(None::<glib::SourceId>));
    let cancel = timer.clone();
    let cancelled_edits = edits.clone();
    slider.connect_sensitive_notify(move |slider| {
        if !slider.is_sensitive()
            && let Some(source) = cancel.take()
        {
            source.remove();
            cancelled_edits.set(cancelled_edits.get() - 1);
        }
    });
    let window = window.downgrade();
    let apply = Rc::new(apply);
    slider.connect_value_changed(move |slider| {
        // Refresh populates both sliders while insensitive. Never echo a readback.
        if !slider.is_sensitive() {
            return;
        }
        if let Some(source) = timer.take() {
            source.remove();
        } else {
            edits.set(edits.get() + 1);
        }
        let edits = edits.clone();
        let pending = timer.clone();
        let window = window.clone();
        let slider = slider.downgrade();
        let apply = apply.clone();
        let busy = busy.clone();
        let source = glib::timeout_add_local(std::time::Duration::from_millis(250), move || {
            let target = window
                .upgrade()
                .filter(|w| w.is_visible())
                .and_then(|_| slider.upgrade())
                .filter(|s| s.is_sensitive());
            // Keep only the newest edit until the previous write has been verified.
            if target.is_some() && busy.get() {
                return glib::ControlFlow::Continue;
            }
            pending.take();
            edits.set(edits.get() - 1);
            if let Some(slider) = target {
                apply(&slider);
            }
            glib::ControlFlow::Break
        });
        timer.set(Some(source));
    });
}

#[cfg(feature = "experimental-writes")]
pub(super) fn keyboard_brightness_scale() -> gtk::Scale {
    let scale = gtk::Scale::with_range(gtk::Orientation::Horizontal, 0.0, 3.0, 1.0);
    // GTK uses the page increment for wheel input, defaulting to ten steps.
    scale.set_increments(1.0, 1.0);
    scale
}

#[cfg(all(test, feature = "experimental-writes"))]
pub(super) fn check_pending_slider_edits() {
    let keyboard = keyboard_brightness_scale();
    let wheel = keyboard
        .observe_controllers()
        .iter::<glib::Object>()
        .flatten()
        .find_map(|controller| controller.downcast::<gtk::EventControllerScroll>().ok())
        .expect("GTK scale scroll controller");
    for (delta, expected) in [
        (-1.0, 1.0),
        (-1.0, 2.0),
        (-1.0, 3.0),
        (1.0, 2.0),
        (1.0, 1.0),
        (1.0, 0.0),
    ] {
        assert!(wheel.emit_by_name::<bool>("scroll", &[&0.0_f64, &delta]));
        assert_eq!(keyboard.value(), expected);
    }
    let window = adw::ApplicationWindow::builder().build();
    let slider = gtk::Scale::with_range(gtk::Orientation::Horizontal, 0.0, 100.0, 1.0);
    window.set_content(Some(&slider));
    window.set_visible(true);
    let busy = Rc::new(std::cell::Cell::new(true));
    let edits = Rc::new(std::cell::Cell::new(0));
    let writes = Rc::new(RefCell::new(Vec::new()));
    let recorded = writes.clone();
    let blocked = busy.clone();
    auto_apply_brightness(
        &slider,
        &window,
        edits.clone(),
        busy.clone(),
        move |slider| {
            if !blocked.get() {
                recorded.borrow_mut().push(slider.value());
            }
        },
    );
    let wait = || {
        let event_loop = glib::MainLoop::new(None, false);
        let stop = event_loop.clone();
        glib::timeout_add_local_once(std::time::Duration::from_millis(400), move || stop.quit());
        event_loop.run();
    };
    slider.set_value(30.0);
    slider.set_value(45.0);
    wait();
    assert!(writes.borrow().is_empty());
    assert_eq!(edits.get(), 1);
    busy.set(false);
    wait();
    assert_eq!(*writes.borrow(), [45.0]);
    assert_eq!(edits.get(), 0);
    slider.set_value(50.0);
    slider.set_sensitive(false);
    slider.set_value(60.0);
    wait();
    assert_eq!(*writes.borrow(), [45.0]);
    assert_eq!(edits.get(), 0);
    window.close();
}
