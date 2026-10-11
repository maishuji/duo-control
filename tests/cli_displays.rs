use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::process::{Command, Output};
use std::sync::atomic::{AtomicUsize, Ordering};

struct FakeKScreen {
    root: PathBuf,
    bin: PathBuf,
}

impl FakeKScreen {
    fn new(script: &str) -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "duo-control-cli-displays-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        let bin = root.join("bin");
        fs::create_dir_all(&bin).expect("create fake executable directory");
        let executable = bin.join("kscreen-doctor");
        fs::write(
            &executable,
            format!(
                "#!/bin/sh\nif [ \"$#\" -ne 1 ] || [ \"$1\" != \"--json\" ]; then exit 64; fi\n{script}\n"
            ),
        )
        .expect("write fake executable");
        fs::set_permissions(&executable, fs::Permissions::from_mode(0o755))
            .expect("make fake executable runnable");
        Self { root, bin }
    }

    fn run(&self, args: &[&str]) -> Output {
        Command::new(env!("CARGO_BIN_EXE_duo-control"))
            .args(args)
            .env("PATH", &self.bin)
            .output()
            .expect("CLI starts")
    }
}

impl Drop for FakeKScreen {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

const KSCREEN_JSON: &str = r#"{
    "outputs": [
        {
            "name": "DisplayPort-0",
            "connected": true,
            "enabled": true,
            "priority": 2,
            "currentModeId": "mode-lower",
            "modes": [{
                "id": "mode-lower",
                "size": {"width": 3840, "height": 1100},
                "refreshRate": 60.02
            }],
            "pos": {"x": 0, "y": 2400}
        },
        {
            "name": "eDP",
            "connected": true,
            "enabled": true,
            "priority": 1,
            "currentModeId": "mode-main",
            "modes": [{
                "id": "mode-main",
                "size": {"width": 3840, "height": 2400},
                "refreshRate": 120.0
            }],
            "pos": {"x": 0, "y": 0}
        },
        {
            "name": "DisplayPort-1",
            "connected": false,
            "enabled": false,
            "priority": 0,
            "currentModeId": "",
            "modes": [],
            "pos": {"x": 0, "y": 0}
        }
    ]
}"#;

#[test]
fn displays_json_reports_outputs_without_selecting_or_claiming_hardware_identity() {
    let fake = FakeKScreen::new(&format!("printf '%s' '{KSCREEN_JSON}'"));
    let output = fake.run(&["displays", "--json"]);

    assert!(output.status.success());
    assert!(output.stderr.is_empty());
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    let outputs = value["outputs"].as_array().expect("outputs array");
    assert_eq!(outputs.len(), 3);
    assert_eq!(outputs[0]["name"], "DisplayPort-0");
    assert_eq!(outputs[0]["connected"].as_bool(), Some(true));
    assert_eq!(outputs[0]["enabled"].as_bool(), Some(true));
    assert_eq!(outputs[0]["primary"].as_bool(), Some(false));
    assert_eq!(outputs[0]["current_mode"]["id"], "mode-lower");
    assert_eq!(outputs[0]["current_mode"]["width"], 3840);
    assert_eq!(outputs[0]["current_mode"]["height"], 1100);
    assert_eq!(outputs[0]["position"]["x"], 0);
    assert_eq!(outputs[0]["position"]["y"], 2400);
    assert_eq!(outputs[1]["name"], "DisplayPort-1");
    assert_eq!(outputs[1]["connected"].as_bool(), Some(false));
    assert_eq!(outputs[2]["name"], "eDP");
    assert_eq!(outputs[2]["primary"].as_bool(), Some(true));
    assert_eq!(outputs[1]["primary"].as_bool(), Some(false));
    assert!(value.get("selected").is_none());
    assert!(value.get("duo_screen").is_none());
    assert!(String::from_utf8_lossy(&output.stdout).contains("60.02"));
}

#[test]
fn displays_text_reports_observations_without_selecting_an_output() {
    let fake = FakeKScreen::new(&format!("printf '%s' '{KSCREEN_JSON}'"));
    let output = fake.run(&["displays"]);

    assert!(output.status.success());
    let text = String::from_utf8(output.stdout).expect("text is UTF-8");
    assert!(text.contains("DisplayPort-0: connected enabled"));
    assert!(text.contains("primary=false"));
    assert!(text.contains("3840x1100"));
    assert!(text.contains("position=0,2400"));
    assert!(text.contains("No output selected; observations only."));
}

#[test]
fn displays_help_documents_read_only_kscreen_inventory() {
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(["displays", "--help"])
        .output()
        .expect("CLI starts");

    assert!(output.status.success());
    let help = String::from_utf8(output.stdout).expect("help is UTF-8");
    assert!(help.contains("read-only KDE KScreen metadata"));
    assert!(help.contains("--json"));
    assert!(!help.contains("--sysfs-root"));
}

#[test]
fn displays_reports_missing_kscreen_helper_as_an_actionable_error() {
    let fake = FakeKScreen::new("");
    fs::remove_file(fake.bin.join("kscreen-doctor")).expect("remove fake executable");
    let output = fake.run(&["displays", "--json"]);

    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr).contains("kscreen-doctor"));
}

#[test]
fn displays_rejects_failed_or_malformed_kscreen_output() {
    let failed = FakeKScreen::new("echo unavailable >&2; exit 7");
    let output = failed.run(&["displays", "--json"]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr).contains("unavailable"));

    let malformed = FakeKScreen::new("printf '%s' '{not-json}'");
    let output = malformed.run(&["displays", "--json"]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr).contains("kscreen-doctor"));
}
