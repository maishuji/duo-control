//! Read inventory on background workers. Only the GTK thread handles results.
use super::{Observation, gui_diagnostics::snapshot_summary};
#[cfg(all(
    feature = "experimental-display-writes",
    feature = "experimental-screenpad-brightness"
))]
use duo_control::display::watchdog::lower_screen_power_state;
use duo_control::{
    backlight::sysfs::inventory_keyboard_led_candidates,
    capabilities::{
        Surface as CapabilitySurface,
        observations::{
            display_inventory, keyboard_inventory, screenpad_inventory, touchpad_inventory,
        },
    },
    display::{inventory_displays, panel_backlight::observe_screenpad_backlight},
    input::inventory_touchpads,
};
use std::{path::Path, sync::mpsc::Sender};
#[cfg(feature = "experimental-writes")]
use {
    super::gui_keyboard::keyboard_trial_target,
    duo_control::capabilities::observations::observe_host,
};
pub(super) fn spawn(
    id: u64,
    sender: &Sender<(u64, Observation)>,
    task: impl FnOnce() -> Observation + Send + std::panic::UnwindSafe + 'static,
    failed: fn() -> Observation,
) {
    let worker = sender.clone();
    if std::thread::Builder::new()
        .spawn(move || {
            let result = std::panic::catch_unwind(task).unwrap_or_else(|_| failed());
            let _ = worker.send((id, result));
        })
        .is_err()
    {
        let _ = sender.send((id, failed()));
    }
}

#[test]
fn worker_panic_finishes_the_generation() {
    use super::gui_refresh::{RefreshTracker, Surface};
    let mut tracker = RefreshTracker::default();
    let id = tracker.begin().expect("start refresh");
    let (tx, rx) = std::sync::mpsc::channel();
    spawn(
        id,
        &tx,
        || panic!("fake inventory failure"),
        || Observation::Touchpads(Err(std::io::Error::other("failed")), String::new()),
    );
    drop(tx);
    let (generation, result) = rx
        .recv_timeout(std::time::Duration::from_secs(2))
        .expect("failure observation");
    assert!(matches!(result, Observation::Touchpads(Err(_), _)));
    assert!(tracker.receive(generation, Surface::Touchpads));
    assert!(tracker.receive(id, Surface::Display));
    assert!(tracker.receive(id, Surface::Keyboard));
    assert!(tracker.begin().is_some());
}

fn unavailable() -> std::io::Error {
    std::io::Error::other("Inventory worker failed")
}

pub(super) fn start(id: u64, sender: &Sender<(u64, Observation)>) {
    spawn(
        id,
        sender,
        || {
            let result = inventory_keyboard_led_candidates(Path::new("/sys/class/leds"));
            #[cfg(feature = "experimental-writes")]
            let eligibility = keyboard_trial_target(
                &result,
                &observe_host(
                    Path::new("/sys/class/dmi/id"),
                    &std::env::var("XDG_SESSION_TYPE").unwrap_or_default(),
                ),
                0,
            )
            .map(|_| ())
            .map_err(str::to_owned);
            #[cfg(not(feature = "experimental-writes"))]
            let eligibility = Err("read-only build".to_owned());
            let summary = snapshot_summary(
                CapabilitySurface::KeyboardBrightness,
                keyboard_inventory(&result),
            );
            Observation::Keyboard(result, summary, eligibility)
        },
        || {
            Observation::Keyboard(
                Err(unavailable()),
                String::new(),
                Err(unavailable().to_string()),
            )
        },
    );
    spawn(
        id,
        sender,
        || {
            let result = inventory_touchpads(Path::new("/sys/class/input"));
            let summary =
                snapshot_summary(CapabilitySurface::NumberPad, touchpad_inventory(&result));
            Observation::Touchpads(result, summary)
        },
        || Observation::Touchpads(Err(unavailable()), String::new()),
    );
    spawn(
        id,
        sender,
        || {
            let outputs = inventory_displays();
            let backlight = observe_screenpad_backlight(Path::new("/sys/class/backlight"));
            let layout_summary = snapshot_summary(
                CapabilitySurface::DisplayLayout,
                display_inventory(&outputs),
            );
            #[cfg(all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            ))]
            let panel_writable = outputs.as_ref().is_ok_and(|outputs| {
                let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
                lower_screen_power_state(outputs, &session).is_ok_and(|on| on)
            })
                && duo_control::display::screenpad_brightness::can_set_brightness().is_ok();
            #[cfg(not(all(
                feature = "experimental-display-writes",
                feature = "experimental-screenpad-brightness"
            )))]
            let panel_writable = false;
            let panel_summary = snapshot_summary(
                CapabilitySurface::ScreenpadBrightness,
                screenpad_inventory(&backlight),
            );
            Observation::Display(
                outputs,
                backlight,
                layout_summary,
                panel_summary,
                panel_writable,
            )
        },
        || {
            Observation::Display(
                Err(unavailable()),
                Err(unavailable()),
                String::new(),
                String::new(),
                false,
            )
        },
    );
}
