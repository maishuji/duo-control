use super::{DisplayOutput, DisplayRestorePoint, plan_display_disable, run_kscreen_program};
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fmt;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

/// Version of the internal parent/watchdog line protocol.
///
/// Version 1 uses strict ASCII key/value frames beginning with `DUO_WATCHDOG`.
/// The protocol types are intentionally independent from the current process
/// orchestration so callers can migrate the handshake separately.
pub const WATCHDOG_PROTOCOL_VERSION: u8 = 1;

/// Maximum encoded watchdog frame size in bytes, including a line terminator.
///
/// The small bound keeps pipe reads and parser allocation predictable. Version
/// 1 frames emitted by this module always fit within this 256-byte limit.
pub const WATCHDOG_MAX_FRAME_BYTES: usize = 256;

const WATCHDOG_FRAME_PREFIX: &str = "DUO_WATCHDOG";
const WATCHDOG_MAX_TOKEN_BYTES: usize = 64;
const KSCREEN_COMMAND_TIMEOUT: Duration = Duration::from_secs(5);
const PARENT_SCHEDULING_MARGIN: Duration = Duration::from_secs(2);
const READY_MAX_KSCREEN_CALLS: u32 = 1;
const ARMED_MAX_KSCREEN_CALLS: u32 = 1;
// Disable, readback, recovery readback, restore command, and restore verification.
const DISABLE_OR_RECOVERY_MAX_KSCREEN_CALLS: u32 = 5;
// Restore-time readback, restore command, and restore verification.
const RESTORE_MAX_KSCREEN_CALLS: u32 = 3;

#[derive(Clone, Copy)]
struct ParentPhaseBudgets {
    ready_preflight: Duration,
    final_preflight: Duration,
    disable_or_recovery: Duration,
    restore_overhead: Duration,
    post_terminal_exit: Duration,
}

impl ParentPhaseBudgets {
    fn worker_bounds() -> Self {
        Self::from_command_timeout(KSCREEN_COMMAND_TIMEOUT, PARENT_SCHEDULING_MARGIN)
    }

    fn from_command_timeout(command_timeout: Duration, scheduling_margin: Duration) -> Self {
        let phase = |maximum_calls: u32| {
            command_timeout
                .saturating_mul(maximum_calls)
                .saturating_add(scheduling_margin)
        };
        Self {
            ready_preflight: phase(READY_MAX_KSCREEN_CALLS),
            final_preflight: phase(ARMED_MAX_KSCREEN_CALLS),
            disable_or_recovery: phase(DISABLE_OR_RECOVERY_MAX_KSCREEN_CALLS),
            restore_overhead: phase(RESTORE_MAX_KSCREEN_CALLS),
            post_terminal_exit: scheduling_margin,
        }
    }

    fn terminal(self, delay: Duration) -> Duration {
        delay.saturating_add(self.restore_overhead)
    }
}

/// A validated nonce that correlates one parent with one watchdog process.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct WatchdogNonce(String);

impl WatchdogNonce {
    /// Validate and create a protocol nonce.
    ///
    /// Nonces are 1 to 64 ASCII letters, digits, underscores, or hyphens.
    pub fn new(value: impl Into<String>) -> Result<Self, WatchdogProtocolError> {
        let value = value.into();
        validate_protocol_token("nonce", &value)?;
        Ok(Self(value))
    }

    /// Return the nonce as its wire representation.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// A validated machine-readable code carried by an `ERROR` event.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct WatchdogErrorCode(String);

impl WatchdogErrorCode {
    /// Validate and create an error code.
    ///
    /// Codes use the same bounded ASCII token grammar as nonces.
    pub fn new(value: impl Into<String>) -> Result<Self, WatchdogProtocolError> {
        let value = value.into();
        validate_protocol_token("code", &value)?;
        Ok(Self(value))
    }

    /// Return the code as its wire representation.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Stage at which a watchdog was cancelled or encountered an error.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WatchdogPhase {
    /// The worker is validating its restore point before becoming ready.
    Preflight,
    /// The worker accepted the parent's arm command.
    Armed,
    /// The worker is waiting to observe the requested display mutation.
    WaitingForDisable,
    /// The worker is attempting or verifying recovery.
    Restoring,
}

impl WatchdogPhase {
    fn as_wire(self) -> &'static str {
        match self {
            Self::Preflight => "preflight",
            Self::Armed => "armed",
            Self::WaitingForDisable => "waiting-for-disable",
            Self::Restoring => "restoring",
        }
    }

    fn from_wire(value: &str) -> Result<Self, WatchdogProtocolError> {
        match value {
            "preflight" => Ok(Self::Preflight),
            "armed" => Ok(Self::Armed),
            "waiting-for-disable" => Ok(Self::WaitingForDisable),
            "restoring" => Ok(Self::Restoring),
            _ => Err(invalid_field("phase", value)),
        }
    }
}

/// Last known state of the requested display mutation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WatchdogMutation {
    /// No display mutation was observed or attempted.
    NotStarted,
    /// The target display was confirmed disabled.
    Disabled,
    /// The mutation may have occurred but was not confirmed.
    Uncertain,
}

impl WatchdogMutation {
    fn as_wire(self) -> &'static str {
        match self {
            Self::NotStarted => "not-started",
            Self::Disabled => "disabled",
            Self::Uncertain => "uncertain",
        }
    }

    fn from_wire(value: &str) -> Result<Self, WatchdogProtocolError> {
        match value {
            "not-started" => Ok(Self::NotStarted),
            "disabled" => Ok(Self::Disabled),
            "uncertain" => Ok(Self::Uncertain),
            _ => Err(invalid_field("mutation", value)),
        }
    }
}

/// Last known state of watchdog recovery.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WatchdogRecovery {
    /// Recovery was unnecessary because mutation did not start.
    NotNeeded,
    /// Recovery is still pending.
    Pending,
    /// The original display state was confirmed restored.
    Restored,
    /// Recovery failed or could not be confirmed.
    Failed,
}

impl WatchdogRecovery {
    fn as_wire(self) -> &'static str {
        match self {
            Self::NotNeeded => "not-needed",
            Self::Pending => "pending",
            Self::Restored => "restored",
            Self::Failed => "failed",
        }
    }

    fn from_wire(value: &str) -> Result<Self, WatchdogProtocolError> {
        match value {
            "not-needed" => Ok(Self::NotNeeded),
            "pending" => Ok(Self::Pending),
            "restored" => Ok(Self::Restored),
            "failed" => Ok(Self::Failed),
            _ => Err(invalid_field("recovery", value)),
        }
    }
}

/// A typed command sent from the parent process to its watchdog.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum WatchdogCommand {
    /// Authorize the ready watchdog to observe and recover one mutation.
    Arm {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
    },
}

impl WatchdogCommand {
    /// Encode this command as one newline-terminated version 1 frame.
    pub fn to_frame(&self) -> String {
        match self {
            Self::Arm { nonce } => format!(
                "{WATCHDOG_FRAME_PREFIX} version={WATCHDOG_PROTOCOL_VERSION} kind=ARM nonce={}\n",
                nonce.as_str()
            ),
        }
    }

    /// Parse one bounded command frame without checking its nonce.
    pub fn parse(frame: &str) -> Result<Self, WatchdogProtocolError> {
        let frame = ParsedWatchdogFrame::parse(frame)?;
        match frame.kind.as_str() {
            "ARM" => {
                frame.reject_unexpected(&["version", "kind", "nonce"])?;
                Ok(Self::Arm {
                    nonce: frame.nonce()?,
                })
            }
            message => Err(WatchdogProtocolError::UnknownMessage(message.to_owned())),
        }
    }

    /// Parse one command frame and require it to carry `expected_nonce`.
    pub fn parse_for_nonce(
        frame: &str,
        expected_nonce: &WatchdogNonce,
    ) -> Result<Self, WatchdogProtocolError> {
        let command = Self::parse(frame)?;
        if command.nonce() != expected_nonce {
            return Err(WatchdogProtocolError::NonceMismatch);
        }
        Ok(command)
    }

    /// Return the nonce carried by this command.
    pub fn nonce(&self) -> &WatchdogNonce {
        match self {
            Self::Arm { nonce } => nonce,
        }
    }
}

/// A typed event sent from a watchdog process to its parent.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum WatchdogEvent {
    /// Preflight succeeded and the worker can accept `ARM`.
    Ready {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
    },
    /// The worker accepted `ARM` and is waiting for mutation.
    Armed {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
    },
    /// The worker confirmed that the target display was disabled.
    Disabled {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
    },
    /// The worker confirmed restoration of the original display state.
    Restored {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
    },
    /// Work stopped safely before completion.
    Cancelled {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
        /// Stage at which cancellation occurred.
        phase: WatchdogPhase,
        /// Last known mutation state.
        mutation: WatchdogMutation,
        /// Last known recovery state.
        recovery: WatchdogRecovery,
    },
    /// Work failed, with explicit mutation and recovery status.
    Error {
        /// Nonce established for this watchdog exchange.
        nonce: WatchdogNonce,
        /// Stage at which the error occurred.
        phase: WatchdogPhase,
        /// Last known mutation state.
        mutation: WatchdogMutation,
        /// Last known recovery state.
        recovery: WatchdogRecovery,
        /// Stable machine-readable failure code.
        code: WatchdogErrorCode,
    },
}

impl WatchdogEvent {
    /// Encode this event as one newline-terminated version 1 frame.
    pub fn to_frame(&self) -> String {
        match self {
            Self::Ready { nonce } => event_frame("READY", nonce, ""),
            Self::Armed { nonce } => event_frame("ARMED", nonce, ""),
            Self::Disabled { nonce } => event_frame("DISABLED", nonce, " mutation=disabled"),
            Self::Restored { nonce } => event_frame("RESTORED", nonce, " recovery=restored"),
            Self::Cancelled {
                nonce,
                phase,
                mutation,
                recovery,
            } => event_frame(
                "CANCELLED",
                nonce,
                &format!(
                    " phase={} mutation={} recovery={}",
                    phase.as_wire(),
                    mutation.as_wire(),
                    recovery.as_wire()
                ),
            ),
            Self::Error {
                nonce,
                phase,
                mutation,
                recovery,
                code,
            } => event_frame(
                "ERROR",
                nonce,
                &format!(
                    " phase={} mutation={} recovery={} code={}",
                    phase.as_wire(),
                    mutation.as_wire(),
                    recovery.as_wire(),
                    code.as_str()
                ),
            ),
        }
    }

    /// Parse one bounded event frame without checking its nonce.
    pub fn parse(frame: &str) -> Result<Self, WatchdogProtocolError> {
        let frame = ParsedWatchdogFrame::parse(frame)?;
        match frame.kind.as_str() {
            "READY" => {
                frame.reject_unexpected(&["version", "kind", "nonce"])?;
                Ok(Self::Ready {
                    nonce: frame.nonce()?,
                })
            }
            "ARMED" => {
                frame.reject_unexpected(&["version", "kind", "nonce"])?;
                Ok(Self::Armed {
                    nonce: frame.nonce()?,
                })
            }
            "DISABLED" => {
                frame.reject_unexpected(&["version", "kind", "nonce", "mutation"])?;
                let mutation = WatchdogMutation::from_wire(frame.required("mutation")?)?;
                if mutation != WatchdogMutation::Disabled {
                    return Err(invalid_field("mutation", frame.required("mutation")?));
                }
                Ok(Self::Disabled {
                    nonce: frame.nonce()?,
                })
            }
            "RESTORED" => {
                frame.reject_unexpected(&["version", "kind", "nonce", "recovery"])?;
                let recovery = WatchdogRecovery::from_wire(frame.required("recovery")?)?;
                if recovery != WatchdogRecovery::Restored {
                    return Err(invalid_field("recovery", frame.required("recovery")?));
                }
                Ok(Self::Restored {
                    nonce: frame.nonce()?,
                })
            }
            "CANCELLED" => {
                frame.reject_unexpected(&[
                    "version", "kind", "nonce", "phase", "mutation", "recovery",
                ])?;
                Ok(Self::Cancelled {
                    nonce: frame.nonce()?,
                    phase: WatchdogPhase::from_wire(frame.required("phase")?)?,
                    mutation: WatchdogMutation::from_wire(frame.required("mutation")?)?,
                    recovery: WatchdogRecovery::from_wire(frame.required("recovery")?)?,
                })
            }
            "ERROR" => {
                frame.reject_unexpected(&[
                    "version", "kind", "nonce", "phase", "mutation", "recovery", "code",
                ])?;
                Ok(Self::Error {
                    nonce: frame.nonce()?,
                    phase: WatchdogPhase::from_wire(frame.required("phase")?)?,
                    mutation: WatchdogMutation::from_wire(frame.required("mutation")?)?,
                    recovery: WatchdogRecovery::from_wire(frame.required("recovery")?)?,
                    code: WatchdogErrorCode::new(frame.required("code")?)?,
                })
            }
            message => Err(WatchdogProtocolError::UnknownMessage(message.to_owned())),
        }
    }

