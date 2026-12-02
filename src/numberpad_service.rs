//! Read-only observations of loaded NumberPad user-service instances.

use std::io;
use zbus::zvariant::OwnedObjectPath;

type UnitRow = (
    String,
    String,
    String,
    String,
    String,
    String,
    OwnedObjectPath,
    u32,
    String,
    OwnedObjectPath,
);

/// A loaded NumberPad user-service instance, not evidence of driver installation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServiceObservation {
    /// The instantiated systemd unit name.
    pub unit: String,
    /// The active state reported by systemd, preserved verbatim.
    pub active_state: String,
    /// The unit-specific substate reported by systemd, preserved verbatim.
    pub sub_state: String,
}

fn observe_with(
    query: impl FnOnce() -> io::Result<Vec<UnitRow>>,
) -> io::Result<Vec<ServiceObservation>> {
    let mut observations: Vec<_> = query()?
        .into_iter()
        .filter(|row| {
            row.0
                .strip_prefix("asus_numberpad_driver@")
                .and_then(|instance| instance.strip_suffix(".service"))
                .is_some_and(|instance| !instance.is_empty())
        })
        .map(|row| ServiceObservation {
            unit: row.0,
            active_state: row.3,
            sub_state: row.4,
        })
        .collect();
    observations.sort_by(|left, right| {
        (&left.unit, &left.active_state, &left.sub_state).cmp(&(
            &right.unit,
            &right.active_state,
            &right.sub_state,
        ))
    });
    Ok(observations)
}

const UNIT_PATTERN: &str = "asus_numberpad_driver@*.service";
const METHOD_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(2);

/// Observe loaded NumberPad instances through the session bus only.
///
/// An empty result means no matching loaded instance, not an uninstalled driver.
/// D-Bus errors are returned rather than interpreted as absence. Method calls
/// have a two-second timeout; this is not an overall connection-time deadline.
/// No units are loaded, activated, or modified.
pub fn observe() -> io::Result<Vec<ServiceObservation>> {
    let connection = zbus::blocking::connection::Builder::session()
        .map_err(dbus_error)?
        .method_timeout(METHOD_TIMEOUT)
        .build()
        .map_err(dbus_error)?;
    observe_connection(&connection)
}

fn observe_connection(
    connection: &zbus::blocking::Connection,
) -> io::Result<Vec<ServiceObservation>> {
    observe_with(|| {
        let proxy = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy<'_>>::new(connection)
            .destination("org.freedesktop.systemd1")
            .map_err(dbus_error)?
            .path("/org/freedesktop/systemd1")
            .map_err(dbus_error)?
            .interface("org.freedesktop.systemd1.Manager")
            .map_err(dbus_error)?
            .cache_properties(zbus::proxy::CacheProperties::No)
            .build()
            .map_err(dbus_error)?;
        proxy
            .call(
                "ListUnitsByPatterns",
                &(Vec::<&str>::new(), vec![UNIT_PATTERN]),
            )
            .map_err(dbus_error)
    })
}

