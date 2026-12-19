//! Opt-in GX650RX legacy driver bridge. Changes X11 Num Lock, not I²C or driver settings.
use std::ffi::{c_char, c_int, c_uint, c_ulong, c_void};
use std::io;
use std::ptr;

const CORE_KEYBOARD: c_uint = 0x0100;
const NUM_LOCK: c_ulong = 0xff7f;

#[link(name = "X11")]
unsafe extern "C" {
    fn XOpenDisplay(name: *const c_char) -> *mut c_void;
    fn XCloseDisplay(display: *mut c_void) -> c_int;
    fn XInternAtom(display: *mut c_void, name: *const c_char, only_if_exists: c_int) -> c_ulong;
    fn XkbKeysymToModifiers(display: *mut c_void, keysym: c_ulong) -> c_uint;
    fn XkbLockModifiers(
        display: *mut c_void,
        device: c_uint,
        affect: c_uint,
        values: c_uint,
    ) -> c_int;
    fn XkbGetNamedIndicator(
        display: *mut c_void,
        name: c_ulong,
        index: *mut c_int,
        state: *mut c_int,
        map: *mut c_void,
        real: *mut c_int,
    ) -> c_int;
}

struct Display(*mut c_void);
impl Drop for Display {
    fn drop(&mut self) {
        // SAFETY: this wrapper owns one non-null XOpenDisplay connection.
        unsafe { XCloseDisplay(self.0) };
    }
}

const DRIVER_SETTINGS: &str = "/usr/share/asus-numberpad-driver/numberpad_dev";

fn driver_flag(text: &str, flag: &str) -> Option<bool> {
    let mut in_main = false;
    let mut matching = text.lines().filter_map(|line| {
        let line = line.trim();
        if line.starts_with('[') {
            in_main = line == "[main]";
        }
        let (key, value) = line.split_once('=')?;
        (in_main && key.trim() == flag).then_some(value.trim())
    });
    match (matching.next(), matching.next()) {
        (Some("1"), None) => Some(true),
        (Some("0"), None) => Some(false),
        _ => None,
    }
}

pub(super) fn legacy_numlock(desired: Option<bool>) -> io::Result<bool> {
    let display = std::env::var("DISPLAY").unwrap_or_default();
    if std::env::var("XDG_SESSION_TYPE").as_deref() != Ok("x11")
        || !display.strip_prefix(':').is_some_and(|tail| {
            let mut fields = tail.split('.');
            fields.next().is_some_and(|v| v.parse::<u32>().is_ok())
                && fields.next().is_none_or(|v| v.parse::<u32>().is_ok())
                && fields.next().is_none()
        })
        || std::fs::read_to_string("/sys/class/dmi/id/board_name")?.trim() != "GX650RX"
    {
        return Err(io::Error::other(
            "legacy NumberPad control requires local X11 on GX650RX",
        ));
    }
    let services = duo_control::numberpad_service::observe()?;
    if !matches!(services.as_slice(), [service] if service.active_state == "active" && service.sub_state == "running")
    {
        return Err(io::Error::other(
            "expected exactly one running ASUS NumberPad user service",
        ));
    }
    let settings = std::fs::read_to_string(DRIVER_SETTINGS)?;
    if driver_flag(&settings, "sys_numlock_enables_numpad") != Some(true) {
        return Err(io::Error::other(
            "installed driver is not configured to follow system Num Lock",
        ));
    }
    let name = std::ffi::CString::new(display).map_err(io::Error::other)?;
    // SAFETY: passing a valid NUL-terminated local display name; no connection is shared.
    let raw = unsafe { XOpenDisplay(name.as_ptr()) };
    if raw.is_null() {
        return Err(io::Error::other("cannot open the local X11 display"));
    }
    let display = Display(raw);
    // SAFETY: display is live, C strings and out parameters are valid for each synchronous call.
    unsafe {
        let atom = XInternAtom(display.0, c"Num Lock".as_ptr(), 1);
        let mask = XkbKeysymToModifiers(display.0, NUM_LOCK);
        let indicator = || {
            let mut active = 0;
            (XkbGetNamedIndicator(
                display.0,
                atom,
                ptr::null_mut(),
                &mut active,
                ptr::null_mut(),
                ptr::null_mut(),
            ) != 0)
                .then_some(active != 0)
        };
        if atom == 0 || !mask.is_power_of_two() || mask & 0xf8 == 0 {
            return Err(io::Error::other(
                "X11 Num Lock mapping is unavailable or ambiguous",
            ));
        }
        let current =
            indicator().ok_or_else(|| io::Error::other("X11 Num Lock state unavailable"))?;
        let Some(enabled) = desired.filter(|enabled| *enabled != current) else {
            return Ok(current);
        };
        if XkbLockModifiers(
            display.0,
            CORE_KEYBOARD,
            mask,
            if enabled { mask } else { 0 },
        ) == 0
            || indicator() != Some(enabled)
        {
            return Err(io::Error::other(
                "X11 Num Lock change was not confirmed; inspect before retrying",
            ));
        }
        Ok(enabled)
    }
}

pub(super) fn driver_mode(desired: Option<bool>) -> Option<bool> {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    loop {
        let mode = std::fs::read_to_string(DRIVER_SETTINGS)
            .ok()
            .and_then(|text| driver_flag(&text, "enabled"));
        if desired.is_none() || mode == desired || std::time::Instant::now() >= deadline {
            return mode;
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
}

#[cfg(test)]
mod tests {
    use super::driver_flag;

    fn config_follows_numlock(text: &str) -> bool {
        driver_flag(text, "sys_numlock_enables_numpad") == Some(true)
    }

    #[test]
    fn driver_mode_is_separate_from_numlock_opt_in() {
        let config = "[main]\nsys_numlock_enables_numpad=1\nenabled=0\n";
        assert_eq!(driver_flag(config, "enabled"), Some(false));
        assert_eq!(
            driver_flag("[main]\nsys_numlock_enables_numpad=1", "enabled"),
            None
        );
    }

    #[test]
    fn requires_explicit_unambiguous_driver_opt_in() {
        assert!(config_follows_numlock(
            "[main]\nsys_numlock_enables_numpad = 1\n"
        ));
        for config in [
            "[other]\nsys_numlock_enables_numpad=1",
            "[main]\nsys_numlock_enables_numpad=0",
            "[main]\nsys_numlock_enables_numpad=1\nsys_numlock_enables_numpad=0",
        ] {
            assert!(!config_follows_numlock(config));
        }
    }
}
