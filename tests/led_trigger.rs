use rust_cli_tool::backlight::sysfs::{TriggerReadError, TriggerState, read_trigger};
use std::io::ErrorKind;
use std::path::PathBuf;

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/led")
        .join(name)
}

#[test]
fn reports_an_explicit_none_trigger_without_confusing_it_with_absence() {
    assert_eq!(
        read_trigger(&fixture("valid")).expect("read trigger"),
        TriggerState::Active("none".to_owned())
    );
    assert_eq!(
        read_trigger(&fixture("invalid_level")).expect("optional trigger is absent"),
        TriggerState::Missing
    );
}

#[test]
fn reports_the_selected_non_none_trigger() {
    assert_eq!(
        read_trigger(&fixture("active_trigger")).expect("read trigger"),
        TriggerState::Active("timer".to_owned())
    );
}

#[test]
fn rejects_trigger_contents_without_an_active_selection() {
    assert!(matches!(
        read_trigger(&fixture("malformed_trigger")),
        Err(TriggerReadError::InvalidFormat)
    ));
    assert!(matches!(
        read_trigger(&fixture("multiple_triggers")),
        Err(TriggerReadError::InvalidFormat)
    ));
}

#[test]
fn a_missing_led_directory_is_an_error_not_a_missing_trigger() {
    assert!(matches!(
        read_trigger(&fixture("absent")),
        Err(TriggerReadError::Io(error)) if error.kind() == ErrorKind::NotFound
    ));
}
