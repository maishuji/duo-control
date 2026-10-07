use clap::{Parser, Subcommand};
use rust_cli_tool::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState,
    inventory_keyboard_led_candidates,
};
use serde_json::{Value, json};
use std::io;
use std::path::PathBuf;
use std::process::ExitCode;

#[derive(Parser)]
#[command(name = "rust-cli-tool")]
#[command(version = "0.0.1")]
#[command(author = "Quentin Cartier")]
#[command(about = "Read-only keyboard backlight discovery; legacy lsblk lookup")]
struct Cli {
    /// Legacy lsblk device lookup.
    #[arg(long)]
    device: Option<String>,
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
}

fn io_error_kind(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "not_found",
        io::ErrorKind::PermissionDenied => "permission_denied",
        io::ErrorKind::InvalidData => "invalid_data",
        _ => "io_error",
    }
}

fn level_json(
    result: &Result<rust_cli_tool::backlight::service::BacklightStatus, LedReadError>,
) -> Value {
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
            println!(
                "{}: driver={} brightness={} trigger={}",
                candidate.name, driver, level, trigger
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
        println!(
            "{}: driver={} brightness={} trigger={}",
            candidate.name, driver, level, trigger
        );
        println!("Candidate identity is unverified; observations are read-only.");
    }
    Ok(())
}

fn print_legacy_lsblk(device: &str) -> Result<(), io::Error> {
    let value = rust_cli_tool::run_lsblk(device);
    let output = serde_json::to_string(&value).map_err(io::Error::other)?;
    println!("Value: {output}");
    Ok(())
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    if cli.command.is_some() && cli.device.is_some() {
        eprintln!("--device cannot be combined with a subcommand");
        return ExitCode::FAILURE;
    }
    let result = match cli.command {
        Some(Commands::Devices { json, sysfs_root }) => print_devices(&sysfs_root, json),
        Some(Commands::Status { json, sysfs_root }) => print_status(&sysfs_root, json),
        None => match cli.device {
            Some(device) => print_legacy_lsblk(&device),
            None => Ok(()),
        },
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::FAILURE
        }
    }
}
