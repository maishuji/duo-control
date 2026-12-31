use super::{Workspace, adw, glib, gtk, replay};
use adw::prelude::*;
use std::{path::Path, time::Duration};

#[test]
#[ignore = "requires an isolated GTK display; writes PNGs under target/drawing"]
fn render_workspace() {
    adw::init().expect("initialize GTK on the test display");
    let output = Path::new("target/drawing");
    std::fs::create_dir_all(output).expect("create screenshot directory");
    let style = adw::StyleManager::default();
    style.set_color_scheme(adw::ColorScheme::ForceLight);
    let settings = gtk::Settings::default().expect("GTK settings");
    settings.set_gtk_enable_animations(false);

    let samples = replay::fixtures();
    for (name, width, height) in [
        ("normal", 900, 800),
        ("active-sample", 900, 800),
        ("confirmation", 900, 900),
        ("narrow", 360, 960),
        ("十", 900, 800),
        ("口", 900, 800),
        ("が", 900, 800),
        ("永", 900, 800),
        ("學", 900, 800),
        ("dark-200", 900, 1200),
    ] {
        if name == "dark-200" {
            style.set_color_scheme(adw::ColorScheme::ForceDark);
            settings.set_gtk_xft_dpi(192 * 1024);
        }
        let ui = Workspace::new();
        ui.show(true);
        let window = gtk::Window::builder()
            .decorated(false)
            .default_width(width)
            .default_height(height)
            .child(&ui.page)
            .build();
        if let Some((paths, frames)) = samples.get(name) {
            ui.mode.emit_clicked();
            replay::replay(&mut ui.session.borrow_mut(), paths, frames);
            ui.refresh("Synthetic handwriting replay.");
            assert!(ui.undo.is_sensitive() && ui.clear.is_sensitive());
        } else if name != "normal" {
            ui.mode.emit_clicked();
            ui.sample.emit_clicked();
            assert!(ui.active() && ui.example.get());
        }
        if name == "confirmation" {
            ui.clear.emit_clicked();
            assert!(ui.confirmation.get_visible());
        }

        let paintable = gtk::WidgetPaintable::new(Some(&window));
        window.present();
        let context = glib::MainContext::default();
        let mut captured = false;
        for _ in 0..50 {
            while context.iteration(false) {}
            if window.is_mapped() && ui.area.width() > 0 {
                let snapshot = gtk::Snapshot::new();
                paintable.snapshot(&snapshot, window.width().into(), window.height().into());
                if let Some(node) = snapshot.to_node() {
                    let renderer = window.renderer();
                    let texture = renderer.render_texture(&node, None);
                    texture
                        .save_to_png(output.join(format!("{name}.png")))
                        .expect("save screenshot");
                    captured = true;
                    break;
                }
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        if name == "normal" {
            check_interactions(&ui);
        }
        window.close();
        assert!(captured, "missing {name}");
    }
}

fn check_interactions(ui: &Workspace) {
    use gtk::gdk::{Key, ModifierType};
    let count = || ui.session.borrow().canvas().completed().len();
    let start = || {
        ui.begin(
            f64::from(ui.area.width()) / 2.,
            f64::from(ui.area.height()) / 2.,
        )
    };
    assert!(!start());
    ui.sample.emit_clicked();
    assert_eq!(count(), 2);
    assert!(!ui.active());
    ui.mode.emit_clicked();
    assert!(!ui.begin(0., 0.));
    assert!(start());
    assert!(!ui.clear.is_sensitive() && !ui.undo.is_sensitive());
    ui.motion(0., 0., true);
    assert!(!ui.example.get());
    assert_eq!(count(), 3);
    ui.sample();
    assert_eq!(count(), 3);
    assert!(start());
    ui.motion(8., 4., false);
    assert!(ui.key(Key::Escape, ModifierType::empty()));
    ui.motion(10., 4., true);
    assert!(!ui.active());
    assert_eq!(count(), 3);
    assert!(ui.key(Key::z, ModifierType::CONTROL_MASK));
    assert_eq!(count(), 2);
    ui.mode.emit_clicked();
    assert!(start());
    ui.motion(5000., 0., false);
    ui.motion(0., 0., true);
    assert_eq!(count(), 2);
    assert!(!ui.active());
    ui.mode.emit_clicked();
    assert!(start());
    ui.show(false);
    assert!(!ui.active());
    assert!(!ui.key(Key::z, ModifierType::CONTROL_MASK));
    ui.show(true);
    ui.clear.emit_clicked();
    assert!(ui.cancel.is_focus());
    ui.cancel.emit_clicked();
    assert_eq!(count(), 2);
    let ctrl_enter = || ui.key(Key::Return, ModifierType::CONTROL_MASK);
    assert!(!ctrl_enter() && !ui.next.is_sensitive());
    ui.mode.emit_clicked();
    assert!(!ui.key(Key::Return, ModifierType::empty()));
    assert!(start() && ctrl_enter());
    assert_eq!(count(), 2);
    assert!(ui.active() && ui.status.text().contains("Lift your finger"));
    ui.motion(0., 0., true);
    assert!(ctrl_enter() && ui.active());
    assert_eq!(count(), 0);
    ui.next.emit_clicked();
    assert!(ui.status.text().contains("Draw a character first"));
    assert!(ui.undo.is_sensitive() && ui.clear.is_sensitive());
    ui.undo.emit_clicked();
    assert_eq!(count(), 3);
    ui.next.emit_clicked();
    ui.clear.emit_clicked();
    ui.confirm.emit_clicked();
    assert_eq!(count(), 0);
    assert!(!ui.undo.is_sensitive());
}
