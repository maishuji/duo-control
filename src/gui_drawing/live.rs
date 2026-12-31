//! Opt-in child of drawing_runtime.py. No socket discovery or installed entry point.
use super::{Receiver, RecvFlags, replay};
use crate::gui_drawing::{Workspace, adw, gdk, glib, gtk};
use adw::prelude::*;
use std::{
    io,
    path::Path,
    time::{Duration, Instant},
};

// A fresh workspace has no local gesture in flight. Keep it exclusively owned
// by the stream, including idle intervals between contacts.
fn claim(ui: &Workspace) {
    assert!(!ui.active() && ui.origin.get().is_none());
    ui.streaming.set(true);
    ui.refresh("");
}

fn check_stream(ui: &Workspace, deadline: Instant) -> io::Result<()> {
    // GTK may have cancelled while dispatching the same turn as a timeout.
    if !ui.streaming.get() {
        return Err(io::Error::new(
            io::ErrorKind::Interrupted,
            ui.status.text().to_string(),
        ));
    }
    if Instant::now() >= deadline {
        ui.stop("Stream timed out. Finished strokes kept.");
        return Err(io::ErrorKind::TimedOut.into());
    }
    Ok(())
}

fn progress(ui: &Workspace) -> (bool, usize) {
    (ui.active(), ui.session.borrow().canvas().completed().len())
}

fn update_canvas(ui: &Workspace, previous: (bool, usize)) {
    if progress(ui) != previous {
        ui.refresh("");
    } else {
        ui.area.queue_draw();
    }
}

fn canvas_pixels(window: &gtk::Window, ui: &Workspace) -> Vec<u8> {
    let texture = snapshot(window, ui.area.upcast_ref());
    let stride = texture.width() as usize * 4;
    let mut pixels = vec![0; stride * texture.height() as usize];
    texture.download(&mut pixels, stride);
    pixels
}

fn snapshot(window: &gtk::Window, widget: &gtk::Widget) -> gdk::Texture {
    let snapshot = gtk::Snapshot::new();
    widget.parent().unwrap().snapshot_child(widget, &snapshot);
    window
        .renderer()
        .render_texture(snapshot.to_node().expect("mapped workspace"), None)
}

pub(super) fn run(socket: io::Stdin, sample: &str, output: &Path) {
    adw::init().expect("isolated GTK display");
    gtk::Settings::default()
        .unwrap()
        .set_gtk_enable_animations(false);
    let ui = Workspace::new();
    ui.show(true);
    claim(&ui);
    let window = gtk::Window::builder()
        .decorated(false)
        .default_width(900)
        .default_height(800)
        .child(&ui.page)
        .build();
    ui.attach_window(&window);
    window.present();
    // Browserless Broadway can throttle subsequent frame ticks past the
    // lease. Snapshot the mapped widget tree directly, and defer disk I/O.
    let context = glib::MainContext::default();
    let wake = glib::timeout_add_local(Duration::from_millis(2), || glib::ControlFlow::Continue);
    let updates = std::rc::Rc::new(std::cell::Cell::new(0));
    let counter = updates.clone();
    ui.status
        .connect_label_notify(move |_| counter.set(counter.get() + 1));
    let mut receiver = Receiver::default();
    let mut deadline = Instant::now() + Duration::from_secs(1);
    let mut blank = None;
    let mut active = None;
    let result = loop {
        context.iteration(true);
        if let Err(error) = check_stream(&ui, deadline) {
            break Err(error);
        }
        if blank.is_none() {
            if !window.is_mapped() || ui.area.width() == 0 {
                continue;
            }
            blank = Some(canvas_pixels(&window, &ui));
        }
        let previous = progress(&ui);
        let step = receiver.step(&socket, &mut ui.session.borrow_mut(), RecvFlags::DONTWAIT);
        let done = match step {
            Ok(done) => done,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
            Err(e) => break Err(e),
        };
        deadline = Instant::now() + Duration::from_secs(1);
        update_canvas(&ui, previous);
        if done
            || (active.is_none()
                && ui
                    .session
                    .borrow()
                    .canvas()
                    .active()
                    .is_some_and(|s| s.0.len() >= 2))
        {
            window.allocate(window.width(), window.height(), -1, None);
            let pixels = canvas_pixels(&window, &ui);
            let texture = snapshot(&window, ui.page.upcast_ref());
            let background = blank.as_ref().unwrap();
            assert_eq!(background.len(), pixels.len(), "canvas size changed");
            assert!(pixels != *background, "blank canvas");
            if done {
                let (prior, mid) = active.expect("mid-stroke render");
                assert!(pixels != prior, "missing final ink");
                break Ok((mid, texture));
            }
            active = Some((pixels, texture));
        }
    };
    wake.remove();
    if ui.streaming.get() {
        ui.stop(if result.is_ok() {
            "Stream ended."
        } else {
            "Stream disconnected. Finished strokes kept."
        });
    }
    let (mid, end) = result.expect("complete live stream");
    for (phase, texture) in [("active", mid), ("final", end)] {
        texture
            .save_to_png(output.join(format!("{sample}-{phase}.png")))
            .unwrap();
    }
    assert!(!ui.active() && ui.session.borrow().canvas().active().is_none());
    assert!(ui.undo.is_sensitive() && ui.clear.is_sensitive());
    // Only entry, completed strokes and exit should announce a status.
    assert_eq!(
        updates.get(),
        ui.session.borrow().canvas().completed().len() + 2
    );
    if sample == "十" {
        check_cancellation(&ui);
    }
    window.close();
    let fixtures = replay::fixtures();
    replay::check_paths(&ui.session.borrow(), &fixtures[sample].0);
}

