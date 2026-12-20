//! Narrow ScreenPad brightness writer for the locally configured GX650RX POC.
use std::io;
#[cfg(feature = "experimental-display-writes")]
use std::io::Write;
use std::path::Path;
#[cfg(feature = "experimental-display-writes")]
use std::process::{Command, Stdio};
use std::time::Duration;

use super::panel_backlight::PanelBacklightObservation;
use super::screenpad_trial::observe_trial_host;

const ATTRIBUTE: &str = "/sys/class/backlight/asus_screenpad/brightness";
const MAXIMUM: u32 = 235;
/// Lowest selectable native level in the POC.
pub const MIN_LEVEL: u32 = 10;
/// Highest selectable native level in the POC.
pub const MAX_LEVEL: u32 = MAXIMUM;

fn validate_level(panel: &PanelBacklightObservation, level: u32) -> io::Result<()> {
    if panel.kind != "raw" || panel.max_brightness != MAXIMUM {
        return Err(io::Error::other(
            "Unexpected ScreenPad backlight capabilities",
        ));
    }
    if !(MIN_LEVEL..=MAX_LEVEL).contains(&level) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("Brightness must be {MIN_LEVEL}–{MAX_LEVEL}"),
        ));
    }
    Ok(())
}

/// Check the exact host and the already configured, non-interactive write permission.
pub fn can_set_brightness() -> io::Result<()> {
    let host = observe_trial_host(Path::new("/sys"))?;
    validate_level(&host.panel, MIN_LEVEL)?;
    let args = ["-n", "-l", "/usr/bin/tee", ATTRIBUTE].map(Into::into);
    let permission =
        super::run_kscreen_program(Path::new("/usr/bin/sudo"), &args, Duration::from_secs(2))?;
    if !permission.status.success() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "ScreenPad brightness permission not available",
        ));
    }
    Ok(())
}

#[cfg(feature = "experimental-display-writes")]
mod writer {
    use super::*;
    use std::sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    };

    pub(super) struct Permit(&'static AtomicBool);

    impl Permit {
        pub(super) fn acquire(busy: &'static AtomicBool) -> io::Result<Arc<Self>> {
            if busy.swap(true, Ordering::Acquire) {
                return Err(io::Error::new(
                    io::ErrorKind::WouldBlock,
                    "Brightness write pending",
                ));
            }
            Ok(Arc::new(Self(busy)))
        }
    }

    impl Drop for Permit {
        fn drop(&mut self) {
            self.0.store(false, Ordering::Release);
        }
    }

    pub(super) fn run(
        permit: Arc<Permit>,
        timeout: Duration,
        wait: impl FnOnce() -> io::Result<()> + Send + 'static,
    ) -> io::Result<()> {
        use std::sync::mpsc::{self, RecvTimeoutError};
        let (sender, receiver) = mpsc::channel();
        // Create the worker before sudo so a thread creation failure cannot orphan a child.
        std::thread::Builder::new().spawn(move || {
            let result = wait();
            drop(permit);
            let _ = sender.send(result);
        })?;
        match receiver.recv_timeout(timeout) {
            Ok(result) => result,
            Err(RecvTimeoutError::Timeout) => Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "Brightness writer timed out; the write may still take effect",
            )),
            Err(RecvTimeoutError::Disconnected) => {
                Err(io::Error::other("Brightness worker disconnected"))
            }
        }
    }
}

#[cfg(feature = "experimental-display-writes")]
static BUSY: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// A timed-out helper may still be writing. Keep display mutations disabled until it exits.
#[cfg(feature = "experimental-display-writes")]
pub fn writer_pending() -> bool {
    BUSY.load(std::sync::atomic::Ordering::Acquire)
}

/// Set a nonzero native level through the existing exact-path sudo policy and read it back.
/// `TimedOut` means the outcome is unknown, not cancelled. A late write is possible.
/// Concurrent attempts in this process return `WouldBlock` while the writer is pending.
#[cfg(feature = "experimental-display-writes")]
pub fn set_brightness(level: u32, session: &str) -> io::Result<u32> {
    change_brightness(session, |_| Ok(level))
}

