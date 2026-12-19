use std::path::Path;
use std::process::{Command, Output};
use std::sync::atomic::{AtomicUsize, Ordering};

fn compile_guards(features: &[&str]) -> Output {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let directory = std::env::temp_dir().join(format!(
        "duo-package-guards-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir(&directory).expect("create compiler output directory");
    let mut command = Command::new(std::env::var_os("RUSTC").unwrap_or_else(|| "rustc".into()));
    command.args(["--crate-type=lib", "--emit=metadata", "--edition=2021"]);
    command.arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("src/package_guards.rs"));
    command.arg("-o").arg(directory.join("guard.rmeta"));
    for feature in features {
        command.arg("--cfg").arg(format!("feature=\"{feature}\""));
    }
    let output = command
        .output()
        .expect("run compiler on dependency-free guard");
    std::fs::remove_dir_all(directory).expect("remove compiler output directory");
    output
}

#[test]
fn packaged_gui_rejects_writer_or_trial_cfg_even_outside_cargo_feature_graph() {
    for forbidden in [
        "experimental-writes",
        "experimental-display-writes",
        "experimental-screenpad-brightness",
        "experimental-numberpad-writes",
        "experimental-touch-routing",
        "experimental-display-power",
        "desktop-alpha",
        "packaged-display-writes",
    ] {
        let output = compile_guards(&["packaged-gui-read-only", forbidden]);
        assert!(!output.status.success(), "must reject {forbidden}");
        assert!(
            String::from_utf8_lossy(&output.stderr).contains("packaged GUI must remain read-only"),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}

#[test]
fn package_guard_preserves_read_only_package_and_separate_experimental_builds() {
    for features in [
        vec![],
        vec!["gui", "packaged-gui-read-only", "packaged-helper-paths"],
        vec!["gui", "experimental-writes"],
    ] {
        let output = compile_guards(&features);
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
}
