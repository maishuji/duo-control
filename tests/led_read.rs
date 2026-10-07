use rust_cli_tool::backlight::BrightnessError;
use rust_cli_tool::backlight::sysfs::{LedReadError, read_led};
use std::path::PathBuf;

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/led")
        .join(name)
}

#[test]
fn reads_native_status_from_an_explicit_led_directory() {
    let status = read_led(&fixture("valid")).expect("fixture is readable");
    assert_eq!(status.observed.value(), 2);
    assert_eq!(status.max, 3);
}

#[test]
fn rejects_an_observation_above_the_reported_maximum() {
    assert!(matches!(
        read_led(&fixture("invalid_level")),
        Err(LedReadError::InvalidLevel(BrightnessError::OutOfRange {
            requested: 4,
            max: 3
        }))
    ));
}

#[test]
fn rejects_an_unusable_maximum() {
    assert!(matches!(
        read_led(&fixture("invalid_max")),
        Err(LedReadError::InvalidRange(
            BrightnessError::UnsupportedRange
        ))
    ));
}

#[test]
fn distinguishes_malformed_numbers_from_missing_attributes() {
    assert!(matches!(
        read_led(&fixture("non_numeric")),
        Err(LedReadError::InvalidNumber("brightness"))
    ));
    assert!(matches!(
        read_led(&fixture("absent")),
        Err(LedReadError::Io {
            attribute: "max_brightness",
            ..
        })
    ));
}