#[cfg(feature = "experimental-display-writes")]
fn change_brightness(
    session: &str,
    target: impl FnOnce(&PanelBacklightObservation) -> io::Result<u32>,
) -> io::Result<u32> {
    if session != "x11" {
        return Err(io::Error::other(
            "ScreenPad brightness requires an X11 session",
        ));
    }
    let permit = writer::Permit::acquire(&BUSY)?;
    let guard = std::sync::Arc::new(super::watchdog::lower_screen_guard()?);
    if !super::watchdog::lower_screen_power_state(&super::inventory_displays()?, session)? {
        return Err(io::Error::other(
            "Turn on the lower screen before adjusting brightness",
        ));
    }
    let worker_guard = guard.clone();
    apply_verified(
        target,
        || Ok(observe_trial_host(Path::new("/sys"))?.panel),
        |level| {
            writer::run(permit.clone(), Duration::from_secs(2), move || {
                // A timeout returns to the GUI before the helper has necessarily exited.
                let _guard = worker_guard;
                write_level(level)
            })
        },
    )
}

#[cfg(feature = "experimental-display-writes")]
fn apply_verified(
    target: impl FnOnce(&PanelBacklightObservation) -> io::Result<u32>,
    mut observe: impl FnMut() -> io::Result<PanelBacklightObservation>,
    write: impl FnOnce(u32) -> io::Result<()>,
) -> io::Result<u32> {
    let before = observe()?;
    let level = target(&before)?;
    validate_level(&before, level)?;
    if before.brightness == level && before.actual_brightness == level {
        return Ok(level);
    }
    write(level)?;
    let observed =
        observe().map_err(|e| io::Error::other(format!("Brightness write not verified: {e}")))?;
    validate_level(&observed, level)?;
    if observed.brightness != level || observed.actual_brightness != level {
        return Err(io::Error::other(format!(
            "Requested {level}; driver reports target {} and actual {}",
            observed.brightness, observed.actual_brightness
        )));
    }
    Ok(observed.actual_brightness)
}

#[cfg(feature = "experimental-display-writes")]
fn write_level(level: u32) -> io::Result<()> {
    let mut child = Command::new("/usr/bin/sudo")
        .args(["-n", "--", "/usr/bin/tee", ATTRIBUTE])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    let sent = child
        .stdin
        .take()
        .ok_or_else(|| io::Error::other("Brightness pipe unavailable"))
        .and_then(|mut pipe| writeln!(pipe, "{level}"));
    // Keep the action pending until sudo has reaped tee; killing only sudo
    // cannot establish that the authorized writer has stopped.
    let status = child.wait()?;
    sent?;
    if !status.success() {
        return Err(io::Error::other(format!(
            "Brightness helper exited with {status}"
        )));
    }
    Ok(())
}

#[cfg(feature = "desktop-alpha")]
#[derive(Clone, Copy)]
/// One relative ScreenPad brightness change requested by the desktop user.
pub enum Step {
    Up,
    Down,
}

#[cfg(feature = "desktop-alpha")]
fn step_target(panel: &PanelBacklightObservation, step: Step) -> io::Result<u32> {
    validate_level(panel, panel.brightness)?;
    if panel.actual_brightness != panel.brightness {
        return Err(io::Error::other(
            "ScreenPad brightness is unsettled; refresh before retrying",
        ));
    }
    Ok(match step {
        Step::Up => (panel.brightness + 10).min(MAX_LEVEL),
        Step::Down => panel.brightness.saturating_sub(10).max(MIN_LEVEL),
    })
}

