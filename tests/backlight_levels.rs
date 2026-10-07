use rust_cli_tool::backlight::{BrightnessError, BrightnessRange};

#[test]
fn four_level_keyboard_accepts_only_native_levels() {
    let range = BrightnessRange::new(3).expect("a four-level keyboard has a usable range");

    for value in 0..=3 {
        assert_eq!(
            range.validate(value).expect("level must be valid").value(),
            value
        );
    }
    assert_eq!(
        range.validate(4),
        Err(BrightnessError::OutOfRange {
            requested: 4,
            max: 3,
        })
    );
}

#[test]
fn binary_keyboard_accepts_off_and_on_only() {
    let range = BrightnessRange::new(1).expect("a binary keyboard has a usable range");

    assert_eq!(range.validate(0).expect("off must be valid").value(), 0);
    assert_eq!(range.validate(1).expect("on must be valid").value(), 1);
    assert_eq!(
        range.validate(2),
        Err(BrightnessError::OutOfRange {
            requested: 2,
            max: 1,
        })
    );
}

#[test]
fn zero_maximum_is_not_a_usable_keyboard_range() {
    assert_eq!(
        BrightnessRange::new(0),
        Err(BrightnessError::UnsupportedRange)
    );
}

#[test]
fn largest_reported_maximum_does_not_overflow_validation() {
    let range = BrightnessRange::new(u32::MAX).expect("positive max must be usable");
    assert_eq!(
        range
            .validate(u32::MAX)
            .expect("maximum must be valid")
            .value(),
        u32::MAX
    );
}
