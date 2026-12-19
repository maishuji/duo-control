//! NumberPad backend selection. An observation never authorizes switching backends.
#[cfg(all(target_os = "linux", feature = "experimental-numberpad-writes"))]
use super::numberpad_x11;
use duo_control::numberpad_control;
use std::io;

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum PadBackend {
    Service,
    SystemNumLock,
}

pub(super) struct NumberPadView {
    pub(super) backend: PadBackend,
    pub(super) enabled: Option<bool>,
    pub(super) detail: String,
}

#[cfg(any(test, feature = "experimental-numberpad-writes"))]
pub(super) fn numberpad_button_label(enabled: Option<bool>) -> &'static str {
    match enabled {
        Some(true) => "Turn off",
        Some(false) => "Turn on",
        None => "Unavailable",
    }
}

pub(super) fn request_numberpad_mode(
    request: Option<(PadBackend, bool)>,
) -> io::Result<NumberPadView> {
    #[cfg(not(feature = "experimental-numberpad-writes"))]
    if request.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "NumberPad control is disabled in this build.",
        ));
    }
    let connection = numberpad_control::connect()?;
    #[cfg(all(target_os = "linux", feature = "experimental-numberpad-writes"))]
    {
        let bus = zbus::blocking::fdo::DBusProxy::new(&connection).map_err(io::Error::other)?;
        let name =
            zbus::names::BusName::try_from(numberpad_control::SERVICE).map_err(io::Error::other)?;
        if !bus.name_has_owner(name).map_err(io::Error::other)? {
            let desired = match request {
                Some((PadBackend::Service, _)) => {
                    return Err(io::Error::other(
                        "NumberPad service changed. Refresh before retrying.",
                    ));
                }
                Some((PadBackend::SystemNumLock, enabled)) => Some(enabled),
                None => None,
            };
            if let Some(target) = desired
                && numberpad_x11::driver_mode(None) != Some(!target)
            {
                return Err(io::Error::other(
                    "NumberPad mode changed. Refresh before retrying.",
                ));
            }
            let numlock = numberpad_x11::legacy_numlock(desired)?;
            let enabled = numberpad_x11::driver_mode(desired);
            if desired.is_some() && enabled != Some(numlock) {
                return Err(io::Error::other(
                    "System Num Lock changed but the NumberPad did not confirm the requested mode. Check both before retrying.",
                ));
            }
            let detail = match enabled {
                None => "The driver did not report a mode. Refresh to check again.",
                Some(mode) if mode != numlock => {
                    "The driver has not followed X11 Num Lock. If this persists, toggle the pad manually once, then Refresh."
                }
                Some(_) => {
                    "The light may stay off until you touch the pad. This control also changes system Num Lock."
                }
            };
            return Ok(NumberPadView {
                backend: PadBackend::SystemNumLock,
                enabled,
                detail: detail.into(),
            });
        }
    }
    let snapshot = numberpad_control::snapshot(&connection)?;
    let state = |state: &str, busy| match (state, busy) {
        ("Enabled", false) => Some(true),
        ("Disabled", false) => Some(false),
        _ => None,
    };
    let enabled = state(&snapshot.state, snapshot.busy);
    #[cfg(feature = "experimental-numberpad-writes")]
    if let Some((backend, desired)) = request {
        if backend != PadBackend::Service || enabled != Some(!desired) {
            return Err(io::Error::other(
                "NumberPad backend or mode changed. Refresh before retrying.",
            ));
        }
        let result = numberpad_control::set_enabled(
            &connection,
            desired,
            &snapshot.instance,
            snapshot.generation,
        )?;
        return Ok(NumberPadView {
            backend: PadBackend::Service,
            enabled: state(&result.snapshot.state, result.snapshot.busy),
            detail: format!("{} — {}", result.outcome, result.reason),
        });
    }
    Ok(NumberPadView {
        backend: PadBackend::Service,
        enabled,
        detail: if enabled.is_some() {
            "Mode reported by the NumberPad driver.".into()
        } else {
            "The driver is busy or did not report a known mode. Refresh to check again.".into()
        },
    })
}

#[test]
fn numberpad_button_names_the_action_not_the_current_mode() {
    assert_eq!(numberpad_button_label(Some(false)), "Turn on");
    assert_eq!(numberpad_button_label(Some(true)), "Turn off");
    assert_eq!(numberpad_button_label(None), "Unavailable");
}
