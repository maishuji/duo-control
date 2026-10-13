use std::env;
use std::path::Path;

fn main() {
    println!("cargo:rerun-if-env-changed=CARGO_FEATURE_PACKAGED_HELPER_PATHS");
    println!("cargo:rerun-if-env-changed=CARGO_FEATURE_PACKAGED_DISPLAY_WRITES");
    println!("cargo:rerun-if-env-changed=DUO_KSCREEN_DOCTOR_PATH");
    println!("cargo:rerun-if-env-changed=DUO_SETSID_PATH");

    let packaged_helpers = env::var_os("CARGO_FEATURE_PACKAGED_HELPER_PATHS").is_some();
    let packaged_writes = env::var_os("CARGO_FEATURE_PACKAGED_DISPLAY_WRITES").is_some();

    if packaged_writes && !packaged_helpers {
        panic!("packaged-display-writes requires packaged-helper-paths");
    }
    if packaged_writes {
        panic!("packaged-display-writes is not implemented; refusing an unsafe packaged writer");
    }

    let kscreen_path = if packaged_helpers {
        Some(required_absolute_path("DUO_KSCREEN_DOCTOR_PATH"))
    } else {
        None
    };
    let setsid_path = if packaged_writes {
        Some(required_absolute_path("DUO_SETSID_PATH"))
    } else {
        None
    };

    if let Some(path) = kscreen_path {
        println!("cargo:rustc-env=DUO_COMPILED_KSCREEN_DOCTOR_PATH={path}");
    }
    if let Some(path) = setsid_path {
        println!("cargo:rustc-env=DUO_COMPILED_SETSID_PATH={path}");
    }
}

fn required_absolute_path(variable: &str) -> String {
    let value = env::var(variable)
        .unwrap_or_else(|_| panic!("{variable} is required by the selected packaged feature"));
    if value.is_empty() || !Path::new(&value).is_absolute() {
        panic!("{variable} must be a non-empty absolute path");
    }
    value
}