    /// Parse one event frame and require it to carry `expected_nonce`.
    pub fn parse_for_nonce(
        frame: &str,
        expected_nonce: &WatchdogNonce,
    ) -> Result<Self, WatchdogProtocolError> {
        let event = Self::parse(frame)?;
        if event.nonce() != expected_nonce {
            return Err(WatchdogProtocolError::NonceMismatch);
        }
        Ok(event)
    }

    /// Return the nonce carried by this event.
    pub fn nonce(&self) -> &WatchdogNonce {
        match self {
            Self::Ready { nonce }
            | Self::Armed { nonce }
            | Self::Disabled { nonce }
            | Self::Restored { nonce }
            | Self::Cancelled { nonce, .. }
            | Self::Error { nonce, .. } => nonce,
        }
    }
}

/// Failure returned while validating or parsing a watchdog protocol frame.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum WatchdogProtocolError {
    /// The input exceeded [`WATCHDOG_MAX_FRAME_BYTES`].
    FrameTooLong {
        /// Actual input size in bytes.
        actual: usize,
    },
    /// The input contained an embedded line ending.
    NotSingleLine,
    /// Version 1 permits only ASCII frames.
    NonAscii,
    /// The frame did not follow the version 1 token grammar.
    MalformedFrame,
    /// A required field was absent.
    MissingField(&'static str),
    /// A field occurred more than once.
    DuplicateField(String),
    /// A field is not defined by protocol version 1.
    UnknownField(String),
    /// A known field is not valid for this message kind.
    UnexpectedField(String),
    /// The frame used a protocol version this implementation does not support.
    UnsupportedVersion(u16),
    /// The message kind is not valid for the requested command or event parser.
    UnknownMessage(String),
    /// A field value did not match its bounded typed grammar.
    InvalidField {
        /// Field with the invalid value.
        field: &'static str,
        /// Rejected wire value.
        value: String,
    },
    /// A validated frame did not carry the expected nonce.
    NonceMismatch,
}

impl fmt::Display for WatchdogProtocolError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::FrameTooLong { actual } => write!(
                formatter,
                "watchdog frame is {actual} bytes; maximum is {WATCHDOG_MAX_FRAME_BYTES}"
            ),
            Self::NotSingleLine => formatter.write_str("watchdog frame must contain one line"),
            Self::NonAscii => formatter.write_str("watchdog frame must contain only ASCII"),
            Self::MalformedFrame => formatter.write_str("malformed watchdog frame"),
            Self::MissingField(field) => write!(formatter, "missing watchdog field {field}"),
            Self::DuplicateField(field) => write!(formatter, "duplicate watchdog field {field}"),
            Self::UnknownField(field) => write!(formatter, "unknown watchdog field {field}"),
            Self::UnexpectedField(field) => {
                write!(formatter, "unexpected watchdog field {field}")
            }
            Self::UnsupportedVersion(version) => {
                write!(formatter, "unsupported watchdog protocol version {version}")
            }
            Self::UnknownMessage(message) => {
                write!(formatter, "unknown watchdog message {message}")
            }
            Self::InvalidField { field, value } => {
                write!(formatter, "invalid watchdog {field} value {value:?}")
            }
            Self::NonceMismatch => formatter.write_str("watchdog nonce did not match"),
        }
    }
}

impl std::error::Error for WatchdogProtocolError {}

fn event_frame(kind: &str, nonce: &WatchdogNonce, status_fields: &str) -> String {
    format!(
        "{WATCHDOG_FRAME_PREFIX} version={WATCHDOG_PROTOCOL_VERSION} kind={kind} nonce={}{status_fields}\n",
        nonce.as_str()
    )
}

fn validate_protocol_token(field: &'static str, value: &str) -> Result<(), WatchdogProtocolError> {
    if !value.is_empty()
        && value.len() <= WATCHDOG_MAX_TOKEN_BYTES
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
    {
        Ok(())
    } else {
        Err(invalid_field(field, value))
    }
}

fn invalid_field(field: &'static str, value: &str) -> WatchdogProtocolError {
    WatchdogProtocolError::InvalidField {
        field,
        value: value.to_owned(),
    }
}

struct ParsedWatchdogFrame {
    kind: String,
    fields: BTreeMap<String, String>,
}

impl ParsedWatchdogFrame {
    fn parse(frame: &str) -> Result<Self, WatchdogProtocolError> {
        if frame.len() > WATCHDOG_MAX_FRAME_BYTES {
            return Err(WatchdogProtocolError::FrameTooLong {
                actual: frame.len(),
            });
        }
        if !frame.is_ascii() {
            return Err(WatchdogProtocolError::NonAscii);
        }

        let line = frame.strip_suffix('\n').unwrap_or(frame);
        let line = line.strip_suffix('\r').unwrap_or(line);
        if line.contains(['\r', '\n']) {
            return Err(WatchdogProtocolError::NotSingleLine);
        }

        let mut tokens = line.split(' ');
        if tokens.next() != Some(WATCHDOG_FRAME_PREFIX) {
            return Err(WatchdogProtocolError::MalformedFrame);
        }

        let mut fields = BTreeMap::new();
        for token in tokens {
            if token.is_empty() {
                return Err(WatchdogProtocolError::MalformedFrame);
            }
            let (field, value) = token
                .split_once('=')
                .ok_or(WatchdogProtocolError::MalformedFrame)?;
            if field.is_empty() || value.is_empty() || value.contains('=') {
                return Err(WatchdogProtocolError::MalformedFrame);
            }
            if !matches!(
                field,
                "version" | "kind" | "nonce" | "phase" | "mutation" | "recovery" | "code"
            ) {
                return Err(WatchdogProtocolError::UnknownField(field.to_owned()));
            }
            if fields.insert(field.to_owned(), value.to_owned()).is_some() {
                return Err(WatchdogProtocolError::DuplicateField(field.to_owned()));
            }
        }

        let version = fields
            .get("version")
            .ok_or(WatchdogProtocolError::MissingField("version"))?
            .parse::<u16>()
            .map_err(|_| invalid_field("version", &fields["version"]))?;
        if version != u16::from(WATCHDOG_PROTOCOL_VERSION) {
            return Err(WatchdogProtocolError::UnsupportedVersion(version));
        }
        let kind = fields
            .get("kind")
            .ok_or(WatchdogProtocolError::MissingField("kind"))?
            .clone();
        validate_protocol_token("kind", &kind)?;

        Ok(Self { kind, fields })
    }

    fn required(&self, field: &'static str) -> Result<&str, WatchdogProtocolError> {
        self.fields
            .get(field)
            .map(String::as_str)
            .ok_or(WatchdogProtocolError::MissingField(field))
    }

    fn nonce(&self) -> Result<WatchdogNonce, WatchdogProtocolError> {
        WatchdogNonce::new(self.required("nonce")?)
    }

    fn reject_unexpected(&self, allowed: &[&str]) -> Result<(), WatchdogProtocolError> {
        for field in self.fields.keys() {
            if !allowed.contains(&field.as_str()) {
                return Err(WatchdogProtocolError::UnexpectedField(field.clone()));
            }
        }
        Ok(())
    }
}

/// Run one guarded display-disable transaction through a detached worker.
///
/// The worker is the same executable as the parent. It owns all mutation and
/// restoration after the parent sends the versioned `ARM` frame.
pub fn temporarily_disable_output(
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    experimental_display_write: bool,
) -> io::Result<()> {
    if !experimental_display_write {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "experimental display writes require explicit opt-in",
        ));
    }
    let nonce = generate_nonce()?;
    let policy = super::default_helper_policy();
    temporarily_disable_output_using(
        policy.kscreen_doctor(),
        policy.setsid(),
        restore_point,
        delay,
        nonce,
    )
}

fn running_executable() -> io::Result<PathBuf> {
    std::fs::read_link("/proc/self/exe").or_else(|_| std::env::current_exe())
}

fn generate_nonce() -> io::Result<WatchdogNonce> {
    let mut random = std::fs::File::open("/dev/urandom")?;
    generate_nonce_using(&mut random)
}

fn generate_nonce_using(reader: &mut impl Read) -> io::Result<WatchdogNonce> {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut bytes = [0_u8; 16];
    reader.read_exact(&mut bytes)?;
    let mut encoded = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        encoded.push(char::from(HEX[usize::from(byte >> 4)]));
        encoded.push(char::from(HEX[usize::from(byte & 0x0f)]));
    }
    WatchdogNonce::new(encoded).map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))
}

fn validate_request(restore_point: &DisplayRestorePoint, delay: Duration) -> io::Result<()> {
    if delay < Duration::from_millis(1) || delay > Duration::from_secs(60) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "watchdog delay must be between 1 ms and 60 seconds",
        ));
    }
    validate_kscreen_token(&restore_point.name)?;
    validate_kscreen_token(&restore_point.mode_id)
}

fn worker_arguments(
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: &WatchdogNonce,
) -> io::Result<Vec<OsString>> {
    let delay_ms = u64::try_from(delay.as_millis())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "watchdog delay is too large"))?;
    Ok(vec![
        OsString::from("__display-watchdog"),
        OsString::from("--experimental-display-write"),
        OsString::from("--output"),
        OsString::from(&restore_point.name),
        OsString::from("--mode-id"),
        OsString::from(&restore_point.mode_id),
        OsString::from("--x"),
        OsString::from(restore_point.position.x.to_string()),
        OsString::from("--y"),
        OsString::from(restore_point.position.y.to_string()),
        OsString::from("--after-ms"),
        OsString::from(delay_ms.to_string()),
        OsString::from("--nonce"),
        OsString::from(nonce.as_str()),
    ])
}

fn temporarily_disable_output_using(
    kscreen_program: &Path,
    setsid_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: WatchdogNonce,
) -> io::Result<()> {
    let executable = running_executable()?;
    temporarily_disable_output_with_spawner(
        kscreen_program,
        restore_point,
        delay,
        nonce,
        ParentPhaseBudgets::worker_bounds(),
        |arguments| WatchdogChild::spawn_using(setsid_program, &executable, arguments),
    )
}

#[cfg(test)]
fn temporarily_disable_output_with_worker_using(
    kscreen_program: &Path,
    worker_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: WatchdogNonce,
) -> io::Result<()> {
    temporarily_disable_output_with_spawner(
        kscreen_program,
        restore_point,
        delay,
        nonce,
        ParentPhaseBudgets::worker_bounds(),
        |arguments| WatchdogChild::spawn_using(Path::new("setsid"), worker_program, arguments),
    )
}