/// Apply one bounded step to the freshly observed level under the display lock.
#[cfg(feature = "desktop-alpha")]
pub fn step_brightness(step: Step, session: &str) -> io::Result<u32> {
    change_brightness(session, |panel| step_target(panel, step))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(feature = "experimental-display-writes")]
    #[test]
    fn timeout_blocks_retries_until_fake_writer_is_reaped() {
        use std::sync::{atomic::AtomicBool, mpsc};
        static BUSY: AtomicBool = AtomicBool::new(false);
        let permit = writer::Permit::acquire(&BUSY).unwrap();
        let (release, pending) = mpsc::channel();
        let (finished, reaped) = mpsc::channel();
        let limit = Duration::from_secs(2);
        let result = writer::run(permit, Duration::from_millis(20), move || {
            pending.recv_timeout(limit).map_err(io::Error::other)?;
            finished.send(()).unwrap();
            Ok(())
        });
        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::TimedOut);
        assert_eq!(
            writer::Permit::acquire(&BUSY).err().unwrap().kind(),
            io::ErrorKind::WouldBlock
        );
        release.send(()).unwrap();
        reaped.recv_timeout(limit).unwrap();
        let start = std::time::Instant::now();
        while writer::Permit::acquire(&BUSY).is_err() {
            assert!(start.elapsed() < limit);
            std::thread::yield_now();
        }
    }

    #[cfg(feature = "experimental-display-writes")]
    #[test]
    fn prompt_fake_writer_preserves_result_and_releases_permit() {
        use std::sync::atomic::AtomicBool;
        static BUSY: AtomicBool = AtomicBool::new(false);
        let limit = Duration::from_secs(2);
        let result = writer::run(writer::Permit::acquire(&BUSY).unwrap(), limit, || {
            Err(io::ErrorKind::BrokenPipe.into())
        });
        assert_eq!(result.unwrap_err().kind(), io::ErrorKind::BrokenPipe);
        writer::run(writer::Permit::acquire(&BUSY).unwrap(), limit, || Ok(())).unwrap();
    }

    #[test]
    fn brightness_cannot_turn_the_panel_off_or_exceed_its_range() {
        let mut panel = PanelBacklightObservation {
            brightness: 11,
            actual_brightness: 11,
            max_brightness: 235,
            kind: "raw".into(),
        };
        assert!(validate_level(&panel, MIN_LEVEL).is_ok());
        assert!(validate_level(&panel, MAX_LEVEL).is_ok());
        assert!(validate_level(&panel, 0).is_err());
        assert!(validate_level(&panel, MIN_LEVEL - 1).is_err());
        assert!(validate_level(&panel, MAX_LEVEL + 1).is_err());
        panel.max_brightness = 255;
        assert!(validate_level(&panel, 11).is_err());
    }

    #[cfg(feature = "desktop-alpha")]
    #[test]
    fn relative_steps_require_matching_valid_levels_and_clamp_only_the_result() {
        let panel = |brightness, actual_brightness| PanelBacklightObservation {
            brightness,
            actual_brightness,
            max_brightness: 235,
            kind: "raw".into(),
        };
        for (start, up, down) in [
            (10, 20, 10),
            (15, 25, 10),
            (120, 130, 110),
            (230, 235, 220),
            (235, 235, 225),
        ] {
            assert_eq!(step_target(&panel(start, start), Step::Up).unwrap(), up);
            assert_eq!(step_target(&panel(start, start), Step::Down).unwrap(), down);
        }
        for invalid in [panel(0, 0), panel(9, 9), panel(236, 236), panel(50, 49)] {
            assert!(step_target(&invalid, Step::Up).is_err());
        }
    }

    #[cfg(feature = "desktop-alpha")]
    #[test]
    fn shortcut_skips_bounds_and_verifies_each_write() {
        let panel = |level, actual| PanelBacklightObservation {
            brightness: level,
            actual_brightness: actual,
            max_brightness: 235,
            kind: "raw".into(),
        };
        let up = |p: &PanelBacklightObservation| step_target(p, Step::Up);
        assert_eq!(
            apply_verified(up, || Ok(panel(235, 235)), |_| panic!("already at maximum")).unwrap(),
            235
        );
        assert!(apply_verified(up, || Ok(panel(50, 49)), |_| panic!("unstable")).is_err());
        for (requested, actual) in [(60, 60), (50, 60), (60, 50)] {
            let mut reads = [panel(50, 50), panel(requested, actual)].into_iter();
            let mut writes = Vec::new();
            let result = apply_verified(
                up,
                || Ok(reads.next().unwrap()),
                |level| {
                    writes.push(level);
                    Ok(())
                },
            );
            assert_eq!(writes, [60]);
            assert_eq!(result.ok(), (requested == 60 && actual == 60).then_some(60));
        }
        let error = apply_verified(
            up,
            || Ok(panel(50, 50)),
            |_| Err(io::ErrorKind::PermissionDenied.into()),
        )
        .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::PermissionDenied);
    }

    #[cfg(feature = "desktop-alpha")]
    #[test]
    fn display_guard_refuses_a_second_owner() {
        let _guard = super::super::watchdog::lower_screen_guard().unwrap();
        assert_eq!(
            super::super::watchdog::lower_screen_guard()
                .unwrap_err()
                .kind(),
            io::ErrorKind::WouldBlock
        );
    }
}
