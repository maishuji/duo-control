use clap::{Parser, Subcommand};
#[cfg(feature = "experimental-writes")]
use duo_control::backlight::BrightnessError;
#[cfg(feature = "experimental-writes")]
use duo_control::backlight::asusd::AsusdBackend;
#[cfg(feature = "experimental-writes")]
use duo_control::backlight::service::{BacklightService, ServiceError, WriteOutcome};
use duo_control::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState, UsbInterfaceEvidence,
    inventory_keyboard_led_candidates,
};
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::watchdog::{WatchdogWorkerArgs, temporarily_disable_output};
use duo_control::display::{DisplayOutput, inventory_displays};
#[cfg(feature = "experimental-display-writes")]
use duo_control::display::{DisplayPlanError, plan_display_disable};
use duo_control::input::{HidIdentity, inventory_touchpads};
use duo_control::numberpad_control;
use serde_json::{Value, json};
use std::io;
use std::path::PathBuf;
use std::process::ExitCode;

#[derive(Parser)]
#[command(name = "duo-control")]
#[command(version)]
#[command(author = "Quentin Cartier")]
#[command(about = "ASUS Duo hardware discovery and guarded keyboard control")]
struct Cli {
    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Subcommand)]
enum Commands {
    /// List plausible keyboard LED candidates and their read-only evidence.
    Devices {
        /// Emit a stable JSON inventory instead of a concise text summary.
        #[arg(long)]
        json: bool,
        /// LED class root (defaults to the Linux keyboard LED class).
        #[arg(long, value_name = "PATH", default_value = "/sys/class/leds")]
        sysfs_root: PathBuf,
    },
    /// Report read-only status when exactly one keyboard LED candidate exists.
    Status {
        /// Emit a stable JSON status instead of a concise text summary.
        #[arg(long)]
        json: bool,
        /// LED class root (defaults to the Linux keyboard LED class).
        #[arg(long, value_name = "PATH", default_value = "/sys/class/leds")]
        sysfs_root: PathBuf,
    },
    /// Set keyboard brightness through the exact-target Aura adapter.
    #[cfg(feature = "experimental-writes")]
    Brightness {
        /// Native brightness operation.
        #[command(subcommand)]
        action: BrightnessCommand,
        /// Require explicit opt-in to the unvalidated hardware write path.
        #[arg(long, global = true)]
        experimental_write: bool,
        /// Emit structured JSON success or error output.
        #[arg(long, global = true)]
        json: bool,
    },
    /// Inventory display outputs using read-only KDE KScreen metadata.
    Displays {
        /// Emit JSON output instead of a concise text summary.
        #[arg(long)]
        json: bool,
    },
    /// Temporarily disable one output with an experimental timed restore.
    #[cfg(feature = "experimental-display-writes")]
    DisplayDisable {
        /// KScreen connector name reported by `duo-control displays`.
        #[arg(long, value_name = "CONNECTOR")]
        output: String,
        /// Restoration delay, limited to 1 through 60 seconds.
        #[arg(long, default_value_t = 3, value_parser = clap::value_parser!(u64).range(1..=60))]
        after_seconds: u64,
        /// Required acknowledgement that this command changes real display state.
        #[arg(long, required = true)]
        experimental_display_write: bool,
    },
    #[cfg(feature = "experimental-display-writes")]
    #[command(name = "__display-watchdog", hide = true)]
    DisplayWatchdog(WatchdogWorkerArgs),
    /// Query the already-running selected NumberPad endpoint without auto-starting it.
    Numberpad {
        #[command(subcommand)]
        action: NumberpadCommand,
    },
    /// List touchpad-name candidates using read-only sysfs metadata only.
    Touchpads {
        /// Emit JSON evidence without claiming NumberPad support or state.
        #[arg(long)]
        json: bool,
        /// Input class root (defaults to the Linux input class).
        #[arg(long, value_name = "PATH", default_value = "/sys/class/input")]
        sysfs_root: PathBuf,
    },
}