fn temporarily_disable_output_with_spawner(
    kscreen_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: WatchdogNonce,
    phase_budgets: ParentPhaseBudgets,
    spawn_worker: impl FnOnce(&[OsString]) -> io::Result<WatchdogChild>,
) -> io::Result<()> {
    validate_request(restore_point, delay)?;
    let outputs = super::inventory_displays_using(kscreen_program)?;
    validate_restore_point(&outputs, restore_point, "initial parent preflight")?;

    let arguments = worker_arguments(restore_point, delay, &nonce)?;
    let mut worker = spawn_worker(&arguments)?;
    let ready = worker.receive_event(&nonce, phase_budgets.ready_preflight)?;
    match ready {
        WatchdogEvent::Ready { .. } => {}
        WatchdogEvent::Error { .. } | WatchdogEvent::Cancelled { .. } => {
            return finish_worker_error(worker, ready, phase_budgets.post_terminal_exit);
        }
        event => {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("watchdog sent {:?} before READY", event_kind(&event)),
            ));
        }
    }

    worker.arm(&nonce)?;
    let armed = worker.receive_event(&nonce, phase_budgets.final_preflight)?;
    match armed {
        WatchdogEvent::Armed { .. } => {}
        WatchdogEvent::Error { .. } | WatchdogEvent::Cancelled { .. } => {
            return finish_worker_error(worker, armed, phase_budgets.post_terminal_exit);
        }
        event => {
            return Err(unexpected_worker_event(&event, "ARMED"));
        }
    }
    let disabled = worker.receive_event(&nonce, phase_budgets.disable_or_recovery)?;
    match disabled {
        WatchdogEvent::Disabled { .. } => {}
        WatchdogEvent::Error { .. } | WatchdogEvent::Cancelled { .. } => {
            return finish_worker_error(worker, disabled, phase_budgets.post_terminal_exit);
        }
        event => {
            return Err(unexpected_worker_event(&event, "DISABLED"));
        }
    }
    let terminal = worker.receive_event(&nonce, phase_budgets.terminal(delay))?;
    match terminal {
        WatchdogEvent::Restored { .. } => {
            let status = worker.wait_after_terminal(phase_budgets.post_terminal_exit)?;
            if status.success() {
                Ok(())
            } else {
                Err(io::Error::other(format!(
                    "display watchdog reported RESTORED but exited with {status}"
                )))
            }
        }
        WatchdogEvent::Error { .. } | WatchdogEvent::Cancelled { .. } => {
            finish_worker_error(worker, terminal, phase_budgets.post_terminal_exit)
        }
        event => Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!(
                "watchdog sent {:?} while RESTORED or ERROR was required",
                event_kind(&event)
            ),
        )),
    }
}

fn unexpected_worker_event(event: &WatchdogEvent, expected: &str) -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        format!(
            "watchdog sent {:?} while {expected} was required",
            event_kind(event)
        ),
    )
}

fn finish_worker_error(
    mut worker: WatchdogChild,
    event: WatchdogEvent,
    exit_timeout: Duration,
) -> io::Result<()> {
    let description = format_worker_event(&event);
    match worker.wait_after_terminal(exit_timeout) {
        Ok(status) => Err(io::Error::other(format!(
            "{description}; worker exited with {status}"
        ))),
        Err(error) => Err(io::Error::new(
            error.kind(),
            format!("{description}; {error}"),
        )),
    }
}

fn event_kind(event: &WatchdogEvent) -> &'static str {
    match event {
        WatchdogEvent::Ready { .. } => "READY",
        WatchdogEvent::Armed { .. } => "ARMED",
        WatchdogEvent::Disabled { .. } => "DISABLED",
        WatchdogEvent::Restored { .. } => "RESTORED",
        WatchdogEvent::Cancelled { .. } => "CANCELLED",
        WatchdogEvent::Error { .. } => "ERROR",
    }
}

fn format_worker_event(event: &WatchdogEvent) -> String {
    match event {
        WatchdogEvent::Error {
            phase,
            mutation,
            recovery,
            code,
            ..
        } => format!(
            "display watchdog error: phase={} mutation={} recovery={} code={}",
            phase.as_wire(),
            mutation.as_wire(),
            recovery.as_wire(),
            code.as_str()
        ),
        WatchdogEvent::Cancelled {
            phase,
            mutation,
            recovery,
            ..
        } => format!(
            "display watchdog cancelled: phase={} mutation={} recovery={}",
            phase.as_wire(),
            mutation.as_wire(),
            recovery.as_wire()
        ),
        _ => format!("unexpected watchdog event {}", event_kind(event)),
    }
}

struct WatchdogChild {
    child: Option<Child>,
    input: Option<ChildStdin>,
    events: Receiver<io::Result<String>>,
    cancel_on_drop: bool,
}

impl WatchdogChild {
    #[cfg(test)]
    fn spawn(program: &Path, arguments: &[OsString]) -> io::Result<Self> {
        Self::spawn_using(Path::new("setsid"), program, arguments)
    }

    fn spawn_using(
        setsid_program: &Path,
        program: &Path,
        arguments: &[OsString],
    ) -> io::Result<Self> {
        let mut child = Command::new(setsid_program)
            .arg("--wait")
            .arg(program)
            .args(arguments)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()?;
        let input = child
            .stdin
            .take()
            .ok_or_else(|| io::Error::other("watchdog stdin pipe was not available"))?;
        let output = child
            .stdout
            .take()
            .ok_or_else(|| io::Error::other("watchdog stdout pipe was not available"))?;
        Ok(Self {
            child: Some(child),
            input: Some(input),
            events: spawn_frame_reader(output),
            cancel_on_drop: true,
        })
    }

    fn receive_event(
        &mut self,
        nonce: &WatchdogNonce,
        timeout: Duration,
    ) -> io::Result<WatchdogEvent> {
        let frame = match self.events.recv_timeout(timeout) {
            Ok(result) => result?,
            Err(RecvTimeoutError::Timeout) => {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "watchdog did not send the next protocol frame in time",
                ));
            }
            Err(RecvTimeoutError::Disconnected) => {
                let status = self.child_mut()?.try_wait()?;
                let message = status.map_or_else(
                    || "watchdog protocol stream closed unexpectedly".to_owned(),
                    |status| {
                        format!("watchdog exited before the next protocol frame with {status}")
                    },
                );
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof, message));
            }
        };
        WatchdogEvent::parse_for_nonce(&frame, nonce)
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))
    }

    fn arm(&mut self, nonce: &WatchdogNonce) -> io::Result<()> {
        if let Some(status) = self.child_mut()?.try_wait()? {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                format!("watchdog exited before ARM with {status}"),
            ));
        }
        let command = WatchdogCommand::Arm {
            nonce: nonce.clone(),
        }
        .to_frame();
        let input = self
            .input
            .as_mut()
            .ok_or_else(|| io::Error::new(io::ErrorKind::BrokenPipe, "watchdog stdin is closed"))?;
        input.write_all(command.as_bytes())?;
        self.cancel_on_drop = false;
        input.flush()?;
        self.input.take();
        Ok(())
    }

    fn child_mut(&mut self) -> io::Result<&mut Child> {
        self.child
            .as_mut()
            .ok_or_else(|| io::Error::other("watchdog process was already reaped"))
    }

    fn wait_after_terminal(&mut self, timeout: Duration) -> io::Result<ExitStatus> {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(status) = self.child_mut()?.try_wait()? {
                self.child.take();
                self.cancel_on_drop = false;
                return Ok(status);
            }
            let now = Instant::now();
            if now >= deadline {
                let mut child = self
                    .child
                    .take()
                    .ok_or_else(|| io::Error::other("watchdog process was already reaped"))?;
                match child.kill() {
                    Ok(()) => {
                        child.wait()?;
                    }
                    Err(error) => {
                        if child.try_wait()?.is_none() {
                            self.child = Some(child);
                            return Err(error);
                        }
                    }
                }
                self.cancel_on_drop = false;
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "display watchdog did not exit after its terminal event and was terminated",
                ));
            }
            thread::sleep((deadline - now).min(Duration::from_millis(10)));
        }
    }
}

impl Drop for WatchdogChild {
    fn drop(&mut self) {
        let Some(mut child) = self.child.take() else {
            return;
        };
        if self.cancel_on_drop {
            let _ = child.kill();
            let _ = child.wait();
        } else {
            thread::spawn(move || {
                let _ = child.wait();
            });
        }
    }
}

fn spawn_frame_reader(output: impl Read + Send + 'static) -> Receiver<io::Result<String>> {
    let (sender, receiver) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let mut reader = BufReader::new(output);
        loop {
            let frame = read_bounded_frame(&mut reader);
            let terminal = frame.is_err();
            match frame {
                Ok(Some(frame)) => {
                    if sender.send(Ok(frame)).is_err() {
                        break;
                    }
                }
                Ok(None) => break,
                Err(error) => {
                    let _ = sender.send(Err(error));
                    break;
                }
            }
            if terminal {
                break;
            }
        }
    });
    receiver
}

fn read_bounded_frame(reader: &mut impl BufRead) -> io::Result<Option<String>> {
    let mut bytes = Vec::with_capacity(WATCHDOG_MAX_FRAME_BYTES.min(128));
    let count = reader
        .take((WATCHDOG_MAX_FRAME_BYTES + 1) as u64)
        .read_until(b'\n', &mut bytes)?;
    if count == 0 {
        return Ok(None);
    }
    if bytes.len() > WATCHDOG_MAX_FRAME_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("watchdog frame exceeds {WATCHDOG_MAX_FRAME_BYTES} bytes"),
        ));
    }
    if !bytes.ends_with(b"\n") {
        return Err(io::Error::new(
            io::ErrorKind::UnexpectedEof,
            "watchdog protocol frame was not newline terminated",
        ));
    }
    String::from_utf8(bytes)
        .map(Some)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "watchdog frame was not UTF-8"))
}

#[derive(Debug)]
struct WorkerFailure {
    phase: WatchdogPhase,
    mutation: WatchdogMutation,
    recovery: WatchdogRecovery,
    code: &'static str,
    detail: String,
}

impl WorkerFailure {
    fn new(
        phase: WatchdogPhase,
        mutation: WatchdogMutation,
        recovery: WatchdogRecovery,
        code: &'static str,
        detail: impl Into<String>,
    ) -> Self {
        Self {
            phase,
            mutation,
            recovery,
            code,
            detail: detail.into(),
        }
    }
}

impl fmt::Display for WorkerFailure {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            formatter,
            "{} (phase={}, mutation={}, recovery={}): {}",
            self.code,
            self.phase.as_wire(),
            self.mutation.as_wire(),
            self.recovery.as_wire(),
            self.detail
        )
    }
}

impl std::error::Error for WorkerFailure {}

/// Arguments shared by the hidden CLI and GUI watchdog entry points.
#[derive(clap::Args, Debug)]
pub struct WatchdogWorkerArgs {
    #[arg(long, required = true)]
    experimental_display_write: bool,
    #[arg(long)]
    output: String,
    #[arg(long)]
    mode_id: String,
    #[arg(long, allow_hyphen_values = true)]
    x: i64,
    #[arg(long, allow_hyphen_values = true)]
    y: i64,
    #[arg(long)]
    after_ms: u64,
    #[arg(long)]
    nonce: String,
}

impl WatchdogWorkerArgs {
    /// Execute the hidden restoration protocol; never use this for a GUI action directly.
    pub fn run(self) -> io::Result<()> {
        let nonce = WatchdogNonce::new(self.nonce)
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidInput, error))?;
        let restore_point = DisplayRestorePoint {
            name: self.output,
            mode_id: self.mode_id,
            position: super::DisplayPosition {
                x: self.x,
                y: self.y,
            },
        };
        run_display_watchdog_worker(
            &restore_point,
            Duration::from_millis(self.after_ms),
            nonce,
            self.experimental_display_write,
        )
    }
}

