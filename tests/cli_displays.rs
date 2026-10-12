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

    #[cfg(feature = "experimental-display-writes")]
    fn run_with_system_path(&self, args: &[&str]) -> Output {
        let path = format!("{}:/usr/bin:/bin", self.bin.display());
        Command::new(env!("CARGO_BIN_EXE_duo-control"))
            .args(args)
            .env("PATH", path)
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

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_help_requires_explicit_opt_in_and_a_bounded_duration() {
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(["display-disable", "--help"])
        .output()
        .expect("CLI starts");

    assert!(output.status.success());
    let help = String::from_utf8(output.stdout).expect("help is UTF-8");
    assert!(help.contains("--experimental-display-write"));
    assert!(help.contains("--watchdog-program"));
    assert!(help.contains("--after-seconds"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_requires_opt_in_and_rejects_delays_above_sixty_seconds() {
    let fake = FakeKScreen::new("");
    let watchdog = fake.root.join("watchdog");
    let watchdog = watchdog.to_str().expect("watchdog path is UTF-8");
    let missing_opt_in = fake.run(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--watchdog-program",
        watchdog,
    ]);
    assert!(!missing_opt_in.status.success());
    assert!(
        String::from_utf8_lossy(&missing_opt_in.stderr).contains("--experimental-display-write")
    );

    let excessive_delay = fake.run(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "61",
        "--watchdog-program",
        watchdog,
        "--experimental-display-write",
    ]);
    assert!(!excessive_delay.status.success());
    assert!(String::from_utf8_lossy(&excessive_delay.stderr).contains("1..=60"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_uses_fake_helpers_and_confirms_the_timed_restore() {
    let fake = FakeKScreen::new("");
    let state = fake.root.join("state.json");
    let enabled_state = fake.root.join("enabled.json");
    let disabled_state = fake.root.join("disabled.json");
    let ready = fake.root.join("worker-ready");
    let kscreen = fake.bin.join("kscreen-doctor");
    let worker = fake.root.join("fake-watchdog");
    let disabled_json = KSCREEN_JSON.replacen("\"enabled\": true", "\"enabled\": false", 1);
    fs::write(&state, KSCREEN_JSON).expect("write initial layout");
    fs::write(&enabled_state, KSCREEN_JSON).expect("write restoration layout");
    fs::write(&disabled_state, &disabled_json).expect("write disabled layout");
    let quote =
        |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
    let helper_script = format!(
        "#!/bin/sh\nif [ \"$1\" = --json ]; then cat {}; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.disable ] && [ -f {} ]; then cp {} {}; exit 0; fi\necho unsafe or unexpected KScreen call >&2\nexit 64\n",
        quote(&state),
        quote(&ready),
        quote(&disabled_state),
        quote(&state),
    );
    fs::write(&kscreen, helper_script).expect("write fake KScreen behavior");
    fs::set_permissions(&kscreen, fs::Permissions::from_mode(0o755))
        .expect("make fake KScreen helper executable");
    fs::write(
        &worker,
        format!(
            "#!/bin/sh\nprintf ready > {}\nprintf 'READY\\n'\nsleep 0.1\ncp {} {}\n",
            quote(&ready),
            quote(&enabled_state),
            quote(&state)
        ),
    )
    .expect("write fake watchdog");
    fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
        .expect("make fake watchdog executable");

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
        "--watchdog-program",
        worker.to_str().expect("worker path is UTF-8"),
        "--experimental-display-write",
    ]);

    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert_eq!(
        fs::read(&state).expect("read final layout"),
        KSCREEN_JSON.as_bytes()
    );
    assert!(String::from_utf8_lossy(&output.stderr).contains("completed successfully"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_reports_a_failed_restore_watchdog() {
    let fake = FakeKScreen::new("");
    let state = fake.root.join("state.json");
    let disabled_state = fake.root.join("disabled.json");
    let ready = fake.root.join("worker-ready");
    let kscreen = fake.bin.join("kscreen-doctor");
    let worker = fake.root.join("fake-watchdog");
    let disabled_json = KSCREEN_JSON.replacen("\"enabled\": true", "\"enabled\": false", 1);
    fs::write(&state, KSCREEN_JSON).expect("write initial layout");
    fs::write(&disabled_state, &disabled_json).expect("write disabled layout");
    let quote =
        |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
    let helper_script = format!(
        "#!/bin/sh\nif [ \"$1\" = --json ]; then cat {}; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.disable ] && [ -f {} ]; then cp {} {}; exit 0; fi\necho unexpected KScreen call >&2\nexit 64\n",
        quote(&state),
        quote(&ready),
        quote(&disabled_state),
        quote(&state),
    );
    fs::write(&kscreen, helper_script).expect("write fake KScreen behavior");
    fs::set_permissions(&kscreen, fs::Permissions::from_mode(0o755))
        .expect("make fake KScreen helper executable");
    fs::write(
        &worker,
        format!(
            "#!/bin/sh\nprintf ready > {}\nprintf 'READY\\n'\nexit 7\n",
            quote(&ready)
        ),
    )
    .expect("write failing fake watchdog");
    fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
        .expect("make failing fake watchdog executable");

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
        "--watchdog-program",
        worker.to_str().expect("worker path is UTF-8"),
        "--experimental-display-write",
    ]);

    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("display restore watchdog failed"));
    assert!(stderr.contains("exit status: 7"));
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