#[cfg(feature = "experimental-display-writes")]
fn run_display_disable(
    output_name: &str,
    after_seconds: u64,
    experimental_display_write: bool,
) -> io::Result<()> {
    if !experimental_display_write {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "--experimental-display-write is required",
        ));
    }
    let outputs = inventory_displays()?;
    let restore_point = plan_display_disable(&outputs, output_name).map_err(|error| {
        let description = match error {
            DisplayPlanError::OutputNotFound => "output was not found",
            DisplayPlanError::AmbiguousOutput => "output name is ambiguous",
            DisplayPlanError::OutputDisconnected => "output is disconnected",
            DisplayPlanError::OutputDisabled => "output is already disabled",
            DisplayPlanError::PrimaryOutput => "refusing to disable the primary output",
            DisplayPlanError::LastActiveOutput => "refusing to disable the last active output",
            DisplayPlanError::MissingCurrentMode => "output has no mode to restore",
        };
        io::Error::new(io::ErrorKind::InvalidInput, description)
    })?;

    eprintln!(
        "EXPERIMENTAL: temporarily disabling {} for up to {} seconds; the watchdog must be ready first",
        restore_point.name, after_seconds
    );
    temporarily_disable_output(
        &restore_point,
        std::time::Duration::from_secs(after_seconds),
        experimental_display_write,
    )?;
    eprintln!("display restore watchdog completed successfully");
    Ok(())
}

#[derive(Subcommand)]
enum NumberpadCommand {
    /// Read the typed selected-runtime snapshot.
    Status {
        /// Emit structured JSON instead of a concise summary.
        #[arg(long)]
        json: bool,
    },
    /// Request activation through the already-running selected owner.
    #[cfg(feature = "experimental-numberpad-writes")]
    Enable {
        /// Required acknowledgement for the experimental NumberPad writer.
        #[arg(long, required = true)]
        experimental_numberpad_write: bool,
        /// Emit structured JSON instead of a concise summary.
        #[arg(long)]
        json: bool,
    },
    /// Request deactivation through the already-running selected owner.
    #[cfg(feature = "experimental-numberpad-writes")]
    Disable {
        /// Required acknowledgement for the experimental NumberPad writer.
        #[arg(long, required = true)]
        experimental_numberpad_write: bool,
        /// Emit structured JSON instead of a concise summary.
        #[arg(long)]
        json: bool,
    },
}

fn print_numberpad_status(json_output: bool) -> io::Result<()> {
    let connection = numberpad_control::connect()?;
    let snapshot = numberpad_control::snapshot(&connection)?;
    if json_output {
        println!(
            "{}",
            json!({
                "version": snapshot.version,
                "instance": snapshot.instance,
                "state": snapshot.state,
                "busy": snapshot.busy,
                "generation": snapshot.generation,
                "error": snapshot.error,
            })
        );
    } else {
        println!(
            "NumberPad: state={}, busy={}, generation={}, instance={}",
            snapshot.state, snapshot.busy, snapshot.generation, snapshot.instance
        );
        if !snapshot.error.is_empty() {
            println!("NumberPad detail: {}", snapshot.error);
        }
    }
    Ok(())
}

#[cfg(feature = "experimental-numberpad-writes")]
fn run_numberpad_set_enabled(
    enabled: bool,
    experimental_write: bool,
    json_output: bool,
) -> ExitCode {
    if !experimental_write {
        eprintln!("error: --experimental-numberpad-write is required");
        return ExitCode::from(2);
    }
    let result = numberpad_control::connect()
        .and_then(|connection| {
            numberpad_control::snapshot(&connection).map(|snapshot| (connection, snapshot))
        })
        .and_then(|(connection, snapshot)| {
            numberpad_control::set_enabled(
                &connection,
                enabled,
                &snapshot.instance,
                snapshot.generation,
            )
        });
    match result {
        Ok(result) => {
            if json_output {
                println!(
                    "{}",
                    json!({
                        "outcome": result.outcome,
                        "reason": result.reason,
                        "version": result.snapshot.version,
                        "instance": result.snapshot.instance,
                        "state": result.snapshot.state,
                        "busy": result.snapshot.busy,
                        "generation": result.snapshot.generation,
                        "error": result.snapshot.error,
                    })
                );
            } else {
                println!("NumberPad request: {} ({})", result.outcome, result.reason);
            }
            match result.outcome.as_str() {
                "applied-unverified" | "unchanged" => ExitCode::SUCCESS,
                "conflict" | "busy" => ExitCode::from(3),
                "uncertain" => ExitCode::from(4),
                _ => ExitCode::from(2),
            }
        }
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::from(3)
        }
    }
}