/// Run the hidden internal display worker over stdin/stdout.
///
/// This entry point is public only so the package's executable can dispatch to
/// the library implementation; it is not a user-facing command.
pub fn run_display_watchdog_worker(
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: WatchdogNonce,
    experimental_display_write: bool,
) -> io::Result<()> {
    if !experimental_display_write {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "experimental display writes require explicit opt-in",
        ));
    }
    let stdin = io::stdin();
    let stdout = io::stdout();
    let policy = super::default_helper_policy();
    run_display_watchdog_worker_using(
        policy.kscreen_doctor(),
        restore_point,
        delay,
        nonce,
        &mut stdin.lock(),
        &mut stdout.lock(),
    )
}

fn run_display_watchdog_worker_using(
    kscreen_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: WatchdogNonce,
    command_reader: &mut impl BufRead,
    event_writer: &mut impl Write,
) -> io::Result<()> {
    let mut arm_accepted = false;
    let result = worker_transaction(
        kscreen_program,
        restore_point,
        delay,
        &nonce,
        command_reader,
        event_writer,
        &mut arm_accepted,
    );
    if let Err(failure) = result {
        let code = WatchdogErrorCode::new(failure.code)
            .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))?;
        let report_result = write_event(
            event_writer,
            &WatchdogEvent::Error {
                nonce,
                phase: failure.phase,
                mutation: failure.mutation,
                recovery: failure.recovery,
                code,
            },
        );
        if !arm_accepted || !is_closed_parent_pipe(&report_result) {
            report_result?;
        }
        return Err(io::Error::other(failure));
    }
    Ok(())
}

fn worker_transaction(
    kscreen_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    nonce: &WatchdogNonce,
    command_reader: &mut impl BufRead,
    event_writer: &mut impl Write,
    arm_accepted: &mut bool,
) -> Result<(), WorkerFailure> {
    validate_request(restore_point, delay).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Preflight,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "invalid-request",
            error.to_string(),
        )
    })?;
    let initial_outputs = super::inventory_displays_using(kscreen_program).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Preflight,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "preflight-inventory-failed",
            error.to_string(),
        )
    })?;
    validate_restore_point(&initial_outputs, restore_point, "worker preflight").map_err(
        |error| {
            WorkerFailure::new(
                WatchdogPhase::Preflight,
                WatchdogMutation::NotStarted,
                WatchdogRecovery::NotNeeded,
                "preflight-layout-mismatch",
                error.to_string(),
            )
        },
    )?;
    write_event(
        event_writer,
        &WatchdogEvent::Ready {
            nonce: nonce.clone(),
        },
    )
    .map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Preflight,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "protocol-write-failed",
            error.to_string(),
        )
    })?;

    let command_frame = read_bounded_frame(command_reader)
        .map_err(|error| {
            WorkerFailure::new(
                WatchdogPhase::Preflight,
                WatchdogMutation::NotStarted,
                WatchdogRecovery::NotNeeded,
                "arm-read-failed",
                error.to_string(),
            )
        })?
        .ok_or_else(|| {
            WorkerFailure::new(
                WatchdogPhase::Preflight,
                WatchdogMutation::NotStarted,
                WatchdogRecovery::NotNeeded,
                "arm-early-eof",
                "parent closed the protocol stream before ARM",
            )
        })?;
    WatchdogCommand::parse_for_nonce(&command_frame, nonce).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Preflight,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "arm-protocol-error",
            error.to_string(),
        )
    })?;
    *arm_accepted = true;

    // The detached worker must retain exclusion even if the GUI disappears.
    let _guard = lower_screen_guard().map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Armed,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "display-lock-failed",
            error.to_string(),
        )
    })?;
    let final_preflight = super::inventory_displays_using(kscreen_program).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Armed,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "final-preflight-failed",
            error.to_string(),
        )
    })?;
    if final_preflight != initial_outputs {
        return Err(WorkerFailure::new(
            WatchdogPhase::Armed,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "final-preflight-changed",
            "display layout changed before mutation",
        ));
    }
    write_post_arm_event(
        event_writer,
        &WatchdogEvent::Armed {
            nonce: nonce.clone(),
        },
    )
    .map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Armed,
            WatchdogMutation::NotStarted,
            WatchdogRecovery::NotNeeded,
            "protocol-write-failed",
            error.to_string(),
        )
    })?;

    let disable_argument = OsString::from(format!("output.{}.disable", restore_point.name));
    let disable_result = run_kscreen_program(
        kscreen_program,
        &[disable_argument],
        KSCREEN_COMMAND_TIMEOUT,
    );
    match disable_result {
        Ok(output) if output.status.success() => {}
        Ok(output) => {
            return Err(failure_after_guarded_recovery(
                kscreen_program,
                &initial_outputs,
                restore_point,
                "disable-command-failed",
                format!(
                    "kscreen-doctor exited with {}: {}",
                    output.status,
                    String::from_utf8_lossy(&output.stderr).trim()
                ),
            ));
        }
        Err(error) => {
            return Err(failure_after_guarded_recovery(
                kscreen_program,
                &initial_outputs,
                restore_point,
                "disable-command-failed",
                error.to_string(),
            ));
        }
    }

    let disabled_outputs = match super::inventory_displays_using(kscreen_program) {
        Ok(outputs) => outputs,
        Err(error) => {
            return Err(failure_after_guarded_recovery(
                kscreen_program,
                &initial_outputs,
                restore_point,
                "disable-verification-failed",
                error.to_string(),
            ));
        }
    };
    if let Err(error) = validate_disabled_layout(&initial_outputs, &disabled_outputs, restore_point)
    {
        return Err(failure_after_guarded_recovery(
            kscreen_program,
            &initial_outputs,
            restore_point,
            "disable-verification-failed",
            error.to_string(),
        ));
    }
    let disabled_report_error = write_post_arm_event(
        event_writer,
        &WatchdogEvent::Disabled {
            nonce: nonce.clone(),
        },
    )
    .err();

    thread::sleep(delay);
    if let Err(mut failure) = restore_after_delay(kscreen_program, &initial_outputs, restore_point)
    {
        if let Some(report_error) = disabled_report_error {
            failure.detail = format!(
                "{}; DISABLED reporting also failed: {report_error}",
                failure.detail
            );
        }
        return Err(failure);
    }
    if let Some(error) = disabled_report_error {
        return Err(WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Restored,
            "protocol-write-failed",
            format!("DISABLED reporting failed before successful restoration: {error}"),
        ));
    }
    write_post_arm_event(
        event_writer,
        &WatchdogEvent::Restored {
            nonce: nonce.clone(),
        },
    )
    .map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Restored,
            "protocol-write-failed",
            error.to_string(),
        )
    })
}

fn write_event(writer: &mut impl Write, event: &WatchdogEvent) -> io::Result<()> {
    writer.write_all(event.to_frame().as_bytes())?;
    writer.flush()
}

fn write_post_arm_event(writer: &mut impl Write, event: &WatchdogEvent) -> io::Result<()> {
    let result = write_event(writer, event);
    if is_closed_parent_pipe(&result) {
        Ok(())
    } else {
        result
    }
}

fn is_closed_parent_pipe(result: &io::Result<()>) -> bool {
    matches!(result, Err(error) if error.kind() == io::ErrorKind::BrokenPipe)
}

fn validate_restore_point(
    outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
    context: &str,
) -> io::Result<()> {
    let planned = plan_display_disable(outputs, &restore_point.name).map_err(|error| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("unsafe {context}: {error:?}"),
        )
    })?;
    if planned != *restore_point {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("restore point does not match {context}"),
        ));
    }
    if restore_point.name == "DisplayPort-0" {
        validate_gx650rx_lower_layout(outputs)?;
    }
    Ok(())
}

fn has_screenpad_ratio(output: &DisplayOutput) -> bool {
    output.current_mode.as_ref().is_some_and(|mode| {
        mode.height != 0 && u64::from(mode.width) * 55 == u64::from(mode.height) * 192
    })
}

/// Check the owner-mapped GX650RX panel geometry independently of desktop origin.
pub fn validate_gx650rx_lower_layout(outputs: &[DisplayOutput]) -> io::Result<()> {
    let mut candidates = outputs
        .iter()
        .filter(|o| o.connected && o.enabled && !o.primary && has_screenpad_ratio(o));
    if candidates.next().is_none_or(|o| o.name != "DisplayPort-0") || candidates.next().is_some() {
        return Err(io::Error::other(
            "Expected one active ScreenPad-shaped output on DisplayPort-0.",
        ));
    }
    let mut primaries = outputs
        .iter()
        .filter(|o| o.connected && o.enabled && o.primary);
    let layout_matches = primaries.next().is_some_and(|primary| {
        primary.name == "eDP"
            && primary
                .current_mode
                .as_ref()
                .is_some_and(|mode| mode.width == 3840 && mode.height == 2400)
            && primary.scale == 1.0
            && primary.rotation == 1
            && primary.replication_source == 0
            && outputs
                .iter()
                .find(|o| o.name == "DisplayPort-0")
                .is_some_and(|lower| {
                    lower
                        .current_mode
                        .as_ref()
                        .is_some_and(|mode| mode.width == 3840 && mode.height == 1100)
                        && lower.scale == 1.0
                        && lower.rotation == 1
                        && lower.replication_source == 0
                        && lower.position.x == primary.position.x
                        && primary.position.y.checked_add(2400) == Some(lower.position.y)
                })
    }) && primaries.next().is_none();
    if layout_matches {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Expected the lower panel directly below the primary eDP at native scale and rotation.",
        ))
    }
}

/// Derive the supported ScreenPad position from the current primary panel.
/// The result is independent of the GUI lifetime and does not restore arbitrary layouts.
pub fn lower_screen_power_state(outputs: &[DisplayOutput], session: &str) -> io::Result<bool> {
    lower_screen_power_plan(outputs, session).map(|(enabled, _)| enabled)
}

fn lower_screen_power_plan(
    outputs: &[DisplayOutput],
    session: &str,
) -> io::Result<(bool, super::DisplayPosition)> {
    let primary = unique_output(outputs, "eDP")?;
    let lower = unique_output(outputs, "DisplayPort-0")?;
    let safe = session == "x11"
        && primary.connected
        && primary.enabled
        && primary.primary
        && outputs
            .iter()
            .filter(|o| o.connected && o.enabled && o.primary)
            .count()
            == 1
        && primary.scale == 1.0
        && primary.rotation == 1
        && primary.replication_source == 0
        && primary
            .current_mode
            .as_ref()
            .is_some_and(|m| m.width == 3840 && m.height == 2400)
        && lower.connected
        && !lower.primary
        && lower.scale == 1.0
        && lower.rotation == 1
        && lower.replication_source == 0;
    if !safe {
        return Err(io::Error::other(
            "Lower screen control requires the supported X11 display layout.",
        ));
    }
    let position = super::DisplayPosition {
        x: primary.position.x,
        y: primary
            .position
            .y
            .checked_add(2400)
            .ok_or_else(|| io::Error::other("Invalid display position"))?,
    };
    let invalid = || io::Error::other("Invalid display bounds; check KDE Display Configuration.");
    let right = position.x.checked_add(3840).ok_or_else(invalid)?;
    let bottom = position.y.checked_add(1100).ok_or_else(invalid)?;
    for other in outputs.iter().filter(|o| o.enabled && o.name != lower.name) {
        unique_output(outputs, &other.name)?;
        let mode = other.current_mode.as_ref().ok_or_else(invalid)?;
        if !other.connected
            || other.scale != 1.0
            || other.rotation != 1
            || other.replication_source != 0
            || mode.width == 0
            || mode.height == 0
        {
            return Err(io::Error::other(format!(
                "Cannot verify {} bounds; check scale, rotation and mirroring in KDE Display Configuration.",
                other.name
            )));
        }
        let x_end = other
            .position
            .x
            .checked_add(i64::from(mode.width))
            .ok_or_else(invalid)?;
        let y_end = other
            .position
            .y
            .checked_add(i64::from(mode.height))
            .ok_or_else(invalid)?;
        if other.position.x < right
            && x_end > position.x
            && other.position.y < bottom
            && y_end > position.y
        {
            return Err(io::Error::other(format!(
                "{} overlaps the lower screen; move it in KDE Display Configuration and refresh.",
                other.name
            )));
        }
    }
    if lower.enabled {
        validate_gx650rx_lower_layout(outputs)?;
        if lower.current_mode.as_ref().is_none_or(|m| {
            !m.refresh_rate_hz.is_finite() || (m.refresh_rate_hz - 60.0).abs() >= 0.1
        }) {
            return Err(io::Error::other(
                "Only the native 60 Hz lower-screen mode is supported.",
            ));
        }
    } else if outputs
        .iter()
        .any(|o| o.connected && o.enabled && !o.primary && has_screenpad_ratio(o))
    {
        return Err(io::Error::other(
            "Another active screen matches the lower-panel ratio.",
        ));
    }
    Ok((lower.enabled, position))
}

