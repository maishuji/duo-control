use rust_cli_tool::backlight::sysfs::list_keyboard_led_candidates;
use std::io::ErrorKind;
use std::path::PathBuf;

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

#[test]
fn lists_all_plausible_keyboard_led_names_in_stable_order_without_selecting() {
    let names = list_keyboard_led_candidates(&fixture("led_candidates")).expect("read fixture");
    assert_eq!(names, ["asus::kbd_backlight", "vendor::kbd_backlight"]);
}

#[test]
fn does_not_treat_other_leds_or_near_matches_as_keyboard_candidates() {
    let names = list_keyboard_led_candidates(&fixture("led")).expect("read fixture");
    assert!(names.is_empty());
}

#[test]
fn reports_missing_led_class_instead_of_treating_it_as_empty() {
    let error = list_keyboard_led_candidates(&fixture("missing-led-class"))
        .expect_err("missing class is a read error");
    assert_eq!(error.kind(), ErrorKind::NotFound);
}
