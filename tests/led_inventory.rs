use rust_cli_tool::backlight::BrightnessError;
use rust_cli_tool::backlight::sysfs::{
    LedReadError, TriggerState, inventory_keyboard_led_candidates,
};
use std::io::ErrorKind;
use std::path::PathBuf;

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

#[test]
fn inventories_all_candidates_without_choosing_or_hiding_partial_errors() {
    let evidence = inventory_keyboard_led_candidates(&fixture("led_candidates"))
        .expect("class directory is readable");
    assert_eq!(evidence.len(), 2);
    assert_eq!(evidence[0].name, "asus::kbd_backlight");
    assert_eq!(
        evidence[0].driver.as_ref().expect("resolved driver"),
        "asus"
    );
    let level = evidence[0].level.as_ref().expect("valid level");
    assert_eq!((level.observed.value(), level.max), (2, 3));
    assert_eq!(
        evidence[0].trigger.as_ref().expect("trigger read"),
        &TriggerState::Active("none".to_owned())
    );

    assert_eq!(evidence[1].name, "vendor::kbd_backlight");
    assert!(matches!(evidence[1].driver, Err(ref error) if error.kind() == ErrorKind::NotFound));
    assert!(matches!(
        evidence[1].level,
        Err(LedReadError::InvalidRange(
            BrightnessError::UnsupportedRange
        ))
    ));
    assert_eq!(
        evidence[1].trigger.as_ref().expect("trigger read"),
        &TriggerState::Active("timer".to_owned())
    );
}

#[test]
fn a_readable_root_with_no_candidates_is_not_an_io_error() {
    assert!(
        inventory_keyboard_led_candidates(&fixture("led"))
            .expect("read root")
            .is_empty()
    );
}

#[test]
fn a_missing_class_directory_is_not_reported_as_empty() {
    let error = inventory_keyboard_led_candidates(&fixture("absent-led-class"))
        .expect_err("missing class must be visible");
    assert_eq!(error.kind(), ErrorKind::NotFound);
}