/// Explicitly enable or disable the owner-confirmed GX650RX lower panel on X11.
/// On uses the native mode and current primary position, not process-local state.
#[cfg(feature = "experimental-display-power")]
pub fn set_lower_screen_power(enabled: bool, session: &str) -> io::Result<()> {
    if std::fs::read_to_string("/sys/class/dmi/id/board_name")?.trim() != "GX650RX" {
        return Err(io::Error::other(
            "Lower screen control is only supported on GX650RX.",
        ));
    }
    let program = super::default_helper_policy().kscreen_doctor();
    set_lower_screen_power_using(enabled, session, program, LOWER_SCREEN_LOCK)
}

const LOWER_SCREEN_LOCK: &[u8] = b"duo-control.lower-screen-power";

pub(super) fn lower_screen_guard() -> io::Result<std::os::unix::net::UnixDatagram> {
    lower_screen_lock(LOWER_SCREEN_LOCK)
}

// Linux releases the abstract address on close, including after a process crash.
fn lower_screen_lock(name: &[u8]) -> io::Result<std::os::unix::net::UnixDatagram> {
    use std::os::linux::net::SocketAddrExt;
    use std::os::unix::net::{SocketAddr, UnixDatagram};

    // Independent fake transactions must not contend with the live desktop or one another.
    #[cfg(test)]
    let test_name = format!(
        "duo.test.{}.{:?}",
        std::process::id(),
        thread::current().id()
    );
    #[cfg(test)]
    let name = if name == LOWER_SCREEN_LOCK {
        test_name.as_bytes()
    } else {
        name
    };
    let address = SocketAddr::from_abstract_name(name)?;
    UnixDatagram::bind_addr(&address).map_err(|error| {
        if error.kind() == io::ErrorKind::AddrInUse {
            io::Error::new(
                io::ErrorKind::WouldBlock,
                "Another lower-screen change is in progress; wait and refresh before retrying.",
            )
        } else {
            io::Error::new(
                error.kind(),
                format!("Cannot lock lower-screen controls: {error}"),
            )
        }
    })
}

#[cfg(any(test, feature = "experimental-display-power"))]
fn set_lower_screen_power_using(
    enabled: bool,
    session: &str,
    program: &Path,
    lock_name: &[u8],
) -> io::Result<()> {
    let _guard = lower_screen_lock(lock_name)?;
    let before = super::inventory_displays_using(program)?;
    let (current, position) = lower_screen_power_plan(&before, session)?;
    if current == enabled {
        return Ok(());
    }
    let arguments = if enabled {
        vec![
            OsString::from("output.DisplayPort-0.mode.3840x1100@60"),
            OsString::from(format!(
                "output.DisplayPort-0.position.{},{}",
                position.x, position.y
            )),
            OsString::from("output.DisplayPort-0.enable"),
        ]
    } else {
        vec![OsString::from("output.DisplayPort-0.disable")]
    };
    let latest = super::inventory_displays_using(program)?;
    if latest.len() != before.len()
        || before
            .iter()
            .any(|o| unique_output(&latest, &o.name).ok() != Some(o))
    {
        return Err(io::Error::other(
            "Display layout changed before the command; nothing was written. Refresh and retry.",
        ));
    }

    let apply = || -> io::Result<()> {
        let result = run_kscreen_program(program, &arguments, KSCREEN_COMMAND_TIMEOUT)?;
        if !result.status.success() {
            return Err(io::Error::other(format!(
                "KScreen returned {}",
                result.status
            )));
        }
        let after = super::inventory_displays_using(program)?;
        if lower_screen_power_plan(&after, session)? != (enabled, position) {
            return Err(io::Error::other(
                "KScreen reported an unexpected state or position",
            ));
        }
        verify_other_outputs_unchanged(&before, &after, "DisplayPort-0")
    };
    apply().map_err(|error| {
        let action = if enabled { "enable" } else { "disable" };
        io::Error::new(error.kind(), format!(
            "Could not confirm {action} of DisplayPort-0: {error}. The layout may have changed. Check KDE Display Configuration, restore the lower panel below eDP at 3840x1100 @ 60 Hz if needed, then refresh before retrying."
        ))
    })
}

fn validate_disabled_layout(
    initial_outputs: &[DisplayOutput],
    current_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
) -> io::Result<()> {
    verify_other_outputs_unchanged(initial_outputs, current_outputs, &restore_point.name)?;
    let initial_target = unique_output(initial_outputs, &restore_point.name)?;
    let target = unique_output(current_outputs, &restore_point.name)?;
    if !target.connected || target.enabled {
        return Err(io::Error::other(
            "KScreen disable did not leave the target connected and disabled",
        ));
    }
    validate_disabled_output_snapshot(initial_target, target, restore_point)
}

struct GuardedRecoveryOutcome {
    mutation: WatchdogMutation,
    recovery: WatchdogRecovery,
    failure: Option<String>,
}

fn failure_after_guarded_recovery(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
    code: &'static str,
    detail: String,
) -> WorkerFailure {
    let outcome = guarded_recovery(kscreen_program, initial_outputs, restore_point);
    let detail = match outcome.failure {
        Some(recovery_failure) => format!("{detail}; recovery failed: {recovery_failure}"),
        None => detail,
    };
    WorkerFailure::new(
        WatchdogPhase::WaitingForDisable,
        outcome.mutation,
        outcome.recovery,
        code,
        detail,
    )
}

fn guarded_recovery(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
) -> GuardedRecoveryOutcome {
    let current = match super::inventory_displays_using(kscreen_program) {
        Ok(outputs) => outputs,
        Err(error) => {
            return GuardedRecoveryOutcome {
                mutation: WatchdogMutation::Uncertain,
                recovery: WatchdogRecovery::Failed,
                failure: Some(format!("inventory failed: {error}")),
            };
        }
    };
    if current == initial_outputs {
        return GuardedRecoveryOutcome {
            mutation: WatchdogMutation::Uncertain,
            recovery: WatchdogRecovery::NotNeeded,
            failure: None,
        };
    }
    if let Err(error) = validate_disabled_layout(initial_outputs, &current, restore_point) {
        return GuardedRecoveryOutcome {
            mutation: WatchdogMutation::Uncertain,
            recovery: WatchdogRecovery::Failed,
            failure: Some(format!("layout validation failed: {error}")),
        };
    }
    match restore_disabled_output(kscreen_program, initial_outputs, restore_point) {
        Ok(()) => GuardedRecoveryOutcome {
            mutation: WatchdogMutation::Disabled,
            recovery: WatchdogRecovery::Restored,
            failure: None,
        },
        Err(error) => GuardedRecoveryOutcome {
            mutation: WatchdogMutation::Disabled,
            recovery: WatchdogRecovery::Failed,
            failure: Some(error.to_string()),
        },
    }
}

fn restore_after_delay(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
) -> Result<(), WorkerFailure> {
    let current = super::inventory_displays_using(kscreen_program).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "restore-inventory-failed",
            error.to_string(),
        )
    })?;
    let target = unique_output(&current, &restore_point.name).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "external-intervention",
            error.to_string(),
        )
    })?;
    if target.enabled {
        if current == initial_outputs {
            return Ok(());
        }
        return Err(WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "external-intervention",
            "target was externally enabled but the parsed layout fields did not match the original snapshot",
        ));
    }
    validate_disabled_layout(initial_outputs, &current, restore_point).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "external-intervention",
            error.to_string(),
        )
    })?;
    restore_disabled_output(kscreen_program, initial_outputs, restore_point)
}

fn restore_disabled_output(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
) -> Result<(), WorkerFailure> {
    let output_prefix = format!("output.{}", restore_point.name);
    let arguments = [
        OsString::from(format!("{output_prefix}.mode.{}", restore_point.mode_id)),
        OsString::from(format!(
            "{output_prefix}.position.{},{}",
            restore_point.position.x, restore_point.position.y
        )),
        OsString::from(format!("{output_prefix}.enable")),
    ];
    let result = run_kscreen_program(kscreen_program, &arguments, KSCREEN_COMMAND_TIMEOUT)
        .map_err(|error| {
            WorkerFailure::new(
                WatchdogPhase::Restoring,
                WatchdogMutation::Disabled,
                WatchdogRecovery::Failed,
                "restore-command-failed",
                error.to_string(),
            )
        })?;
    if !result.status.success() {
        return Err(WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "restore-command-failed",
            format!(
                "kscreen-doctor exited with {}: {}",
                result.status,
                String::from_utf8_lossy(&result.stderr).trim()
            ),
        ));
    }
    let restored = super::inventory_displays_using(kscreen_program).map_err(|error| {
        WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "restore-verification-failed",
            error.to_string(),
        )
    })?;
    let target_matches = unique_output(initial_outputs, &restore_point.name)
        .and_then(|initial| {
            unique_output(&restored, &restore_point.name).map(|current| {
                same_output_except_priority(initial, current) && current.priority > 1
            })
        })
        .unwrap_or(false);
    if !target_matches
        || verify_other_outputs_unchanged(initial_outputs, &restored, &restore_point.name).is_err()
    {
        return Err(WorkerFailure::new(
            WatchdogPhase::Restoring,
            WatchdogMutation::Disabled,
            WatchdogRecovery::Failed,
            "restore-layout-mismatch",
            "restored layout did not match the original geometry, primary, or remaining output order",
        ));
    }
    Ok(())
}

fn validate_disabled_output_snapshot(
    initial_output: &DisplayOutput,
    output: &DisplayOutput,
    restore_point: &DisplayRestorePoint,
) -> io::Result<()> {
    let mode_matches = output
        .current_mode
        .as_ref()
        .map(|mode| mode.id == restore_point.mode_id)
        .unwrap_or(true);
    let position_matches = output.position == restore_point.position
        || output.position == (super::DisplayPosition { x: 0, y: 0 });
    let stable_fields_match = output.scale == initial_output.scale
        && output.rotation == initial_output.rotation
        && output.replication_source == initial_output.replication_source
        && output.follow_preferred_mode == initial_output.follow_preferred_mode;
    if mode_matches && position_matches && stable_fields_match {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "disabled output changed mode, position, or stable parsed fields; refusing stale restore",
        ))
    }
}

fn same_output_except_priority(initial: &DisplayOutput, current: &DisplayOutput) -> bool {
    let mut comparable = current.clone();
    comparable.priority = initial.priority;
    &comparable == initial
}