#[cfg(feature = "experimental-writes")]
#[derive(Subcommand)]
enum BrightnessCommand {
    /// Set an exact native brightness level.
    Set { level: u32 },
    /// Turn the keyboard backlight off.
    Off,
    /// Turn the keyboard backlight on, restoring the maximum only when off.
    On,
}

#[cfg(feature = "experimental-writes")]
struct ControlFailure {
    kind: &'static str,
    message: String,
}

#[cfg(feature = "experimental-writes")]
fn service_failure(error: ServiceError<io::Error>) -> ControlFailure {
    match error {
        ServiceError::InvalidLevel(error) => ControlFailure {
            kind: "invalid_level",
            message: format!("{error:?}"),
        },
        ServiceError::Backend(error) => ControlFailure {
            kind: "write_failed",
            message: error.to_string(),
        },
        ServiceError::VerificationMismatch {
            expected,
            requested,
            observed,
        } => ControlFailure {
            kind: "verification_failed",
            message: format!("expected {expected}, requested {requested}, observed {observed}"),
        },
    }
}

#[cfg(feature = "experimental-writes")]
fn control_exit_code(kind: &str) -> ExitCode {
    match kind {
        "experimental_opt_in_required" | "invalid_level" => ExitCode::from(2),
        "control_unavailable" => ExitCode::from(3),
        "write_failed" => ExitCode::from(4),
        "verification_failed" => ExitCode::from(5),
        _ => ExitCode::FAILURE,
    }
}

#[cfg(feature = "experimental-writes")]
fn emit_control_result(
    result: Result<WriteOutcome, ControlFailure>,
    json_output: bool,
) -> ExitCode {
    match result {
        Ok(outcome) => {
            if json_output {
                println!(
                    "{}",
                    json!({
                        "status": "ok",
                        "requested": outcome.requested,
                        "observed": outcome.observed,
                    })
                );
            } else {
                println!(
                    "Keyboard brightness: requested {}, observed {}.",
                    outcome.requested, outcome.observed
                );
            }
            ExitCode::SUCCESS
        }
        Err(error) => {
            if json_output {
                println!(
                    "{}",
                    json!({
                        "status": "error",
                        "kind": error.kind,
                        "message": error.message,
                    })
                );
            } else {
                eprintln!("error [{}]: {}", error.kind, error.message);
            }
            control_exit_code(error.kind)
        }
    }
}

#[cfg(feature = "experimental-writes")]
fn run_brightness(
    action: BrightnessCommand,
    experimental_write: bool,
    json_output: bool,
) -> ExitCode {
    if !experimental_write {
        return emit_control_result(
            Err(ControlFailure {
                kind: "experimental_opt_in_required",
                message: "pass --experimental-write to enable the unvalidated hardware writer"
                    .to_owned(),
            }),
            json_output,
        );
    }

    let result = (|| {
        let backend = AsusdBackend::connect().map_err(|error| ControlFailure {
            kind: "control_unavailable",
            message: error.to_string(),
        })?;
        let mut service = BacklightService::new(backend.max_brightness(), backend).map_err(
            |error: BrightnessError| ControlFailure {
                kind: "control_unavailable",
                message: format!("invalid backend brightness range: {error:?}"),
            },
        )?;
        match action {
            BrightnessCommand::Set { level } => service.set(level),
            BrightnessCommand::Off => service.off(),
            BrightnessCommand::On => service.on(),
        }
        .map_err(service_failure)
    })();
    emit_control_result(result, json_output)
}

