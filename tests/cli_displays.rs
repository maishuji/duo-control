use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
#[cfg(feature = "experimental-display-writes")]
use std::process::Child;
use std::process::{Command, Output};
use std::sync::atomic::{AtomicUsize, Ordering};

// These fixtures launch real detached processes that share the display mutation lock.
#[cfg(feature = "experimental-display-writes")]
static DISPLAY_TRIAL: std::sync::Mutex<()> = std::sync::Mutex::new(());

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
            "scale": 1.0,
            "rotation": 1,
            "replicationSource": 0,
            "followPreferredMode": false,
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
            "scale": 1.0,
            "rotation": 1,
            "replicationSource": 0,
            "followPreferredMode": false,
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
            "scale": 1.0,
            "rotation": 1,
            "replicationSource": 0,
            "followPreferredMode": false,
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
    assert_eq!(outputs[0]["scale"], 1.0);
    assert_eq!(outputs[0]["rotation"], 1);
    assert_eq!(outputs[0]["replication_source"], 0);
    assert_eq!(outputs[0]["follow_preferred_mode"], false);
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
    assert!(text.contains("scale=1"));
    assert!(text.contains("rotation=1"));
    assert!(text.contains("replication_source=0"));
    assert!(text.contains("follow_preferred_mode=false"));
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

