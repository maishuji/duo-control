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
fn on_selects_maximum_when_currently_off_without_remembering_a_level() {
    for max in [1, 3, u32::MAX] {
        let range = BrightnessRange::new(max).expect("positive max must be usable");
        let target = range
            .target_for_on(0)
            .expect("off is a valid observed level");
        assert_eq!(target.value(), max);
        assert_eq!(
            range
                .target_for_on(target.value())
                .expect("on again must be valid"),
            target
        );
    }
}

#[test]
fn on_preserves_a_nonzero_observed_level() {
    let range = BrightnessRange::new(3).expect("positive max must be usable");
    assert_eq!(
        range
            .target_for_on(2)
            .expect("valid observed level")
            .value(),
        2
    );
    assert_eq!(
        range
            .target_for_on(3)
            .expect("valid observed level")
            .value(),
        3
    );
}

#[test]
fn on_refuses_out_of_range_observed_state() {
    let range = BrightnessRange::new(3).expect("positive max must be usable");
    assert_eq!(
        range.target_for_on(4),
        Err(BrightnessError::OutOfRange {
            requested: 4,
            max: 3,
        })
    );
}

#[test]
fn off_always_targets_zero() {
    for max in [1, 3, u32::MAX] {
        let range = BrightnessRange::new(max).expect("positive max must be usable");
        assert_eq!(range.target_for_off().value(), 0);
    }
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