fn io_error_kind(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "not_found",
        io::ErrorKind::PermissionDenied => "permission_denied",
        io::ErrorKind::InvalidData => "invalid_data",
        _ => "io_error",
    }
}

fn level_json(result: &Result<duo_control::backlight::BacklightStatus, LedReadError>) -> Value {
    match result {
        Ok(status) => json!({
            "status": "ok",
            "brightness": status.observed.value(),
            "max_brightness": status.max,
        }),
        Err(LedReadError::Io { attribute, source }) => json!({
            "status": "error",
            "kind": io_error_kind(source),
            "attribute": attribute,
        }),
        Err(LedReadError::InvalidNumber(attribute)) => json!({
            "status": "error",
            "kind": "invalid_number",
            "attribute": attribute,
        }),
        Err(LedReadError::InvalidRange(_)) => json!({
            "status": "error",
            "kind": "invalid_range",
        }),
        Err(LedReadError::InvalidLevel(_)) => json!({
            "status": "error",
            "kind": "invalid_level",
        }),
    }
}

fn driver_json(result: &io::Result<String>) -> Value {
    match result {
        Ok(name) => json!({ "status": "ok", "name": name }),
        Err(error) => json!({ "status": "error", "kind": io_error_kind(error) }),
    }
}

fn usb_interface_json(result: &io::Result<UsbInterfaceEvidence>) -> Value {
    match result {
        Ok(evidence) => json!({
            "status": "ok",
            "vendor_id": evidence.vendor_id,
            "product_id": evidence.product_id,
            "class": evidence.interface_class,
            "subclass": evidence.interface_subclass,
            "protocol": evidence.interface_protocol,
        }),
        Err(error) => json!({ "status": "error", "kind": io_error_kind(error) }),
    }
}

fn usb_interface_summary(result: &io::Result<UsbInterfaceEvidence>) -> String {
    match result {
        Ok(evidence) => format!(
            "{}:{} {}/{}/{}",
            evidence.vendor_id,
            evidence.product_id,
            evidence.interface_class,
            evidence.interface_subclass,
            evidence.interface_protocol
        ),
        Err(_) => "unavailable".to_owned(),
    }
}

fn trigger_json(result: &Result<TriggerState, TriggerReadError>) -> Value {
    match result {
        Ok(TriggerState::Missing) => json!({ "status": "missing" }),
        Ok(TriggerState::Active(name)) => json!({ "status": "ok", "name": name }),
        Err(TriggerReadError::Io(error)) => {
            json!({ "status": "error", "kind": io_error_kind(error) })
        }
        Err(TriggerReadError::InvalidFormat) => {
            json!({ "status": "error", "kind": "invalid_format" })
        }
    }
}

fn candidate_json(candidate: &CandidateEvidence) -> Value {
    json!({
        "name": candidate.name,
        "driver": driver_json(&candidate.driver),
        "usb_interface": usb_interface_json(&candidate.usb_interface),
        "level": level_json(&candidate.level),
        "trigger": trigger_json(&candidate.trigger),
    })
}

fn print_devices(root: &std::path::Path, json_output: bool) -> Result<(), io::Error> {
    let candidates = inventory_keyboard_led_candidates(root)?;
    if json_output {
        let value = json!({
            "candidates": candidates.iter().map(candidate_json).collect::<Vec<_>>(),
        });
        println!("{value}");
    } else if candidates.is_empty() {
        println!("No plausible keyboard LED candidates found.");
    } else {
        for candidate in &candidates {
            let driver = candidate.driver.as_deref().unwrap_or("unavailable");
            let level = match &candidate.level {
                Ok(status) => format!("{}/{}", status.observed.value(), status.max),
                Err(_) => "unavailable".to_owned(),
            };
            let trigger = match &candidate.trigger {
                Ok(TriggerState::Missing) => "missing".to_owned(),
                Ok(TriggerState::Active(name)) => name.clone(),
                Err(_) => "unavailable".to_owned(),
            };
            let usb_interface = usb_interface_summary(&candidate.usb_interface);
            println!(
                "{}: driver={} brightness={} trigger={} usb={}",
                candidate.name, driver, level, trigger, usb_interface
            );
        }
        println!("Candidates are observations only; none was selected.");
    }
    Ok(())
}

