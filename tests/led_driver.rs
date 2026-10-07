use rust_cli_tool::backlight::sysfs::read_driver_name;
use std::io::ErrorKind;
use std::path::PathBuf;

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/led_driver")
        .join(name)
}

#[test]
fn reports_the_resolved_parent_driver_name_as_evidence() {
    assert_eq!(
        read_driver_name(&fixture("valid")).expect("driver exists"),
        "asus"
    );
}

#[test]
fn rejects_missing_or_dangling_driver_links() {
    for name in ["missing", "broken", "absent"] {
        let error = read_driver_name(&fixture(name)).expect_err("driver is not resolved");
        assert_eq!(error.kind(), ErrorKind::NotFound, "fixture {name}");
    }
}
