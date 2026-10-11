use clap::{Parser, Subcommand};
use duo_control::backlight::sysfs::{
    CandidateEvidence, LedReadError, TriggerReadError, TriggerState, UsbInterfaceEvidence,
    inventory_keyboard_led_candidates,
};
use duo_control::input::{HidIdentity, inventory_touchpads};
use serde_json::{Value, json};
use std::io;
use std::path::PathBuf;
use std::process::ExitCode;

#[derive(Parser)]
#[command(name = "duo-control")]
#[command(version = "0.0.1")]
#[command(author = "Quentin Cartier")]
#[command(about = "Read-only ASUS Duo hardware discovery")]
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

fn io_error_kind(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "not_found",
        io::ErrorKind::PermissionDenied => "permission_denied",
        io::ErrorKind::InvalidData => "invalid_data",
        _ => "io_error",
    }
}

fn level_json(
    result: &Result<duo_control::backlight::service::BacklightStatus, LedReadError>,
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