fn dbus_error(error: zbus::Error) -> io::Error {
    io::Error::other(error)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Manager;

    #[zbus::interface(name = "org.freedesktop.systemd1.Manager")]
    impl Manager {
        fn list_units_by_patterns(
            &self,
            states: Vec<String>,
            patterns: Vec<String>,
        ) -> Vec<UnitRow> {
            assert!(states.is_empty());
            assert_eq!(patterns, [UNIT_PATTERN]);
            vec![
                row("asus_numberpad_driver@fixture.service"),
                row("unrelated.service"),
            ]
        }
    }

    struct PrivateBus(std::process::Child);

    impl Drop for PrivateBus {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }

    #[test]
    fn queries_only_the_expected_manager_method_on_a_private_bus() {
        use std::io::BufRead;
        let child = std::process::Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--print-address=1"])
            .stdout(std::process::Stdio::piped())
            .spawn()
            .expect("start private dbus-daemon");
        let mut bus = PrivateBus(child);
        let mut address = String::new();
        std::io::BufReader::new(bus.0.stdout.take().unwrap())
            .read_line(&mut address)
            .unwrap();
        let address = address.trim();
        let _service = zbus::blocking::connection::Builder::address(address)
            .unwrap()
            .name("org.freedesktop.systemd1")
            .unwrap()
            .serve_at("/org/freedesktop/systemd1", Manager)
            .unwrap()
            .build()
            .unwrap();
        let connection = zbus::blocking::connection::Builder::address(address)
            .unwrap()
            .method_timeout(METHOD_TIMEOUT)
            .build()
            .unwrap();
        assert_eq!(connection.method_timeout(), Some(METHOD_TIMEOUT));
        assert_eq!(
            observe_connection(&connection).unwrap(),
            vec![ServiceObservation {
                unit: "asus_numberpad_driver@fixture.service".into(),
                active_state: "active".into(),
                sub_state: "running".into(),
            }]
        );
    }

    struct FailingManager {
        delay: std::time::Duration,
        calls: std::sync::Arc<std::sync::atomic::AtomicUsize>,
    }

    #[zbus::interface(name = "org.freedesktop.systemd1.Manager")]
    impl FailingManager {
        fn list_units_by_patterns(
            &self,
            states: Vec<String>,
            patterns: Vec<String>,
        ) -> zbus::fdo::Result<Vec<UnitRow>> {
            assert!(states.is_empty());
            assert_eq!(patterns, [UNIT_PATTERN]);
            self.calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            std::thread::sleep(self.delay);
            Err(zbus::fdo::Error::AccessDenied("fixture denial".into()))
        }
    }

    fn private_manager_error(delay: std::time::Duration) -> (io::Error, std::time::Duration) {
        use std::io::BufRead;
        let child = std::process::Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--print-address=1"])
            .stdout(std::process::Stdio::piped())
            .spawn()
            .expect("start private dbus-daemon");
        let mut bus = PrivateBus(child);
        let mut address = String::new();
        std::io::BufReader::new(bus.0.stdout.take().unwrap())
            .read_line(&mut address)
            .unwrap();
        let calls = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let _service = zbus::blocking::connection::Builder::address(address.trim())
            .unwrap()
            .name("org.freedesktop.systemd1")
            .unwrap()
            .serve_at(
                "/org/freedesktop/systemd1",
                FailingManager {
                    delay,
                    calls: calls.clone(),
                },
            )
            .unwrap()
            .build()
            .unwrap();
        let connection = zbus::blocking::connection::Builder::address(address.trim())
            .unwrap()
            .method_timeout(std::time::Duration::from_millis(100))
            .build()
            .unwrap();
        let started = std::time::Instant::now();
        let error =
            observe_connection(&connection).expect_err("manager failure must not become absence");
        let elapsed = started.elapsed();
        assert_eq!(calls.load(std::sync::atomic::Ordering::SeqCst), 1);
        eprintln!("private manager delay={delay:?}: {error:?}; elapsed={elapsed:?}");
        (error, elapsed)
    }

    #[test]
    fn propagates_manager_access_denied_on_a_private_bus() {
        let (error, _) = private_manager_error(std::time::Duration::ZERO);
        let dbus = error
            .get_ref()
            .unwrap()
            .downcast_ref::<zbus::Error>()
            .unwrap();
        assert!(
            matches!(dbus, zbus::Error::MethodError(name, detail, _)
            if name.as_str() == "org.freedesktop.DBus.Error.AccessDenied"
                && detail.as_deref() == Some("fixture denial")),
            "{dbus:?}"
        );
    }

    #[test]
    fn stalled_manager_reply_times_out_on_a_private_bus() {
        let (error, elapsed) = private_manager_error(std::time::Duration::from_millis(800));
        let dbus = error
            .get_ref()
            .unwrap()
            .downcast_ref::<zbus::Error>()
            .unwrap();
        assert!(
            matches!(dbus, zbus::Error::InputOutput(source)
            if source.kind() == io::ErrorKind::TimedOut),
            "{dbus:?}"
        );
        assert!(
            elapsed < std::time::Duration::from_millis(700),
            "must return before the delayed denial: {elapsed:?}"
        );
    }

    fn row(name: &str) -> UnitRow {
        (
            name.into(),
            "description".into(),
            "loaded".into(),
            "active".into(),
            "running".into(),
            String::new(),
            OwnedObjectPath::try_from("/unit").unwrap(),
            0,
            String::new(),
            OwnedObjectPath::try_from("/").unwrap(),
        )
    }

    #[test]
    fn filters_exact_nonempty_instances_and_sorts_without_losing_states() {
        let mut inactive = row("asus_numberpad_driver@a.service");
        inactive.3 = "inactive".into();
        inactive.4 = "dead".into();
        let observed = observe_with(|| {
            Ok(vec![
                row("asus_numberpad_driver@z.service"),
                inactive,
                row("asus_numberpad_driver@.service"),
                row("other_asus_numberpad_driver@a.service"),
                row("asus_numberpad_driver@a.service.extra"),
                row("asus_numberpad_driver.service"),
            ])
        })
        .unwrap();
        assert_eq!(
            observed,
            vec![
                ServiceObservation {
                    unit: "asus_numberpad_driver@a.service".into(),
                    active_state: "inactive".into(),
                    sub_state: "dead".into()
                },
                ServiceObservation {
                    unit: "asus_numberpad_driver@z.service".into(),
                    active_state: "active".into(),
                    sub_state: "running".into()
                },
            ]
        );
    }

    #[test]
    fn absence_is_empty_and_query_errors_are_not_absence() {
        assert!(observe_with(|| Ok(Vec::new())).unwrap().is_empty());
        assert_eq!(
            observe_with(|| Err(io::Error::new(io::ErrorKind::PermissionDenied, "denied")))
                .unwrap_err()
                .kind(),
            io::ErrorKind::PermissionDenied
        );
    }
}