fn verify_other_outputs_unchanged(
    initial_outputs: &[DisplayOutput],
    current_outputs: &[DisplayOutput],
    target_name: &str,
) -> io::Result<()> {
    let initial_others = initial_outputs
        .iter()
        .filter(|output| output.name != target_name)
        .collect::<Vec<_>>();
    let current_others = current_outputs
        .iter()
        .filter(|output| output.name != target_name)
        .collect::<Vec<_>>();
    if initial_others.len() != current_others.len() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "display inventory changed while the target was disabled",
        ));
    }
    // KScreen compacts active priorities when an output is disabled. Compare
    // the remaining outputs' order, not the numeric gaps left by the target.
    let ordered = |outputs: &[&DisplayOutput]| {
        let mut active: Vec<_> = outputs
            .iter()
            .filter(|o| o.connected && o.enabled)
            .map(|o| (o.priority, o.name.clone()))
            .collect();
        active.sort_unstable();
        active.into_iter().map(|(_, name)| name).collect::<Vec<_>>()
    };
    if ordered(&initial_others) != ordered(&current_others) {
        return Err(io::Error::other("remaining display priority order changed"));
    }
    for initial in initial_others {
        let current = unique_output(current_outputs, &initial.name)?;
        if !same_output_except_priority(initial, current)
            || (!initial.enabled && initial.priority != current.priority)
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "another display changed while the target was disabled",
            ));
        }
    }
    Ok(())
}

fn unique_output<'a>(outputs: &'a [DisplayOutput], name: &str) -> io::Result<&'a DisplayOutput> {
    let mut matches = outputs.iter().filter(|output| output.name == name);
    let output = matches.next().ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::NotFound,
            "saved display output was not found",
        )
    })?;
    if matches.next().is_some() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "saved display output name is ambiguous",
        ));
    }
    Ok(output)
}