#[cfg(not(feature = "experimental-display-writes"))]
#[test]
fn default_cli_omits_display_disable() {
    let help = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .arg("--help")
        .output()
        .expect("CLI starts");
    assert!(help.status.success());
    assert!(!String::from_utf8_lossy(&help.stdout).contains("display-disable"));

    let invocation = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .arg("display-disable")
        .output()
        .expect("CLI starts");
    assert!(!invocation.status.success());
    assert!(String::from_utf8_lossy(&invocation.stderr).contains("unrecognized subcommand"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_help_hides_internal_worker_and_has_no_worker_path_option() {
    let root_help = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .arg("--help")
        .output()
        .expect("CLI starts");
    assert!(root_help.status.success());
    let root_help = String::from_utf8(root_help.stdout).expect("help is UTF-8");
    assert!(!root_help.contains("display-watchdog"));

    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(["display-disable", "--help"])
        .output()
        .expect("CLI starts");

    assert!(output.status.success());
    let help = String::from_utf8(output.stdout).expect("help is UTF-8");
    assert!(help.contains("--experimental-display-write"));
    assert!(help.contains("--after-seconds"));
    assert!(!help.contains("--watchdog-program"));
}

#[test]
fn cli_version_comes_from_the_cargo_package() {
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .arg("--version")
        .output()
        .expect("CLI starts");

    assert!(output.status.success());
    assert_eq!(
        String::from_utf8(output.stdout).expect("version is UTF-8"),
        format!("duo-control {}\n", env!("CARGO_PKG_VERSION"))
    );
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_requires_opt_in_and_rejects_delays_above_sixty_seconds() {
    let fake = FakeKScreen::new("");
    let missing_opt_in = fake.run(&["display-disable", "--output", "DisplayPort-0"]);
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
        "--experimental-display-write",
    ]);
    assert!(!excessive_delay.status.success());
    assert!(String::from_utf8_lossy(&excessive_delay.stderr).contains("1..=60"));
}

#[cfg(feature = "experimental-display-writes")]
struct ParentProcessGuard {
    child: Option<Child>,
    release_disable: PathBuf,
}

#[cfg(feature = "experimental-display-writes")]
impl ParentProcessGuard {
    fn new(child: Child, release_disable: PathBuf) -> Self {
        Self {
            child: Some(child),
            release_disable,
        }
    }

    fn kill_and_reap(&mut self) {
        if let Some(mut child) = self.child.take() {
            child.kill().expect("kill display parent");
            child.wait().expect("reap killed display parent");
        }
    }
}

#[cfg(feature = "experimental-display-writes")]
impl Drop for ParentProcessGuard {
    fn drop(&mut self) {
        let _ = fs::write(&self.release_disable, b"release");
        if let Some(mut child) = self.child.take() {
            if matches!(child.try_wait(), Ok(None)) {
                let _ = child.kill();
            }
            let _ = child.wait();
        }
    }
}

#[cfg(feature = "experimental-display-writes")]
fn wait_for_contents(
    path: &std::path::Path,
    expected: &[u8],
    timeout: std::time::Duration,
) -> bool {
    let deadline = std::time::Instant::now() + timeout;
    while std::time::Instant::now() < deadline {
        if matches!(fs::read(path), Ok(contents) if contents == expected) {
            return true;
        }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    matches!(fs::read(path), Ok(contents) if contents == expected)
}

#[cfg(feature = "experimental-display-writes")]
fn install_transactional_kscreen(
    fake: &FakeKScreen,
    disable_exit: i32,
    restored_layout: &str,
) -> PathBuf {
    let state = fake.root.join("state.json");
    let disabled = fake.root.join("disabled.json");
    let restored = fake.root.join("restored.json");
    let calls = fake.root.join("calls.log");
    let executable = fake.bin.join("kscreen-doctor");
    let disabled_json = KSCREEN_JSON.replacen("\"enabled\": true", "\"enabled\": false", 1);
    fs::write(&state, KSCREEN_JSON).expect("write initial layout");
    fs::write(&disabled, disabled_json).expect("write disabled layout");
    fs::write(&restored, restored_layout).expect("write restoration result");
    let quote =
        |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
    let script = format!(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> {calls}\nif [ \"$1\" = --json ] && [ \"$#\" -eq 1 ]; then cat {state}; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.disable ] && [ \"$#\" -eq 1 ]; then cp {disabled} {state}; exit {disable_exit}; fi\nif [ \"$1\" = output.DisplayPort-0.mode.mode-lower ] && [ \"$2\" = output.DisplayPort-0.position.0,2400 ] && [ \"$3\" = output.DisplayPort-0.enable ] && [ \"$#\" -eq 3 ]; then cp {restored} {state}; exit 0; fi\necho unexpected KScreen call >&2\nexit 64\n",
        calls = quote(&calls),
        state = quote(&state),
        disabled = quote(&disabled),
        restored = quote(&restored),
    );
    fs::write(&executable, script).expect("write fake KScreen behavior");
    fs::set_permissions(&executable, fs::Permissions::from_mode(0o755))
        .expect("make fake KScreen helper executable");
    state
}

#[cfg(feature = "experimental-display-writes")]
fn install_blocking_disable_kscreen(fake: &FakeKScreen) -> (PathBuf, PathBuf, Vec<u8>) {
    let state = fake.root.join("state.json");
    let disabled = fake.root.join("disabled.json");
    let restored = fake.root.join("restored.json");
    let disable_started = fake.root.join("disable-started");
    let release_disable = fake.root.join("release-disable");
    let executable = fake.bin.join("kscreen-doctor");
    let disabled_json = KSCREEN_JSON.replacen("\"enabled\": true", "\"enabled\": false", 1);
    fs::write(&state, KSCREEN_JSON).expect("write initial layout");
    fs::write(&disabled, &disabled_json).expect("write disabled layout");
    fs::write(&restored, KSCREEN_JSON).expect("write restored layout");
    let quote =
        |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
    let script = format!(
        "#!/bin/sh\nif [ \"$1\" = --json ] && [ \"$#\" -eq 1 ]; then cat {state}; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.disable ] && [ \"$#\" -eq 1 ]; then cp {disabled} {state}; printf started > {disable_started}; while [ ! -f {release_disable} ]; do sleep 0.01; done; exit 0; fi\nif [ \"$3\" = output.DisplayPort-0.enable ]; then cp {restored} {state}; exit 0; fi\nexit 64\n",
        state = quote(&state),
        disabled = quote(&disabled),
        disable_started = quote(&disable_started),
        release_disable = quote(&release_disable),
        restored = quote(&restored),
    );
    fs::write(&executable, script).expect("write blocking fake KScreen behavior");
    fs::set_permissions(&executable, fs::Permissions::from_mode(0o755))
        .expect("make fake KScreen helper executable");
    (state, release_disable, disabled_json.into_bytes())
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_self_relaunches_and_completes_the_full_fake_transaction() {
    let _trial = DISPLAY_TRIAL.lock().unwrap();
    let fake = FakeKScreen::new("");
    let state = install_transactional_kscreen(&fake, 0, KSCREEN_JSON);

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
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
    let calls = fs::read_to_string(fake.root.join("calls.log")).expect("read KScreen calls");
    assert!(calls.contains("output.DisplayPort-0.disable"));
    assert!(calls.contains(
        "output.DisplayPort-0.mode.mode-lower output.DisplayPort-0.position.0,2400 output.DisplayPort-0.enable"
    ));
    assert!(String::from_utf8_lossy(&output.stderr).contains("completed successfully"));
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn detached_self_worker_restores_after_abrupt_parent_death() {
    let _trial = DISPLAY_TRIAL.lock().unwrap();
    let fake = FakeKScreen::new("");
    let (state, release_disable, disabled_json) = install_blocking_disable_kscreen(&fake);
    let path = format!("{}:/usr/bin:/bin", fake.bin.display());
    let parent = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args([
            "display-disable",
            "--output",
            "DisplayPort-0",
            "--after-seconds",
            "1",
            "--experimental-display-write",
        ])
        .env("PATH", path)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .expect("start display parent");
    let mut parent = ParentProcessGuard::new(parent, release_disable.clone());

    assert!(
        wait_for_contents(&state, &disabled_json, std::time::Duration::from_secs(5)),
        "worker did not reach the disabled boundary"
    );
    parent.kill_and_reap();
    use std::os::linux::net::SocketAddrExt;
    use std::os::unix::net::{SocketAddr, UnixDatagram};
    let address = SocketAddr::from_abstract_name(b"duo-control.lower-screen-power").unwrap();
    assert_eq!(
        UnixDatagram::bind_addr(&address).unwrap_err().kind(),
        std::io::ErrorKind::AddrInUse
    );
    fs::write(&release_disable, b"release").expect("release fake disable command");

    assert!(
        wait_for_contents(
            &state,
            KSCREEN_JSON.as_bytes(),
            std::time::Duration::from_secs(5)
        ),
        "detached worker did not restore after parent death"
    );
    // The state file changes just before the worker verifies recovery and exits.
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    while UnixDatagram::unbound()
        .unwrap()
        .connect_addr(&address)
        .is_ok()
    {
        assert!(
            std::time::Instant::now() < deadline,
            "worker retained display lock"
        );
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_failure_runs_guarded_recovery_in_the_worker() {
    let _trial = DISPLAY_TRIAL.lock().unwrap();
    let fake = FakeKScreen::new("");
    let state = install_transactional_kscreen(&fake, 7, KSCREEN_JSON);

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
        "--experimental-display-write",
    ]);

    assert!(!output.status.success());
    assert_eq!(
        fs::read(&state).expect("read recovered layout"),
        KSCREEN_JSON.as_bytes()
    );
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("disable-command-failed"), "{stderr}");
    assert!(stderr.contains("recovery=restored"), "{stderr}");
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_rejects_a_parsed_layout_field_mismatch_after_restore() {
    let _trial = DISPLAY_TRIAL.lock().unwrap();
    let fake = FakeKScreen::new("");
    let mismatched = KSCREEN_JSON.replacen("\"y\": 0", "\"y\": 1", 1);
    let state = install_transactional_kscreen(&fake, 0, &mismatched);

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
        "--experimental-display-write",
    ]);

    assert!(!output.status.success());
    assert_eq!(
        fs::read(&state).expect("read mismatched layout"),
        mismatched.as_bytes()
    );
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("restore-layout-mismatch"), "{stderr}");
    assert!(stderr.contains("recovery=failed"), "{stderr}");
}

#[cfg(feature = "experimental-display-writes")]
#[test]
fn display_disable_rejects_a_scale_mismatch_after_restore() {
    let _trial = DISPLAY_TRIAL.lock().unwrap();
    let fake = FakeKScreen::new("");
    let mismatched = KSCREEN_JSON.replacen("\"scale\": 1.0", "\"scale\": 1.25", 1);
    let state = install_transactional_kscreen(&fake, 0, &mismatched);

    let output = fake.run_with_system_path(&[
        "display-disable",
        "--output",
        "DisplayPort-0",
        "--after-seconds",
        "1",
        "--experimental-display-write",
    ]);

    assert!(!output.status.success());
    assert_eq!(
        fs::read(&state).expect("read mismatched layout"),
        mismatched.as_bytes()
    );
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("restore-layout-mismatch"), "{stderr}");
    assert!(stderr.contains("recovery=failed"), "{stderr}");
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

#[test]
fn displays_rejects_invalid_layout_fields() {
    let cases = [
        ("\"scale\": 1.0", "\"scale\": 0.0", "scale"),
        ("\"rotation\": 1", "\"rotation\": -1", "rotation"),
        ("\"rotation\": 1", "\"rotation\": 3", "rotation"),
        (
            "\"replicationSource\": 0",
            "\"replicationSource\": -1",
            "replicationSource",
        ),
        (
            "\"replicationSource\": 0",
            "\"replicationSource\": 2147483648",
            "replicationSource",
        ),
        (
            "\"followPreferredMode\": false",
            "\"followPreferredMode\": \"false\"",
            "followPreferredMode",
        ),
    ];

    for (valid, invalid, field) in cases {
        let json = KSCREEN_JSON.replacen(valid, invalid, 1);
        let fake = FakeKScreen::new(&format!("printf '%s' '{json}'"));
        let output = fake.run(&["displays", "--json"]);

        assert!(!output.status.success(), "accepted invalid {field}");
        assert!(output.stdout.is_empty());
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains(field), "{stderr}");
    }
}

#[test]
fn displays_accepts_defined_kscreen_6_flipped_rotation() {
    let json = KSCREEN_JSON.replacen("\"rotation\": 1", "\"rotation\": 128", 1);
    let fake = FakeKScreen::new(&format!("printf '%s' '{json}'"));
    let output = fake.run(&["displays", "--json"]);

    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["outputs"][0]["rotation"], 128);
}

#[test]
fn displays_rejects_missing_layout_fields() {
    for field in [
        "scale",
        "rotation",
        "replicationSource",
        "followPreferredMode",
    ] {
        let mut json: serde_json::Value =
            serde_json::from_str(KSCREEN_JSON).expect("valid KScreen fixture");
        json["outputs"][0]
            .as_object_mut()
            .expect("output object")
            .remove(field);
        let fake = FakeKScreen::new(&format!("printf '%s' '{json}'"));
        let output = fake.run(&["displays", "--json"]);

        assert!(!output.status.success(), "accepted missing {field}");
        assert!(output.stdout.is_empty());
        let stderr = String::from_utf8_lossy(&output.stderr);
        assert!(stderr.contains(field), "{stderr}");
    }
}