#[test]
#[ignore = "requires an explicitly configured isolated GTK Broadway display"]
fn waiting_controls() {
    super::require_broadway();
    adw::init().unwrap();
    let ui = Workspace::new();
    ui.show(true);
    let window = gtk::Window::builder().child(&ui.page).build();
    ui.attach_window(&window);
    window.present();
    assert!(ui.page.is_mapped());
    for action in ["button", "escape", "focus"] {
        claim(&ui);
        assert!(
            ui.mode.is_sensitive(),
            "must allow cancellation before the first packet"
        );
        assert_eq!(ui.mode.label().as_deref(), Some("Cancel stream (Esc)"));
        assert!(ui.status.text().contains("Waiting"));
        assert!(ui.status.text().contains("Editing is disabled"));
        assert!(!ui.undo.is_sensitive() && !ui.clear.is_sensitive() && !ui.sample.is_sensitive());
        match action {
            "button" => ui.mode.emit_clicked(),
            "escape" => assert!(ui.key(gdk::Key::Escape, gdk::ModifierType::empty())),
            _ => ui.focus_lost(),
        }
        assert_eq!(
            check_stream(&ui, Instant::now()).unwrap_err().kind(),
            io::ErrorKind::Interrupted
        );
        assert!(ui.local_input() && ui.sample.is_sensitive());
        assert!(ui.status.text().contains(if action == "focus" {
            "lost focus"
        } else {
            "cancelled"
        }));
    }
    claim(&ui);
    assert_eq!(
        check_stream(&ui, Instant::now()).unwrap_err().kind(),
        io::ErrorKind::TimedOut
    );
    assert!(ui.status.text().contains("timed out"));
    assert!(ui.local_input() && ui.sample.is_sensitive());
    window.close();
}

fn check_cancellation(ui: &Workspace) {
    let finished = ui.session.borrow().canvas().completed().to_vec();
    for escape in [true, false] {
        claim(ui);
        let mut receiver = Receiver::default();
        let accept = |receiver: &mut Receiver, packet: &[u8]| {
            let previous = progress(ui);
            receiver
                .accept(packet, 1, &mut ui.session.borrow_mut())
                .unwrap();
            update_canvas(ui, previous);
        };
        accept(&mut receiver, b"[1,7,0,90,0,[]]");
        assert!(!ui.begin(ui.area.width() as f64 / 2., ui.area.height() as f64 / 2.));
        ui.undo();
        ui.ask_clear();
        assert!(!ui.confirmation.get_visible());
        accept(&mut receiver, b"[1,7,1,90,1,[[57,2],[53,3],[54,4]]]");
        assert!(ui.session.borrow().canvas().active().is_some());
        assert!(!ui.undo.is_sensitive() && !ui.clear.is_sensitive());
        if escape {
            assert!(ui.key(gdk::Key::Escape, gdk::ModifierType::empty()));
        } else {
            ui.focus_lost();
        }
        assert!(
            ui.status
                .text()
                .contains(if escape { "cancelled" } else { "lost focus" })
        );
        assert!(!ui.streaming.get() && !ui.active());
        assert!(ui.session.borrow().canvas().active().is_none());
        assert_eq!(ui.session.borrow().canvas().completed(), finished);
    }
}