fn print_status(root: &std::path::Path, json_output: bool) -> Result<(), io::Error> {
    let candidates = inventory_keyboard_led_candidates(root)?;
    let candidate = match candidates.as_slice() {
        [] => {
            return Err(io::Error::other("no keyboard LED candidates found"));
        }
        [candidate] => candidate,
        _ => {
            let names = candidates
                .iter()
                .map(|candidate| candidate.name.as_str())
                .collect::<Vec<_>>()
                .join(", ");
            return Err(io::Error::other(format!(
                "multiple keyboard LED candidates found; refusing to choose: {names}"
            )));
        }
    };

    if json_output {
        println!(
            "{}",
            json!({
                "identity": "unverified",
                "candidate": candidate_json(candidate),
            })
        );
    } else {
        let driver = candidate.driver.as_deref().unwrap_or("unavailable");
        let level = match &candidate.level {
            Ok(status) => format!("{}/{}", status.observed.value(), status.max),
            Err(_) => "unavailable".to_owned(),
        };
        let trigger = match &candidate.trigger {
            Ok(TriggerState::Missing) => "missing".to_owned(),
            Ok(TriggerState::Active(name)) => name.clone(),
            Err(_) => "unavailable".to_owned(),
        };
        let usb_interface = usb_interface_summary(&candidate.usb_interface);
        println!(
            "{}: driver={} brightness={} trigger={} usb={}",
            candidate.name, driver, level, trigger, usb_interface
        );
        println!("Candidate identity is unverified; observations are read-only.");
    }
    Ok(())
}

fn hid_identity_json(result: &io::Result<HidIdentity>) -> Value {
    match result {
        Ok(hid) => json!({
            "status": "ok",
            "name": hid.name,
            "id": hid.id,
            "driver": hid.driver,
        }),
        Err(error) => json!({ "status": "error", "kind": io_error_kind(error) }),
    }
}

fn display_json(output: &DisplayOutput) -> Value {
    json!({
        "name": output.name,
        "connected": output.connected,
        "enabled": output.enabled,
        "primary": output.primary,
        "priority": output.priority,
        "scale": output.scale,
        "rotation": output.rotation,
        "replication_source": output.replication_source,
        "follow_preferred_mode": output.follow_preferred_mode,
        "current_mode": output.current_mode.as_ref().map(|mode| json!({
            "id": mode.id,
            "width": mode.width,
            "height": mode.height,
            "refresh_rate_hz": mode.refresh_rate_hz,
        })),
        "position": {
            "x": output.position.x,
            "y": output.position.y,
        },
    })
}

fn print_displays(json_output: bool) -> io::Result<()> {
    let outputs = inventory_displays()?;
    if json_output {
        println!(
            "{}",
            json!({
                "outputs": outputs.iter().map(display_json).collect::<Vec<_>>(),
            })
        );
    } else if outputs.is_empty() {
        println!("No display outputs found.");
        println!("No output selected; observations only.");
    } else {
        for output in &outputs {
            let state = match (output.connected, output.enabled) {
                (true, true) => "connected enabled",
                (true, false) => "connected disabled",
                (false, _) => "disconnected",
            };
            let mode = output.current_mode.as_ref().map_or_else(
                || "unavailable".to_owned(),
                |mode| {
                    format!(
                        "{}x{}@{:.2}Hz",
                        mode.width, mode.height, mode.refresh_rate_hz
                    )
                },
            );
            println!(
                "{}: {} primary={} priority={} mode={} position={},{} scale={} rotation={} replication_source={} follow_preferred_mode={}",
                output.name,
                state,
                output.primary,
                output.priority,
                mode,
                output.position.x,
                output.position.y,
                output.scale,
                output.rotation,
                output.replication_source,
                output.follow_preferred_mode
            );
        }
        println!("No output selected; observations only.");
    }
    Ok(())
}

