use std::path::PathBuf;
use std::process::{Command, Output};

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

fn run(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_rust-cli-tool"))
        .args(args)
        .output()
        .expect("CLI binary starts")
}

#[test]
fn devices_json_reports_all_evidence_without_selecting_a_candidate() {
    let root = fixture("led_candidates");
    let output = run(&[
        "devices",
        "--json",
        "--sysfs-root",
        root.to_str().expect("fixture path is UTF-8"),
    ]);

    assert!(output.status.success());
    assert!(output.stderr.is_empty());
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    let candidates = json["candidates"].as_array().expect("candidate array");
    assert_eq!(candidates.len(), 2);
    assert_eq!(candidates[0]["name"], "asus::kbd_backlight");
    assert_eq!(candidates[0]["driver"]["status"], "ok");
    assert_eq!(candidates[0]["driver"]["name"], "asus");
    assert_eq!(candidates[0]["level"]["brightness"], 2);
    assert_eq!(candidates[0]["level"]["max_brightness"], 3);
    assert_eq!(candidates[0]["trigger"]["name"], "none");
    assert_eq!(candidates[1]["driver"]["status"], "error");
    assert_eq!(candidates[1]["level"]["status"], "error");
    assert_eq!(candidates[1]["trigger"]["name"], "timer");
    assert!(json.get("selected").is_none());
}

#[test]
fn devices_text_reports_evidence_and_explicitly_does_not_select() {
    let root = fixture("led_candidates");
    let output = run(&[
        "devices",
        "--sysfs-root",
        root.to_str().expect("fixture path is UTF-8"),
    ]);

    assert!(output.status.success());
    let text = String::from_utf8(output.stdout).expect("text is UTF-8");
    assert!(text.contains("asus::kbd_backlight: driver=asus brightness=2/3 trigger=none"));
    assert!(text.contains("Candidates are observations only; none was selected."));
}

#[test]
fn devices_reports_no_candidates_as_an_empty_inventory() {
    let root = fixture("led");
    let output = run(&[
        "devices",
        "--json",
        "--sysfs-root",
        root.to_str().expect("fixture path is UTF-8"),
    ]);

    assert!(output.status.success());
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(json["candidates"], serde_json::json!([]));
}

#[test]
fn devices_reports_root_errors_on_stderr_with_a_failure_exit() {
    let root = fixture("absent-led-class");
    let output = run(&[
        "devices",
        "--json",
        "--sysfs-root",
        root.to_str().expect("fixture path is UTF-8"),
    ]);

    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(!output.stderr.is_empty());
}

#[test]
fn rejects_legacy_device_option_combined_with_a_subcommand() {
    let output = run(&["--device", "sda", "devices"]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr).contains("cannot be combined"));
}

#[test]
fn help_keeps_the_legacy_device_option_and_documents_devices() {
    let output = run(&["--help"]);
    assert!(output.status.success());
    let help = String::from_utf8(output.stdout).expect("help is UTF-8");
    assert!(help.contains("--device"));
    assert!(help.contains("devices"));
}
