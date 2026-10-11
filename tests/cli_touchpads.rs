use std::fs;
use std::path::PathBuf;
use std::process::{Command, Output};
use std::sync::atomic::{AtomicUsize, Ordering};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "duo-control-cli-touchpads-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).expect("create fixture root");
        Self(path)
    }

    fn touchpad(&self, input: &str, hid: Option<&str>) {
        let path = self.0.join(input);
        fs::create_dir_all(path.join("device")).expect("create input fixture");
        fs::write(path.join("name"), "ASUE140F:00 04F3:31F7 Touchpad\n").expect("write input name");
        if let Some(hid) = hid {
            fs::write(path.join("device/uevent"), hid).expect("write HID metadata");
        }
    }

    fn run(&self, json: bool) -> Output {
        let mut command = Command::new(env!("CARGO_BIN_EXE_duo-control"));
        command.arg("touchpads").arg("--sysfs-root").arg(&self.0);
        if json {
            command.arg("--json");
        }
        command.output().expect("CLI starts")
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

const HID: &str = "DRIVER=hid-multitouch\nHID_NAME=ASUE140F:00 04F3:31F7\nHID_ID=0018:000004F3:000031F7\nHID_UNIQ=private-serial\n";

#[test]
fn touchpads_json_reports_identity_without_claiming_numberpad_state() {
    let fixture = Fixture::new();
    fixture.touchpad("input20", Some(HID));
    let output = fixture.run(true);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(output.stderr.is_empty());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["candidates"].as_array().expect("candidates").len(), 1);
    let candidate = &value["candidates"][0];
    assert_eq!(candidate["input"], "input20");
    assert_eq!(candidate["name"], "ASUE140F:00 04F3:31F7 Touchpad");
    assert_eq!(candidate["hid"]["status"], "ok");
    assert_eq!(candidate["hid"]["name"], "ASUE140F:00 04F3:31F7");
    assert_eq!(candidate["hid"]["id"], "0018:000004F3:000031F7");
    assert_eq!(candidate["hid"]["driver"], "hid-multitouch");
    assert_eq!(candidate["numberpad"], "unverified");
    assert_eq!(value["unreadable_inputs"], serde_json::json!([]));
    assert!(value.get("selected").is_none());
    assert!(candidate.get("enabled").is_none());
    assert!(!String::from_utf8_lossy(&output.stdout).contains("private-serial"));
    assert_eq!(
        fs::read_to_string(fixture.0.join("input20/device/uevent")).expect("metadata remains"),
        HID
    );
}

#[test]
fn touchpads_text_explains_the_name_heuristic_and_unverified_numberpad() {
    let fixture = Fixture::new();
    fixture.touchpad("input20", Some(HID));
    let output = fixture.run(false);
    assert!(output.status.success());
    let text = String::from_utf8(output.stdout).expect("UTF-8 output");
    assert!(text.contains("ASUE140F:00 04F3:31F7 Touchpad"));
    assert!(text.contains("hid-multitouch"));
    assert!(text.contains("NumberPad support/state is unverified"));
    assert!(text.contains("No device selected"));
}

#[test]
fn touchpads_returns_an_empty_inventory_when_no_names_match() {
    let fixture = Fixture::new();
    let output = fixture.run(true);
    assert!(output.status.success());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["candidates"], serde_json::json!([]));
    assert_eq!(value["unreadable_inputs"], serde_json::json!([]));
}

#[test]
fn touchpads_preserves_candidate_local_hid_errors() {
    let fixture = Fixture::new();
    fixture.touchpad("input20", None);
    let output = fixture.run(true);
    assert!(output.status.success());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["candidates"].as_array().expect("candidates").len(), 1);
    assert_eq!(value["candidates"][0]["hid"]["status"], "error");
    assert_eq!(value["candidates"][0]["hid"]["kind"], "not_found");
}

#[test]
fn touchpads_reports_unreadable_names_instead_of_silently_dropping_inputs() {
    let fixture = Fixture::new();
    fs::create_dir(fixture.0.join("input20")).expect("create unreadable input");
    let output = fixture.run(true);
    assert!(output.status.success());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["candidates"], serde_json::json!([]));
    assert_eq!(
        value["unreadable_inputs"].as_array().expect("issues").len(),
        1
    );
    assert_eq!(value["unreadable_inputs"][0]["input"], "input20");
    assert_eq!(value["unreadable_inputs"][0]["kind"], "not_found");
}

#[test]
fn touchpads_root_errors_are_nonzero_and_reported_on_stderr() {
    let fixture = Fixture::new();
    let missing = fixture.0.join("missing");
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(["touchpads", "--json", "--sysfs-root"])
        .arg(&missing)
        .output()
        .expect("CLI starts");
    assert_eq!(output.status.code(), Some(1));
    assert!(output.stdout.is_empty());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.starts_with("error:"));
    assert!(stderr.contains(missing.to_str().expect("UTF-8 fixture path")));
    assert!(!stderr.contains("unrecognized subcommand"));
}

#[test]
fn help_documents_read_only_touchpad_discovery() {
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .arg("--help")
        .output()
        .expect("CLI starts");
    assert!(output.status.success());
    assert!(String::from_utf8_lossy(&output.stdout).contains("touchpads"));
}

#[test]
fn touchpads_json_keeps_mixed_evidence_and_errors_in_deterministic_order() {
    let fixture = Fixture::new();
    fixture.touchpad(
        "input2",
        Some(&HID.replace("0018:000004F3:000031F7", "invalid")),
    );
    fixture.touchpad("input10", Some(HID));
    fs::create_dir(fixture.0.join("input3")).expect("create input without name");
    let output = fixture.run(true);
    assert!(output.status.success());
    assert!(output.stderr.is_empty());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(
        value,
        serde_json::json!({
            "candidates": [
                {
                    "input": "input10",
                    "name": "ASUE140F:00 04F3:31F7 Touchpad",
                    "hid": {
                        "status": "ok",
                        "name": "ASUE140F:00 04F3:31F7",
                        "id": "0018:000004F3:000031F7",
                        "driver": "hid-multitouch"
                    },
                    "numberpad": "unverified"
                },
                {
                    "input": "input2",
                    "name": "ASUE140F:00 04F3:31F7 Touchpad",
                    "hid": { "status": "error", "kind": "invalid_data" },
                    "numberpad": "unverified"
                }
            ],
            "unreadable_inputs": [{ "input": "input3", "kind": "not_found" }]
        })
    );
}