fn print_touchpads(root: &std::path::Path, json_output: bool) -> io::Result<()> {
    let inventory = inventory_touchpads(root).map_err(|error| {
        io::Error::new(
            error.kind(),
            format!("cannot read input class root {}: {error}", root.display()),
        )
    })?;
    if json_output {
        println!(
            "{}",
            json!({
                "candidates": inventory.candidates.iter().map(|candidate| json!({
                    "input": candidate.input,
                    "name": candidate.name,
                    "hid": hid_identity_json(&candidate.hid),
                    "numberpad": "unverified",
                })).collect::<Vec<_>>(),
                "unreadable_inputs": inventory.unreadable_inputs.iter().map(|issue| json!({
                    "input": issue.input,
                    "kind": io_error_kind(&issue.source),
                })).collect::<Vec<_>>(),
            })
        );
    } else {
        if inventory.candidates.is_empty() {
            println!("No touchpad-name candidates found.");
        }
        for candidate in &inventory.candidates {
            match &candidate.hid {
                Ok(hid) => println!(
                    "{}: name={} hid={} driver={}",
                    candidate.input, candidate.name, hid.id, hid.driver
                ),
                Err(error) => println!(
                    "{}: name={} hid=unavailable ({})",
                    candidate.input,
                    candidate.name,
                    io_error_kind(error)
                ),
            }
        }
        for issue in &inventory.unreadable_inputs {
            println!(
                "{}: input name unavailable ({})",
                issue.input,
                io_error_kind(&issue.source)
            );
        }
        println!(
            "Touchpad names are heuristics; NumberPad support/state is unverified. No device selected."
        );
    }
    Ok(())
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let result = match cli.command {
        Some(Commands::Devices { json, sysfs_root }) => print_devices(&sysfs_root, json),
        Some(Commands::Status { json, sysfs_root }) => print_status(&sysfs_root, json),
        Some(Commands::Touchpads { json, sysfs_root }) => print_touchpads(&sysfs_root, json),
        Some(Commands::Numberpad {
            action: NumberpadCommand::Status { json },
        }) => print_numberpad_status(json),
        #[cfg(feature = "experimental-numberpad-writes")]
        Some(Commands::Numberpad {
            action:
                NumberpadCommand::Enable {
                    experimental_numberpad_write,
                    json,
                },
        }) => return run_numberpad_set_enabled(true, experimental_numberpad_write, json),
        #[cfg(feature = "experimental-numberpad-writes")]
        Some(Commands::Numberpad {
            action:
                NumberpadCommand::Disable {
                    experimental_numberpad_write,
                    json,
                },
        }) => return run_numberpad_set_enabled(false, experimental_numberpad_write, json),
        Some(Commands::Displays { json }) => print_displays(json),
        #[cfg(feature = "experimental-display-writes")]
        Some(Commands::DisplayDisable {
            output,
            after_seconds,
            experimental_display_write,
        }) => {
            return match run_display_disable(&output, after_seconds, experimental_display_write) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("error: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        #[cfg(feature = "experimental-display-writes")]
        Some(Commands::DisplayWatchdog(request)) => {
            return match request.run() {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => {
                    eprintln!("display watchdog error: {error}");
                    ExitCode::FAILURE
                }
            };
        }
        #[cfg(feature = "experimental-writes")]
        Some(Commands::Brightness {
            action,
            experimental_write,
            json,
        }) => return run_brightness(action, experimental_write, json),
        None => Ok(()),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::FAILURE
        }
    }
}
