use std::process::{Command, Output};

fn run(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(args)
        .output()
        .expect("CLI binary starts")
}

#[test]
fn brightness_write_requires_experimental_opt_in_and_emits_stable_json() {
    let output = run(&["brightness", "set", "2", "--json"]);

    assert_eq!(output.status.code(), Some(2));
    assert!(output.stderr.is_empty());
    let json: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(json["status"], "error");
    assert_eq!(json["kind"], "experimental_opt_in_required");
}

#[test]
fn brightness_write_does_not_accept_a_sysfs_root_override() {
    let output = run(&[
        "brightness",
        "set",
        "2",
        "--experimental-write",
        "--sysfs-root",
        "/tmp/fixture",
    ]);

    assert!(!output.status.success());
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("unexpected argument '--sysfs-root'"));
}

#[test]
fn brightness_help_describes_the_experimental_guard() {
    let output = run(&["brightness", "--help"]);
    assert!(output.status.success());
    let help = String::from_utf8(output.stdout).expect("help is UTF-8");
    assert!(help.contains("--experimental-write"));
    assert!(!help.contains("--sysfs-root"));
}
