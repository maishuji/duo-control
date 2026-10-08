use rust_cli_tool::backlight::BrightnessError;
use rust_cli_tool::backlight::sysfs::{
    LedReadError, TriggerState, inventory_keyboard_led_candidates,
};
use std::io::ErrorKind;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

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
    assert!(evidence[0].usb_interface.is_err());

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
fn reports_usb_device_and_interface_attributes_as_observations() {
    let (temp_root, class_root) = usb_keyboard_fixture();
    let evidence = inventory_keyboard_led_candidates(&class_root).expect("inventory root");
    let usb = evidence[0]
        .usb_interface
        .as_ref()
        .expect("USB interface evidence");

    assert_eq!(usb.vendor_id, "0b05");
    assert_eq!(usb.product_id, "19b6");
    assert_eq!(usb.interface_class, "03");
    assert_eq!(usb.interface_subclass, "01");
    assert_eq!(usb.interface_protocol, "01");

    std::fs::remove_dir_all(temp_root).expect("remove fixture");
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

fn usb_keyboard_fixture() -> (PathBuf, PathBuf) {
    static NEXT_ID: AtomicUsize = AtomicUsize::new(0);
    let root = std::env::temp_dir().join(format!(
        "rust-cli-tool-usb-inventory-{}-{}",
        std::process::id(),
        NEXT_ID.fetch_add(1, Ordering::Relaxed)
    ));
    let class_root = root.join("class/leds");
    let led = class_root.join("asus::kbd_backlight");
    let usb_device = root.join("devices/usb1/1-3");
    let usb_interface = usb_device.join("1-3:1.0");
    let hid_device = usb_interface.join("0003:0B05:19B6.0001");
    std::fs::create_dir_all(&led).expect("create LED fixture");
    std::fs::create_dir_all(&hid_device).expect("create HID fixture");
    std::fs::write(usb_device.join("idVendor"), "0b05\n").expect("write vendor ID");
    std::fs::write(usb_device.join("idProduct"), "19b6\n").expect("write product ID");
    std::fs::write(usb_interface.join("bInterfaceClass"), "03\n").expect("write interface class");
    std::fs::write(usb_interface.join("bInterfaceSubClass"), "01\n")
        .expect("write interface subclass");
    std::fs::write(usb_interface.join("bInterfaceProtocol"), "01\n")
        .expect("write interface protocol");
    std::os::unix::fs::symlink(&hid_device, led.join("device")).expect("link HID device");
    std::fs::write(led.join("brightness"), "2\n").expect("write brightness");
    std::fs::write(led.join("max_brightness"), "3\n").expect("write maximum");
    std::fs::write(led.join("trigger"), "[none] timer\n").expect("write trigger");
    (root, class_root)
}