// The supervisor observes titles as barriers, never stroke contents. The same
// GTK thread that dispatches the controls must service the guardian heartbeat.
pub(super) fn workspace_rescue(socket: io::Stdin, fd: u32, fault: &str) {
    use std::{io::Write, os::unix::fs::FileTypeExt};
    let path = format!("/proc/self/fd/{fd}");
    assert!(std::fs::metadata(&path).unwrap().file_type().is_fifo());
    let mut pipe = std::fs::OpenOptions::new().write(true).open(path).unwrap();
    rustix::io::ioctl_fionbio(&pipe, true).unwrap();
    adw::init().unwrap();
    gtk::Settings::default()
        .unwrap()
        .set_gtk_enable_animations(false);
    let ui = Workspace::new();
    ui.show(true);
    claim(&ui);
    let window = gtk::Window::builder()
        .title("DuoDrawing")
        .default_width(900)
        .default_height(800)
        .child(&ui.page)
        .build();
    ui.attach_window(&window);
    let clicked = std::rc::Rc::new(std::cell::Cell::new(false));
    let signal = clicked.clone();
    ui.mode.connect_clicked(move |_| signal.set(true));
    let other = gtk::Window::builder().title("DuoOther").build();
    other.set_visible(true);
    window.set_visible(true);
    let context = glib::MainContext::default();
    let wake = glib::timeout_add_local(Duration::from_millis(2), || glib::ControlFlow::Continue);
    let end = Instant::now() + Duration::from_secs(8);
    let mut next = Instant::now();
    let mut ready = false;
    let mut guide = false;
    let mut saved = None;
    let mut receiver = Receiver::default();
    while ui.streaming.get() {
        context.iteration(true);
        assert!(Instant::now() < end, "workspace rescue timed out");
        if !ui.streaming.get() || !window.is_active() {
            continue;
        }
        if Instant::now() >= next {
            let clock = rustix::time::clock_gettime(rustix::time::ClockId::Monotonic);
            let ns = clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64;
            let mut pulse = [b'H'; 9];
            pulse[1..].copy_from_slice(&ns.to_be_bytes());
            if pipe.write_all(&pulse).is_err() {
                ui.stop("Guardian disconnected");
                break;
            }
            next = Instant::now() + Duration::from_millis(40);
        }
        if !ready {
            assert!(ui.mode.grab_focus());
            window.set_title(Some("DuoReady"));
            ready = true;
        }
        if saved.is_some() && fault == "button" {
            if !guide && ui.guide.has_focus() {
                guide = true;
                window.set_title(Some("DuoGuide"));
            } else if guide && ui.mode.has_focus() {
                window.set_title(Some("DuoCancel"));
            }
        }
        if fault == "sequence" && saved.is_none() {
            let session = ui.session.borrow();
            let canvas = session.canvas();
            let title = match (canvas.previous().len(), canvas.completed().len()) {
                (0, 2) => Some("DuoFirst"),
                (2, 0) => Some("DuoNext"),
                (2, 3) => Some("DuoSecond"),
                _ => None,
            };
            if title.is_some() && window.title().as_deref() != title {
                window.set_title(title);
            }
            if title == Some("DuoSecond") {
                saved = Some(canvas.completed().to_vec());
            }
        }
        let previous = progress(&ui);
        let result = receiver.step(&socket, &mut ui.session.borrow_mut(), RecvFlags::DONTWAIT);
        match result {
            Ok(false) => update_canvas(&ui, previous),
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
            Err(e) if fault == "stalled" && e.kind() == io::ErrorKind::ConnectionAborted => {
                ui.stop("Guardian disconnected");
                break;
            }
            other => panic!("unexpected stream result: {other:?}"),
        }
        let session = ui.session.borrow();
        if saved.is_none()
            && fault != "sequence"
            && session.canvas().completed().len() == 1
            && session.canvas().active().is_some()
        {
            saved = Some(session.canvas().completed().to_vec());
            window.set_title(Some("DuoInk"));
        }
    }
    wake.remove();
    let token = if ui.status.text().contains("lost focus") {
        b'F'
    } else if ui.status.text().contains("cancelled") {
        if clicked.get() { b'B' } else { 0x1b }
    } else {
        assert_eq!(fault, "stalled");
        assert!(ui.status.text().contains("Guardian disconnected"));
        0
    };
    if token != 0 {
        pipe.write_all(&[token]).unwrap();
    }
    assert!(!ui.active() && ui.local_input());
    assert!(ui.undo.is_sensitive() && ui.clear.is_sensitive());
    assert!(ui.session.borrow().canvas().active().is_none());
    assert_eq!(
        ui.session.borrow().canvas().completed(),
        saved.expect("one completed stroke")
    );
    if fault == "sequence" {
        let fixtures = replay::fixtures();
        replay::check_paths(&ui.session.borrow(), &fixtures["口"].0);
        for _ in 0..4 {
            ui.undo.emit_clicked(); // Three strokes, then the character put aside.
        }
        replay::check_paths(&ui.session.borrow(), &fixtures["十"].0);
    }
    window.close();
    other.close();
}
