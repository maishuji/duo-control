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
