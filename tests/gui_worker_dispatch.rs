#![cfg(all(feature = "gui", feature = "experimental-display-writes"))]

use std::process::Command;

#[test]
fn cli_and_gui_worker_modes_reject_zero_delay_before_running_helpers() {
    for binary in [
        env!("CARGO_BIN_EXE_duo-control"),
        env!("CARGO_BIN_EXE_duo-control-gui"),
    ] {
        let output = Command::new(binary)
            .args([
                "__display-watchdog",
                "--experimental-display-write",
                "--output",
                "DisplayPort-0",
                "--mode-id",
                "103",
                "--x",
                "0",
                "--y",
                "2400",
                "--after-ms",
                "0",
                "--nonce",
                "0123456789abcdef0123456789abcdef",
            ])
            .env("GDK_BACKEND", "none")
            .output()
            .expect("run worker preflight");
        assert!(!output.status.success(), "{binary} must reject zero delay");
        let error = String::from_utf8_lossy(&output.stderr);
        assert!(
            error.contains("watchdog delay must be between"),
            "{binary}: {error}"
        );
        assert!(String::from_utf8_lossy(&output.stdout).contains("invalid-request"));
    }
}

#[test]
fn gui_worker_mode_rejects_incomplete_request_before_starting_gtk() {
    let output = Command::new(env!("CARGO_BIN_EXE_duo-control-gui"))
        .arg("__display-watchdog")
        .arg("--experimental-display-write")
        .env("GDK_BACKEND", "none")
        .output()
        .expect("run GUI worker entry");
    assert!(!output.status.success());
    let error = String::from_utf8_lossy(&output.stderr);
    assert!(
        error.contains("--output"),
        "expected worker argument error: {error}"
    );
    assert!(
        !error.contains("GTK"),
        "GTK must not start in worker mode: {error}"
    );
}

#[cfg(feature = "desktop-alpha")]
#[test]
fn shortcut_help_and_errors_do_not_start_gtk() {
    let run = |args: &[&str]| {
        Command::new(env!("CARGO_BIN_EXE_duo-control-gui"))
            .args(args)
            .env("GDK_BACKEND", "none")
            .env("XDG_SESSION_TYPE", "invalid")
            .output()
            .expect("shortcut dispatch")
    };
    let flag = "--screenpad-brightness";
    let help = run(&[flag, "--help"]);
    assert!(help.status.success() && String::from_utf8_lossy(&help.stdout).contains("up|down"));
    for args in [
        &[flag][..],
        &[flag, "UP"],
        &["--SCREENPAD-BRIGHTNESS", "up"],
        &[flag, "up", "extra"],
        &[flag, "235"],
        &["--screenpad-brightness=down"],
        &["--other", flag, "up"],
    ] {
        let output = run(args);
        assert_eq!(output.status.code(), Some(2), "{args:?}");
        assert!(output.stdout.is_empty());
        assert!(String::from_utf8_lossy(&output.stderr).contains("up|down"));
    }
    for direction in ["up", "down"] {
        let output = run(&[flag, direction]);
        assert_eq!(output.status.code(), Some(1));
        assert!(String::from_utf8_lossy(&output.stderr).contains("X11"));
        assert!(output.stdout.is_empty());
    }
}
