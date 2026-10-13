#![cfg(feature = "packaged-helper-paths")]

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::process::Command;

fn fixture_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/display_helpers")
        .join(name)
}

#[test]
fn packaged_displays_uses_compiled_helper_instead_of_runtime_path() {
    let root = std::env::temp_dir().join(format!(
        "duo-control-packaged-display-paths-{}",
        std::process::id()
    ));
    let bin = root.join("bin");
    fs::create_dir_all(&bin).expect("create temporary PATH directory");
    let path_helper = bin.join("kscreen-doctor");
    fs::copy(fixture_path("kscreen-doctor"), &path_helper).expect("copy shadow helper");
    fs::set_permissions(&path_helper, fs::Permissions::from_mode(0o755))
        .expect("make shadow helper executable");

    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args(["displays", "--json"])
        .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
        .env("DUO_KSCREEN_FIXTURE", fixture_path("layout.json"))
        .output()
        .expect("start CLI");

    let _ = fs::remove_dir_all(&root);
    assert!(
        output.status.success(),
        "runtime PATH helper was selected: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let value: serde_json::Value = serde_json::from_slice(&output.stdout).expect("valid JSON");
    assert_eq!(value["outputs"][0]["name"], "eDP");
}
