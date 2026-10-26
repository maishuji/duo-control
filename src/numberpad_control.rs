//! Typed, no-autostart client for the selected NumberPad control endpoint.

use std::io;
use std::time::Duration;
use zbus::blocking::{Connection, Proxy};

pub const SERVICE: &str = "io.github.duo_control.NumberPad";
pub const OBJECT: &str = "/io/github/duo_control/NumberPad";
pub const INTERFACE: &str = "io.github.duo_control.NumberPad1";
pub const METHOD_TIMEOUT: Duration = Duration::from_secs(2);

type WireSnapshot = (u32, String, String, bool, u64, String);
type WireResult = (String, String, WireSnapshot);

/// Read-only endpoint snapshot; state is driver bookkeeping, not hardware readback.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EndpointSnapshot {
    /// Protocol version.
    pub version: u32,
    /// Runtime lifetime identity.
    pub instance: String,
    /// Driver bookkeeping state.
    pub state: String,
    /// Whether a request is currently reserved.
    pub busy: bool,
    /// Compare-and-set generation.
    pub generation: u64,
    /// Uncertainty/error detail, if any.
    pub error: String,
}

impl TryFrom<WireSnapshot> for EndpointSnapshot {
    type Error = io::Error;

    fn try_from(value: WireSnapshot) -> Result<Self, Self::Error> {
        if value.0 != 1 || value.1.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "unsupported or unbound NumberPad endpoint snapshot",
            ));
        }
        Ok(Self {
            version: value.0,
            instance: value.1,
            state: value.2,
            busy: value.3,
            generation: value.4,
            error: value.5,
        })
    }
}

/// Result of an explicit desired-state request.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RequestResult {
    /// Typed disposition such as `applied-unverified`, `conflict`, or `uncertain`.
    pub outcome: String,
    /// Human-readable bounded reason from the owner.
    pub reason: String,
    /// Snapshot captured at the decision point.
    pub snapshot: EndpointSnapshot,
}

impl TryFrom<WireResult> for RequestResult {
    type Error = io::Error;

    fn try_from(value: WireResult) -> Result<Self, Self::Error> {
        let (outcome, reason, wire_snapshot) = value;
        Ok(Self {
            outcome,
            reason,
            snapshot: EndpointSnapshot::try_from(wire_snapshot)?,
        })
    }
}

/// Connect to the endpoint without allowing a client call to auto-start it.
pub fn connect() -> io::Result<Connection> {
    zbus::blocking::connection::Builder::session()
        .map_err(dbus_error)?
        .method_timeout(METHOD_TIMEOUT)
        .build()
        .map_err(dbus_error)
}

/// Read one snapshot from the already-running selected owner.
pub fn snapshot(connection: &Connection) -> io::Result<EndpointSnapshot> {
    let proxy = proxy(connection)?;
    proxy
        .call_with_flags::<_, _, WireSnapshot>(
            "GetSnapshot",
            zbus::proxy::MethodFlags::NoAutoStart.into(),
            &(),
        )
        .map_err(dbus_error)
        .and_then(|reply| {
            reply.ok_or_else(|| {
                io::Error::new(io::ErrorKind::UnexpectedEof, "missing endpoint reply")
            })
        })
        .and_then(EndpointSnapshot::try_from)
}

/// Submit one explicit desired-state request without allowing service auto-start.
pub fn set_enabled(
    connection: &Connection,
    enabled: bool,
    instance: &str,
    generation: u64,
) -> io::Result<RequestResult> {
    let proxy = proxy(connection)?;
    proxy
        .call_with_flags::<_, _, WireResult>(
            "SetEnabled",
            zbus::proxy::MethodFlags::NoAutoStart.into(),
            &(enabled, instance, generation),
        )
        .map_err(dbus_error)
        .and_then(|reply| {
            reply.ok_or_else(|| {
                io::Error::new(io::ErrorKind::UnexpectedEof, "missing endpoint reply")
            })
        })
        .and_then(RequestResult::try_from)
}

fn proxy<'a>(connection: &'a Connection) -> io::Result<Proxy<'a>> {
    Proxy::new(connection, SERVICE, OBJECT, INTERFACE).map_err(dbus_error)
}

fn dbus_error(error: zbus::Error) -> io::Error {
    io::Error::other(error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_unknown_protocol_or_empty_instance() {
        for wire in [
            (2, "instance".into(), "Disabled".into(), false, 0, "".into()),
            (1, String::new(), "Disabled".into(), false, 0, String::new()),
        ] {
            assert!(EndpointSnapshot::try_from(wire).is_err());
        }
    }

    #[test]
    fn preserves_typed_snapshot_fields() {
        let snapshot = EndpointSnapshot::try_from((
            1,
            "lifetime".into(),
            "Unknown".into(),
            true,
            7,
            "uncertain".into(),
        ))
        .unwrap();
        assert_eq!(snapshot.instance, "lifetime");
        assert!(snapshot.busy);
        assert_eq!(snapshot.generation, 7);
        assert_eq!(snapshot.error, "uncertain");
    }

    #[test]
    fn preserves_typed_request_result_and_decision_snapshot() {
        let result = RequestResult::try_from((
            "conflict".into(),
            "refresh required".into(),
            (1, "old".into(), "Disabled".into(), false, 4, "".into()),
        ))
        .unwrap();
        assert_eq!(result.outcome, "conflict");
        assert_eq!(result.snapshot.generation, 4);
        assert_eq!(result.reason, "refresh required");
    }
}