fn validate_kscreen_token(token: &str) -> io::Result<()> {
    if !token.is_empty()
        && token
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
    {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "connector and mode IDs must contain only ASCII letters, digits, underscore, and hyphen",
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::display::{DisplayPosition, DisplayRestorePoint};
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::sync::atomic::{AtomicUsize, Ordering};

    const ENABLED_LAYOUT: &str = r#"{"outputs":[{"name":"eDP","connected":true,"enabled":true,"priority":1,"scale":1.0,"rotation":1,"replicationSource":0,"followPreferredMode":false,"currentModeId":"90","modes":[{"id":"90","size":{"width":3840,"height":2400},"refreshRate":120.0}],"pos":{"x":0,"y":0}},{"name":"DisplayPort-0","connected":true,"enabled":true,"priority":2,"scale":1.0,"rotation":1,"replicationSource":0,"followPreferredMode":false,"currentModeId":"103","modes":[{"id":"103","size":{"width":3840,"height":1100},"refreshRate":60.0}],"pos":{"x":0,"y":2400}}]}"#;

    fn nonce(value: &str) -> WatchdogNonce {
        WatchdogNonce::new(value).expect("valid nonce")
    }

    fn restore_point() -> DisplayRestorePoint {
        DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        }
    }

    fn disabled_layout() -> String {
        ENABLED_LAYOUT
            .replacen("\"enabled\":true", "\"enabled\":KEEP", 1)
            .replacen("\"enabled\":true", "\"enabled\":false", 1)
            .replacen("\"enabled\":KEEP", "\"enabled\":true", 1)
            .replacen("\"priority\":2", "\"priority\":0", 1)
            .replacen("\"currentModeId\":\"103\"", "\"currentModeId\":\"\"", 1)
            .replacen("\"modes\":[{\"id\":\"103\",\"size\":{\"width\":3840,\"height\":1100},\"refreshRate\":60.0}]", "\"modes\":[]", 1)
            .replacen("\"pos\":{\"x\":0,\"y\":2400}", "\"pos\":{\"x\":0,\"y\":0}", 1)
    }

    fn test_root(label: &str) -> PathBuf {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        std::env::temp_dir().join(format!(
            "duo-control-watchdog-{label}-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ))
    }

    fn executable(path: &Path, contents: &str) {
        fs::write(path, contents).expect("write test executable");
        fs::set_permissions(path, fs::Permissions::from_mode(0o755))
            .expect("make test executable runnable");
    }

    fn inventory_helper(root: &Path) -> PathBuf {
        let layout = root.join("layout.json");
        fs::write(&layout, ENABLED_LAYOUT).expect("write layout");
        let helper = root.join("kscreen-doctor");
        executable(
            &helper,
            &format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then cat '{}'; exit 0; fi\nexit 64\n",
                layout.display()
            ),
        );
        helper
    }

    fn wait_for_file(path: &Path, timeout: Duration) -> bool {
        let deadline = std::time::Instant::now() + timeout;
        while std::time::Instant::now() < deadline {
            if path.exists() {
                return true;
            }
            thread::sleep(Duration::from_millis(10));
        }
        path.exists()
    }

    fn wait_for_absence(path: &Path, timeout: Duration) -> bool {
        let deadline = std::time::Instant::now() + timeout;
        while std::time::Instant::now() < deadline {
            if !path.exists() {
                return true;
            }
            thread::sleep(Duration::from_millis(10));
        }
        !path.exists()
    }

    fn transactional_helper(
        root: &Path,
        disable_exit: i32,
        restore_exit: i32,
    ) -> (PathBuf, PathBuf) {
        let state = root.join("state.json");
        let enabled = root.join("enabled.json");
        let disabled = root.join("disabled.json");
        let helper = root.join("kscreen-doctor");
        fs::write(&state, ENABLED_LAYOUT).expect("write initial layout");
        fs::write(&enabled, ENABLED_LAYOUT).expect("write enabled layout");
        fs::write(&disabled, disabled_layout()).expect("write disabled layout");
        executable(
            &helper,
            &format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then cat '{state}'; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.disable ]; then cp '{disabled}' '{state}'; exit {disable_exit}; fi\nif [ \"$3\" = output.DisplayPort-0.enable ]; then if [ {restore_exit} -eq 0 ]; then cp '{enabled}' '{state}'; fi; exit {restore_exit}; fi\nexit 64\n",
                state = state.display(),
                disabled = disabled.display(),
                enabled = enabled.display(),
            ),
        );
        (helper, state)
    }

    #[derive(Default)]
    struct CloseAfterReady {
        ready_written: bool,
        post_arm_attempts: Vec<String>,
    }

    impl Write for CloseAfterReady {
        fn write(&mut self, buffer: &[u8]) -> io::Result<usize> {
            let frame = String::from_utf8_lossy(buffer);
            if !self.ready_written {
                assert!(frame.contains("kind=READY"));
                self.ready_written = true;
                return Ok(buffer.len());
            }
            self.post_arm_attempts.push(frame.into_owned());
            Err(io::Error::new(
                io::ErrorKind::BrokenPipe,
                "parent protocol pipe is closed",
            ))
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[derive(Default)]
    struct FailDisabledReport {
        frames: Vec<String>,
    }

    impl Write for FailDisabledReport {
        fn write(&mut self, buffer: &[u8]) -> io::Result<usize> {
            let frame = String::from_utf8_lossy(buffer).into_owned();
            if frame.contains("kind=DISABLED") {
                return Err(io::Error::new(
                    io::ErrorKind::WriteZero,
                    "simulated non-pipe reporting failure",
                ));
            }
            self.frames.push(frame);
            Ok(buffer.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[derive(Default)]
    struct CloseOnError {
        frames: Vec<String>,
    }

    impl Write for CloseOnError {
        fn write(&mut self, buffer: &[u8]) -> io::Result<usize> {
            let frame = String::from_utf8_lossy(buffer).into_owned();
            if frame.contains("kind=ERROR") {
                return Err(io::Error::new(
                    io::ErrorKind::BrokenPipe,
                    "parent protocol pipe is closed",
                ));
            }
            self.frames.push(frame);
            Ok(buffer.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn gx650rx_lower_output_requires_primary_edp_even_if_another_output_is_active() {
        let mut outputs =
            super::super::parse_kscreen_outputs(ENABLED_LAYOUT.as_bytes()).expect("layout");
        let primary = outputs
            .iter_mut()
            .find(|output| output.name == "eDP")
            .expect("eDP");
        primary.enabled = false;
        primary.primary = false;
        let mut other = primary.clone();
        other.name = "HDMI-1".into();
        other.enabled = true;
        other.primary = true;
        outputs.push(other);
        assert!(super::super::plan_display_disable(&outputs, "DisplayPort-0").is_ok());
        assert!(validate_restore_point(&outputs, &restore_point(), "test").is_err());
    }

    #[test]
    fn protocol_round_trips_versioned_nonce_frames() {
        let nonce = nonce("trial-42");
        let command = WatchdogCommand::Arm {
            nonce: nonce.clone(),
        };
        assert_eq!(
            WatchdogCommand::parse_for_nonce(&command.to_frame(), &nonce),
            Ok(command)
        );
        let event = WatchdogEvent::Error {
            nonce: nonce.clone(),
            phase: WatchdogPhase::Restoring,
            mutation: WatchdogMutation::Disabled,
            recovery: WatchdogRecovery::Failed,
            code: WatchdogErrorCode::new("restore-layout-mismatch").expect("valid code"),
        };
        assert_eq!(
            WatchdogEvent::parse_for_nonce(&event.to_frame(), &nonce),
            Ok(event)
        );
    }

    #[test]
    fn protocol_rejects_plain_ready_wrong_version_nonce_and_oversized_frames() {
        let expected = nonce("expected");
        assert!(WatchdogEvent::parse("READY\n").is_err());
        assert!(matches!(
            WatchdogEvent::parse("DUO_WATCHDOG version=2 kind=READY nonce=expected\n"),
            Err(WatchdogProtocolError::UnsupportedVersion(2))
        ));
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(
                "DUO_WATCHDOG version=1 kind=READY nonce=other\n",
                &expected
            ),
            Err(WatchdogProtocolError::NonceMismatch)
        ));
        let oversized = format!(
            "DUO_WATCHDOG version=1 kind=READY nonce={}\n",
            "n".repeat(WATCHDOG_MAX_FRAME_BYTES)
        );
        assert!(matches!(
            WatchdogEvent::parse(&oversized),
            Err(WatchdogProtocolError::FrameTooLong { .. })
        ));
    }

    #[test]
    fn deterministic_nonce_source_is_hex_encoded() {
        let mut bytes = [0_u8, 1, 15, 16, 127, 128, 254, 255, 2, 3, 4, 5, 6, 7, 8, 9].as_slice();
        let nonce = generate_nonce_using(&mut bytes).expect("generate nonce");
        assert_eq!(nonce.as_str(), "00010f107f80feff0203040506070809");
    }

    #[test]
    fn parent_allows_ready_after_one_command_budget_before_scheduling_margin() {
        let root = test_root("slow-ready-budget");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        executable(
            &worker,
            "#!/bin/sh\nsleep 5.1\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nIFS= read -r arm\nprintf 'DUO_WATCHDOG version=1 kind=ARMED nonce=deterministic\\n'\nprintf 'DUO_WATCHDOG version=1 kind=DISABLED nonce=deterministic mutation=disabled\\n'\nprintf 'DUO_WATCHDOG version=1 kind=RESTORED nonce=deterministic recovery=restored\\n'\n",
        );

        temporarily_disable_output_with_worker_using(
            &kscreen,
            &worker,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
        )
        .expect("READY within one command plus scheduling margin must be accepted");
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn parent_phase_budgets_cover_scaled_sequential_worker_bounds() {
        let root = test_root("scaled-phase-budgets");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        executable(
            &worker,
            "#!/bin/sh\nsleep 0.06\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nIFS= read -r arm\nsleep 0.06\nprintf 'DUO_WATCHDOG version=1 kind=ARMED nonce=deterministic\\n'\nsleep 0.18\nprintf 'DUO_WATCHDOG version=1 kind=DISABLED nonce=deterministic mutation=disabled\\n'\nsleep 0.12\nprintf 'DUO_WATCHDOG version=1 kind=RESTORED nonce=deterministic recovery=restored\\n'\n",
        );
        let command_timeout = Duration::from_millis(40);
        let scheduling_margin = Duration::from_millis(60);
        let phase_budgets =
            ParentPhaseBudgets::from_command_timeout(command_timeout, scheduling_margin);
        assert_eq!(phase_budgets.ready_preflight, Duration::from_millis(100));
        assert_eq!(phase_budgets.final_preflight, Duration::from_millis(100));
        assert_eq!(
            phase_budgets.disable_or_recovery,
            Duration::from_millis(260)
        );
        assert_eq!(
            phase_budgets.terminal(Duration::from_millis(1)),
            Duration::from_millis(181)
        );

        temporarily_disable_output_with_spawner(
            &kscreen,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
            phase_budgets,
            |arguments| WatchdogChild::spawn(&worker, arguments),
        )
        .expect("sequential worker phases within derived budgets must not time out");
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn parent_bounds_worker_exit_after_terminal_restore() {
        let root = test_root("terminal-worker-hang");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        let worker_pid = root.join("worker.pid");
        executable(
            &worker,
            &format!(
                "#!/bin/sh\nprintf '%s' \"$$\" > '{}'\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nIFS= read -r arm\nprintf 'DUO_WATCHDOG version=1 kind=ARMED nonce=deterministic\\n'\nprintf 'DUO_WATCHDOG version=1 kind=DISABLED nonce=deterministic mutation=disabled\\n'\nprintf 'DUO_WATCHDOG version=1 kind=RESTORED nonce=deterministic recovery=restored\\n'\nexec sleep 10\n",
                worker_pid.display()
            ),
        );
        let phase_budgets = ParentPhaseBudgets::from_command_timeout(
            Duration::from_millis(40),
            Duration::from_millis(60),
        );
        let started = std::time::Instant::now();

        let error = temporarily_disable_output_with_spawner(
            &kscreen,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
            phase_budgets,
            |arguments| WatchdogChild::spawn(&worker, arguments),
        )
        .expect_err("a worker that hangs after RESTORED must be terminated");

        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        assert!(error.to_string().contains("after its terminal event"));
        assert!(started.elapsed() < Duration::from_secs(1));
        let pid = fs::read_to_string(&worker_pid).expect("read worker pid");
        assert!(!Path::new("/proc").join(pid).exists());
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn parent_detects_worker_exit_after_ready_before_arm() {
        let root = test_root("exit-between-ready-and-arm");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        executable(
            &worker,
            "#!/bin/sh\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nexit 7\n",
        );

        let error = temporarily_disable_output_with_spawner(
            &kscreen,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
            ParentPhaseBudgets::worker_bounds(),
            |arguments| {
                let mut child = WatchdogChild::spawn(&worker, arguments)?;
                let status = child.child_mut()?.wait()?;
                assert_eq!(status.code(), Some(7));
                Ok(child)
            },
        )
        .expect_err("an exited worker must not be armed");

        assert_eq!(error.kind(), io::ErrorKind::UnexpectedEof);
        assert!(error.to_string().contains("watchdog exited before ARM"));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn parent_rejects_protocol_mismatch_before_mutation_through_private_injection() {
        let root = test_root("protocol-mismatch");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        executable(
            &worker,
            "#!/bin/sh\nprintf 'DUO_WATCHDOG version=2 kind=READY nonce=deterministic\\n'\nsleep 5\n",
        );
        let error = temporarily_disable_output_with_worker_using(
            &kscreen,
            &worker,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
        )
        .expect_err("wrong protocol version must fail");
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        assert!(
            error
                .to_string()
                .contains("unsupported watchdog protocol version 2")
        );
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn parent_reports_worker_exit_before_ready_through_private_injection() {
        let root = test_root("early-exit");
        fs::create_dir_all(&root).expect("create test root");
        let kscreen = inventory_helper(&root);
        let worker = root.join("worker");
        executable(&worker, "#!/bin/sh\nexit 7\n");
        let error = temporarily_disable_output_with_worker_using(
            &kscreen,
            &worker,
            &restore_point(),
            Duration::from_millis(1),
            nonce("deterministic"),
        )
        .expect_err("worker exit before READY must fail");
        assert_eq!(error.kind(), io::ErrorKind::UnexpectedEof);
        assert!(
            error
                .to_string()
                .contains("exited before the next protocol frame")
        );
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn dropping_a_ready_worker_before_arm_cancels_it() {
        let root = test_root("cancel-before-arm");
        fs::create_dir_all(&root).expect("create test root");
        let worker = root.join("worker");
        let survived = root.join("survived");
        executable(
            &worker,
            &format!(
                "#!/bin/sh\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nsleep 0.2\nprintf survived > '{}'\n",
                survived.display()
            ),
        );
        let expected = nonce("deterministic");
        let mut child = WatchdogChild::spawn(&worker, &[]).expect("spawn worker");
        assert!(matches!(
            child
                .receive_event(&expected, Duration::from_secs(2))
                .expect("receive READY"),
            WatchdogEvent::Ready { .. }
        ));

        drop(child);

        assert!(!wait_for_file(&survived, Duration::from_millis(400)));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn dropping_a_worker_after_arm_preserves_and_reaps_it() {
        let root = test_root("preserve-after-arm");
        fs::create_dir_all(&root).expect("create test root");
        let worker = root.join("worker");
        let worker_pid = root.join("worker.pid");
        let survived = root.join("survived");
        executable(
            &worker,
            &format!(
                "#!/bin/sh\nprintf '%s' \"$$\" > '{}'\nprintf 'DUO_WATCHDOG version=1 kind=READY nonce=deterministic\\n'\nIFS= read -r arm\nsleep 0.1\nprintf survived > '{}'\n",
                worker_pid.display(),
                survived.display()
            ),
        );
        let expected = nonce("deterministic");
        let mut child = WatchdogChild::spawn(&worker, &[]).expect("spawn worker");
        child
            .receive_event(&expected, Duration::from_secs(2))
            .expect("receive READY");
        child.arm(&expected).expect("send ARM");

        drop(child);

        assert!(wait_for_file(&survived, Duration::from_secs(2)));
        let pid = fs::read_to_string(&worker_pid).expect("read worker pid");
        assert!(
            wait_for_absence(&Path::new("/proc").join(pid), Duration::from_secs(2)),
            "preserved worker was not reaped after exit"
        );
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn closed_parent_pipe_after_arm_does_not_interrupt_disable_or_restore() {
        let root = test_root("closed-parent-pipe");
        fs::create_dir_all(&root).expect("create test root");
        let (helper, state) = transactional_helper(&root, 0, 0);
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = CloseAfterReady::default();

        run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected,
            &mut command_reader,
            &mut events,
        )
        .expect("closed post-ARM pipe must not stop the transaction");

        assert_eq!(
            fs::read(&state).expect("read final state"),
            ENABLED_LAYOUT.as_bytes()
        );
        assert_eq!(events.post_arm_attempts.len(), 3);
        assert!(events.post_arm_attempts[0].contains("kind=ARMED"));
        assert!(events.post_arm_attempts[1].contains("kind=DISABLED"));
        assert!(events.post_arm_attempts[2].contains("kind=RESTORED"));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn non_pipe_disabled_report_failure_does_not_interrupt_restore() {
        let root = test_root("disabled-report-failure");
        fs::create_dir_all(&root).expect("create test root");
        let (helper, state) = transactional_helper(&root, 0, 0);
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = FailDisabledReport::default();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected.clone(),
            &mut command_reader,
            &mut events,
        )
        .expect_err("the reporting failure must remain observable after recovery");

        assert!(error.to_string().contains("protocol-write-failed"));
        assert_eq!(
            fs::read(&state).expect("read recovered state"),
            ENABLED_LAYOUT.as_bytes()
        );
        let terminal = events.frames.last().expect("terminal error frame");
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(terminal, &expected).expect("parse terminal event"),
            WatchdogEvent::Error {
                phase: WatchdogPhase::Restoring,
                mutation: WatchdogMutation::Disabled,
                recovery: WatchdogRecovery::Restored,
                code,
                ..
            } if code.as_str() == "protocol-write-failed"
        ));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn closed_parent_pipe_does_not_replace_a_post_arm_worker_error() {
        let root = test_root("closed-parent-pipe-error");
        fs::create_dir_all(&root).expect("create test root");
        let (helper, state) = transactional_helper(&root, 7, 0);
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = CloseOnError::default();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected,
            &mut command_reader,
            &mut events,
        )
        .expect_err("disable failure must remain observable to the worker");

        assert!(error.to_string().contains("disable-command-failed"));
        assert_eq!(
            fs::read(&state).expect("read recovered state"),
            ENABLED_LAYOUT.as_bytes()
        );
        assert!(
            events
                .frames
                .iter()
                .any(|frame| frame.contains("kind=ARMED"))
        );
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn final_preflight_drift_after_ready_refuses_mutation() {
        let root = test_root("final-preflight-drift");
        fs::create_dir_all(&root).expect("create test root");
        let initial = root.join("initial.json");
        let changed = root.join("changed.json");
        let count = root.join("query-count");
        let mutation_called = root.join("mutation-called");
        let helper = root.join("kscreen-doctor");
        fs::write(&initial, ENABLED_LAYOUT).expect("write initial layout");
        fs::write(
            &changed,
            ENABLED_LAYOUT.replacen("\"pos\":{\"x\":0,\"y\":0}", "\"pos\":{\"x\":1,\"y\":0}", 1),
        )
        .expect("write changed layout");
        executable(
            &helper,
            &format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then if [ ! -f '{count}' ]; then touch '{count}'; cat '{initial}'; else cat '{changed}'; fi; exit 0; fi\nprintf mutation > '{mutation_called}'\nexit 0\n",
                count = count.display(),
                initial = initial.display(),
                changed = changed.display(),
                mutation_called = mutation_called.display(),
            ),
        );
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = Vec::new();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected.clone(),
            &mut command_reader,
            &mut events,
        )
        .expect_err("final preflight drift must stop before mutation");

        assert!(error.to_string().contains("final-preflight-changed"));
        assert!(!mutation_called.exists());
        let frames = String::from_utf8(events).expect("events are UTF-8");
        let terminal = frames.lines().last().expect("terminal event");
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(terminal, &expected).expect("parse terminal event"),
            WatchdogEvent::Error {
                phase: WatchdogPhase::Armed,
                mutation: WatchdogMutation::NotStarted,
                recovery: WatchdogRecovery::NotNeeded,
                code,
                ..
            } if code.as_str() == "final-preflight-changed"
        ));
        fs::remove_dir_all(root).expect("remove test root");
    }

    // A concurrent test can fork with this descriptor open until exec. Wait
    // only in the fixture; production requests must fail immediately on busy.
    fn wait_for_fixture_unlock(name: &[u8]) {
        use std::os::linux::net::SocketAddrExt;
        use std::os::unix::net::{SocketAddr, UnixDatagram};
        let address = SocketAddr::from_abstract_name(name).unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(2);
        while UnixDatagram::unbound()
            .unwrap()
            .connect_addr(&address)
            .is_ok()
        {
            assert!(
                std::time::Instant::now() < deadline,
                "fixture lock not released"
            );
            thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn persistent_screen_drift_aborts_before_write_and_failure_guides_recovery() {
        let root = test_root("power");
        fs::create_dir_all(&root).unwrap();
        let helper = root.join("fake");
        fs::write(root.join("before"), disabled_layout()).unwrap();
        fs::write(
            root.join("next"),
            disabled_layout().replace("\"x\":0", "\"x\":8"),
        )
        .unwrap();
        executable(
            &helper,
            &format!(
                r#"#!/bin/sh
cd '{}' || exit 1
if [ "$1" = --json ]; then
    if [ -f seen ]; then cat next; else touch seen; cat before; fi
else
    echo "$@" >> writes
    exit 7
fi
"#,
                root.display()
            ),
        );
        let name = root.as_os_str().as_encoded_bytes();
        let run = || set_lower_screen_power_using(true, "x11", &helper, name).unwrap_err();
        let guard = lower_screen_lock(name).unwrap();
        assert_eq!(run().kind(), io::ErrorKind::WouldBlock);
        assert!(!root.join("seen").exists());
        drop(guard);
        wait_for_fixture_unlock(name);
        let drift = run();
        assert!(!root.join("writes").exists(), "{drift}");
        assert!(drift.to_string().contains("changed"));
        wait_for_fixture_unlock(name);
        let error = run().to_string();
        assert!(
            error.contains("Display Configuration") && error.contains('7'),
            "{error}"
        );
        assert_eq!(
            fs::read_to_string(root.join("writes")).unwrap(),
            "output.DisplayPort-0.mode.3840x1100@60 output.DisplayPort-0.position.8,2400 output.DisplayPort-0.enable\n"
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn persistent_screen_round_trip_and_post_write_drift() {
        let root = test_root("power-round-trip");
        fs::create_dir_all(&root).unwrap();
        let (helper, state) = transactional_helper(&root, 0, 0);
        let set = |enabled| {
            wait_for_fixture_unlock(root.as_os_str().as_encoded_bytes());
            set_lower_screen_power_using(
                enabled,
                "x11",
                &helper,
                root.as_os_str().as_encoded_bytes(),
            )
        };
        set(false).unwrap();
        assert_eq!(fs::read_to_string(&state).unwrap(), disabled_layout());
        set(true).unwrap();
        assert_eq!(fs::read_to_string(&state).unwrap(), ENABLED_LAYOUT);
        fs::write(
            root.join("disabled.json"),
            disabled_layout().replace("120.0", "90.0"),
        )
        .unwrap();
        let error = set(false).unwrap_err().to_string();
        assert!(
            error.contains("another display changed") && error.contains("Display Configuration")
        );
        assert_eq!(
            fs::read_to_string(state).unwrap(),
            disabled_layout().replace("120.0", "90.0")
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn persistent_screen_rejects_overlap_but_allows_shared_edge() {
        for layout in [disabled_layout(), ENABLED_LAYOUT.to_owned()] {
            let mut outputs = super::super::parse_kscreen_outputs(layout.as_bytes()).unwrap();
            let mut hdmi = unique_output(&outputs, "eDP").unwrap().clone();
            hdmi.name = "HDMI-1".into();
            hdmi.primary = false;
            hdmi.priority = 3;
            hdmi.position = DisplayPosition { x: -3840, y: 2400 };
            outputs.push(hdmi);
            assert!(lower_screen_power_state(&outputs, "x11").is_ok());
            outputs[2].position.x += 1;
            assert!(lower_screen_power_state(&outputs, "x11").is_err());
            outputs[2].current_mode = None;
            assert!(lower_screen_power_state(&outputs, "x11").is_err());
        }
    }

    #[test]
    fn persistent_screen_on_plan_uses_primary_position_without_saved_gui_state() {
        let mut outputs =
            super::super::parse_kscreen_outputs(disabled_layout().as_bytes()).unwrap();
        let primary = outputs.iter_mut().find(|o| o.name == "eDP").unwrap();
        primary.position.x = 1920;
        let (enabled, position) = lower_screen_power_plan(&outputs, "x11").unwrap();
        assert!(!enabled);
        assert_eq!(position, super::super::DisplayPosition { x: 1920, y: 2400 });
        assert!(lower_screen_power_plan(&outputs, "wayland").is_err());
        outputs.retain(|o| o.name != "eDP");
        assert!(lower_screen_power_plan(&outputs, "x11").is_err());
    }

    #[test]
    fn disabled_layout_accepts_hdmi_priority_compaction_only() {
        let mut initial = super::super::parse_kscreen_outputs(ENABLED_LAYOUT.as_bytes()).unwrap();
        let mut hdmi = initial
            .iter()
            .find(|o| o.name == "DisplayPort-0")
            .unwrap()
            .clone();
        hdmi.name = "HDMI-1-0".into();
        hdmi.priority = 3;
        initial.push(hdmi.clone());
        let mut disabled =
            super::super::parse_kscreen_outputs(disabled_layout().as_bytes()).unwrap();
        hdmi.priority = 2;
        disabled.push(hdmi);
        assert!(validate_disabled_layout(&initial, &disabled, &restore_point()).is_ok());
        disabled.last_mut().unwrap().position.x += 1;
        assert!(validate_disabled_layout(&initial, &disabled, &restore_point()).is_err());
    }

    #[test]
    fn disabled_target_layout_drift_is_rejected_before_restore() {
        let root = test_root("disabled-target-layout-drift");
        fs::create_dir_all(&root).expect("create test root");
        let helper = inventory_helper(&root);
        let initial = super::super::inventory_displays_using(&helper).expect("read initial layout");
        let cases = [
            ("scale", serde_json::json!(1.25)),
            ("rotation", serde_json::json!(2)),
            ("replicationSource", serde_json::json!(83)),
            ("followPreferredMode", serde_json::json!(true)),
        ];

        for (field, changed_value) in cases {
            let mut changed: serde_json::Value =
                serde_json::from_str(&disabled_layout()).expect("valid disabled layout");
            let target = changed["outputs"]
                .as_array_mut()
                .expect("outputs array")
                .iter_mut()
                .find(|output| output["name"] == "DisplayPort-0")
                .expect("target output")
                .as_object_mut()
                .expect("target object");
            target.insert(field.to_owned(), changed_value);
            fs::write(
                root.join("layout.json"),
                serde_json::to_vec(&changed).expect("serialize changed layout"),
            )
            .expect("write changed disabled layout");

            let error = restore_after_delay(&helper, &initial, &restore_point())
                .expect_err("target layout drift must stop before restore");
            assert_eq!(error.code, "external-intervention", "field={field}");
            assert!(
                error.detail.contains("stable parsed fields"),
                "field={field}"
            );
        }

        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn failed_guarded_recovery_preserves_the_recovery_cause() {
        let root = test_root("guarded-recovery-failure-detail");
        fs::create_dir_all(&root).expect("create test root");
        let (helper, state) = transactional_helper(&root, 7, 9);
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = Vec::new();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected,
            &mut command_reader,
            &mut events,
        )
        .expect_err("failed guarded recovery must retain both failure causes");

        let message = error.to_string();
        assert!(message.contains("disable-command-failed"), "{message}");
        assert!(message.contains("recovery failed"), "{message}");
        assert!(message.contains("restore-command-failed"), "{message}");
        assert_eq!(
            fs::read(&state).expect("read disabled state"),
            disabled_layout().as_bytes()
        );
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn failed_restore_command_emits_typed_error() {
        let root = test_root("restore-command-failure");
        fs::create_dir_all(&root).expect("create test root");
        let (helper, state) = transactional_helper(&root, 0, 7);
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = Vec::new();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected.clone(),
            &mut command_reader,
            &mut events,
        )
        .expect_err("failed restore command must be reported");

        assert!(error.to_string().contains("restore-command-failed"));
        assert_eq!(
            fs::read(&state).expect("read unrestored state"),
            disabled_layout().as_bytes()
        );
        let frames = String::from_utf8(events).expect("events are UTF-8");
        let terminal = frames.lines().last().expect("terminal event");
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(terminal, &expected).expect("parse terminal event"),
            WatchdogEvent::Error {
                phase: WatchdogPhase::Restoring,
                mutation: WatchdogMutation::Disabled,
                recovery: WatchdogRecovery::Failed,
                code,
                ..
            } if code.as_str() == "restore-command-failed"
        ));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn externally_enabled_target_is_success_when_original_parsed_fields_match() {
        let root = test_root("external-enable-match");
        fs::create_dir_all(&root).expect("create test root");
        let initial = root.join("initial.json");
        let disabled = root.join("disabled.json");
        let reenabled = root.join("reenabled.json");
        let count = root.join("query-count");
        let restore_called = root.join("restore-called");
        let helper = root.join("kscreen-doctor");
        fs::write(&initial, ENABLED_LAYOUT).expect("write initial layout");
        fs::write(&disabled, disabled_layout()).expect("write disabled layout");
        fs::write(
            &reenabled,
            ENABLED_LAYOUT.replacen("{\"outputs\":", "{\"unmodeled\":true,\"outputs\":", 1),
        )
        .expect("write re-enabled layout with unmodeled metadata");
        executable(
            &helper,
            &format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  n=0\n  if [ -f '{count}' ]; then n=$(cat '{count}'); fi\n  n=$((n + 1))\n  printf '%s' \"$n\" > '{count}'\n  if [ \"$n\" -le 2 ]; then cat '{initial}'; elif [ \"$n\" -eq 3 ]; then cat '{disabled}'; else cat '{reenabled}'; fi\n  exit 0\nfi\nif [ \"$1\" = output.DisplayPort-0.disable ]; then exit 0; fi\nprintf restore > '{restore_called}'\nexit 0\n",
                count = count.display(),
                initial = initial.display(),
                disabled = disabled.display(),
                reenabled = reenabled.display(),
                restore_called = restore_called.display(),
            ),
        );
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .into_bytes();
        let mut command_reader = commands.as_slice();
        let mut events = Vec::new();

        run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected.clone(),
            &mut command_reader,
            &mut events,
        )
        .expect("matching external re-enable must be a successful no-op");

        assert!(!restore_called.exists());
        let frames = String::from_utf8(events).expect("events are UTF-8");
        let terminal = frames.lines().last().expect("terminal event");
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(terminal, &expected).expect("parse terminal event"),
            WatchdogEvent::Restored { .. }
        ));
        fs::remove_dir_all(root).expect("remove test root");
    }

    #[test]
    fn externally_enabled_target_requires_the_original_parsed_layout_fields() {
        let root = test_root("external-enable-mismatch");
        fs::create_dir_all(&root).expect("create test root");
        let initial = root.join("initial.json");
        let disabled = root.join("disabled.json");
        let changed = root.join("changed.json");
        let count = root.join("query-count");
        let restore_called = root.join("restore-called");
        let helper = root.join("kscreen-doctor");
        fs::write(&initial, ENABLED_LAYOUT).expect("write initial layout");
        fs::write(&disabled, disabled_layout()).expect("write disabled layout");
        fs::write(
            &changed,
            ENABLED_LAYOUT.replacen("\"pos\":{\"x\":0,\"y\":0}", "\"pos\":{\"x\":1,\"y\":0}", 1),
        )
        .expect("write externally changed layout");
        executable(
            &helper,
            &format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  n=0\n  if [ -f '{count}' ]; then n=$(cat '{count}'); fi\n  n=$((n + 1))\n  printf '%s' \"$n\" > '{count}'\n  if [ \"$n\" -le 2 ]; then cat '{initial}'; elif [ \"$n\" -eq 3 ]; then cat '{disabled}'; else cat '{changed}'; fi\n  exit 0\nfi\nif [ \"$1\" = output.DisplayPort-0.disable ]; then exit 0; fi\nprintf restore > '{restore_called}'\nexit 0\n",
                count = count.display(),
                initial = initial.display(),
                disabled = disabled.display(),
                changed = changed.display(),
                restore_called = restore_called.display(),
            ),
        );
        let expected = nonce("deterministic");
        let commands = WatchdogCommand::Arm {
            nonce: expected.clone(),
        }
        .to_frame()
        .as_bytes()
        .to_vec();
        let mut command_reader = commands.as_slice();
        let mut events = Vec::new();

        let error = run_display_watchdog_worker_using(
            &helper,
            &restore_point(),
            Duration::from_millis(1),
            expected.clone(),
            &mut command_reader,
            &mut events,
        )
        .expect_err("external mismatch must fail without overwrite");

        assert!(error.to_string().contains("external-intervention"));
        assert!(!restore_called.exists());
        let frames = String::from_utf8(events).expect("events are UTF-8");
        let terminal = frames.lines().last().expect("terminal event");
        assert!(matches!(
            WatchdogEvent::parse_for_nonce(terminal, &expected).expect("parse terminal event"),
            WatchdogEvent::Error {
                phase: WatchdogPhase::Restoring,
                mutation: WatchdogMutation::Disabled,
                recovery: WatchdogRecovery::Failed,
                code,
                ..
            } if code.as_str() == "external-intervention"
        ));
        fs::remove_dir_all(root).expect("remove test root");
    }
}
