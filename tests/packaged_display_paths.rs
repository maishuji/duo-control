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
    assert!(
        value["outputs"]
            .as_array()
            .expect("outputs array")
            .iter()
            .any(|output| output["name"] == "eDP")
    );
}

#[cfg(feature = "packaged-display-writes")]
#[test]
fn packaged_display_disable_uses_compiled_kscreen_and_setsid_paths() {
    let root = std::env::temp_dir().join(format!(
        "duo-control-packaged-display-writes-{}",
        std::process::id()
    ));
    let bin = root.join("bin");
    fs::create_dir_all(&bin).expect("create temporary PATH directory");
    for name in ["kscreen-doctor", "setsid"] {
        let helper = bin.join(name);
        fs::copy(fixture_path("kscreen-doctor"), &helper).expect("copy shadow helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make shadow helper executable");
    }

    let state = root.join("state.json");
    let disabled = root.join("disabled.json");
    let restored = root.join("restored.json");
    let layout = fs::read(fixture_path("layout.json")).expect("read enabled fixture");
    let disabled_layout = String::from_utf8(layout.clone())
        .expect("fixture is UTF-8")
        .replacen(
            "\"name\":\"DisplayPort-0\",\"connected\":true,\"enabled\":true",
            "\"name\":\"DisplayPort-0\",\"connected\":true,\"enabled\":false",
            1,
        );
    fs::write(&state, &layout).expect("write state fixture");
    fs::write(&disabled, disabled_layout).expect("write disabled fixture");
    fs::write(&restored, &layout).expect("write restored fixture");

    let output = Command::new(env!("CARGO_BIN_EXE_duo-control"))
        .args([
            "display-disable",
            "--output",
            "DisplayPort-0",
            "--after-seconds",
            "1",
            "--experimental-display-write",
        ])
        .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
        .env("DUO_KSCREEN_STATE", &state)
        .env("DUO_KSCREEN_DISABLED", &disabled)
        .env("DUO_KSCREEN_RESTORED", &restored)
        .output()
        .expect("start CLI");

    assert!(
        output.status.success(),
        "packaged helper path failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert_eq!(fs::read(&state).expect("read final layout"), layout);
    let _ = fs::remove_dir_all(&root);
}
