use duo_control::backlight::BrightnessRange;
use duo_control::backlight::asusd::{AsusdBackend, AuraTransport, aura_object_path_for_led};
use duo_control::backlight::service::BacklightBackend;
use std::io;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

struct FakeAura {
    supported: Vec<u32>,
    observed: u32,
    writes: Vec<u32>,
    updates_state: bool,
}

impl AuraTransport for FakeAura {
    fn brightness(&mut self) -> io::Result<u32> {
        Ok(self.observed)
    }

    fn supported_brightness(&mut self) -> io::Result<Vec<u32>> {
        Ok(self.supported.clone())
    }

    fn set_brightness(&mut self, value: u32) -> io::Result<()> {
        self.writes.push(value);
        if self.updates_state {
            self.observed = value;
        }
        Ok(())
    }
}

#[test]
fn derives_the_asusd_aura_path_from_the_led_usb_parent() {
    let fixture = fixture();
    assert_eq!(
        aura_object_path_for_led(&fixture.led).expect("derive Aura path"),
        "/xyz/ljones/aura/19b6_2_3"
    );
    fixture.remove();
}

#[test]
fn rejects_non_keyboard_led_names_before_resolving_usb() {
    let fixture = fixture();
    let non_keyboard_led = fixture
        .led
        .parent()
        .expect("LED parent")
        .join("input1::numlock");
    let error = aura_object_path_for_led(&non_keyboard_led).expect_err("not a candidate");
    assert_eq!(error.kind(), io::ErrorKind::InvalidInput);
    fixture.remove();
}

#[test]
fn rejects_leds_for_unapproved_asus_usb_products() {
    let fixture = fixture_with_product("1a30");
    let error = aura_object_path_for_led(&fixture.led).expect_err("unapproved product");
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    fixture.remove();
}

#[test]
fn rejects_leds_without_the_asus_hid_driver() {
    let fixture = fixture();
    let hid_device = std::fs::canonicalize(fixture.led.join("device")).expect("HID device");
    let driver = hid_device.join("driver");
    std::fs::remove_file(&driver).expect("remove ASUS driver link");
    let other_driver = fixture.root.join("drivers/other");
    std::fs::create_dir_all(&other_driver).expect("create other driver");
    std::os::unix::fs::symlink(other_driver, driver).expect("link other driver");

    let error = aura_object_path_for_led(&fixture.led).expect_err("unexpected HID driver");
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    fixture.remove();
}

#[test]
fn rejects_leds_without_a_hid_boot_keyboard_interface() {
    let fixture = fixture();
    let hid_device = std::fs::canonicalize(fixture.led.join("device")).expect("HID device");
    let interface = hid_device.parent().expect("USB interface");
    std::fs::write(interface.join("bInterfaceProtocol"), "00\n")
        .expect("change interface protocol");

    let error = aura_object_path_for_led(&fixture.led).expect_err("unexpected USB interface");
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    fixture.remove();
}

#[test]
fn rejects_leds_without_an_asus_usb_parent() {
    let fixture = fixture_with_vendor("1234");
    assert!(aura_object_path_for_led(&fixture.led).is_err());
    fixture.remove();
}

#[test]
fn rejects_hostile_usb_path_components() {
    for (attribute, value) in [
        ("devnum", "2/../../evil"),
        ("devpath", "3/../../evil"),
        ("devnum", "2.3"),
    ] {
        let fixture = fixture();
        let device = fixture.root.join("devices/usb1/1-4");
        std::fs::write(device.join(attribute), value).expect("write hostile USB attribute");
        let error = aura_object_path_for_led(&fixture.led).expect_err("hostile path rejected");
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        fixture.remove();
    }
}

#[test]
fn reports_asusd_brightness_and_supported_native_range() {
    let fixture = fixture();
    let mut backend = AsusdBackend::from_transport(
        FakeAura {
            supported: vec![0, 1, 2, 3],
            observed: 2,
            writes: Vec::new(),
            updates_state: true,
        },
        &fixture.led,
    )
    .expect("contiguous supported levels");

    assert_eq!(backend.max_brightness(), 3);
    assert_eq!(
        BacklightBackend::read_level(&mut backend).expect("read brightness"),
        2
    );
    fixture.remove();
}

#[test]
fn rejects_an_invalid_asusd_brightness_set() {
    for supported in [vec![], vec![1, 2, 3], vec![0, 1, 3], vec![0, 1, 1, 2]] {
        let fixture = fixture();
        assert!(
            AsusdBackend::from_transport(
                FakeAura {
                    supported,
                    observed: 0,
                    writes: Vec::new(),
                    updates_state: true,
                },
                &fixture.led,
            )
            .is_err()
        );
        fixture.remove();
    }
}

#[test]
fn refuses_to_write_when_prewrite_brightness_is_out_of_range() {
    let fixture = fixture();
    let mut backend = AsusdBackend::from_transport(
        FakeAura {
            supported: vec![0, 1, 2, 3],
            observed: 4,
            writes: Vec::new(),
            updates_state: true,
        },
        &fixture.led,
    )
    .expect("contiguous supported levels");

    let error = backend
        .write_level(brightness_level(1))
        .expect_err("invalid pre-write state must fail closed");
    assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    assert!(backend.into_transport().writes.is_empty());
    fixture.remove();
}

#[test]
fn refuses_to_write_when_trigger_is_active_or_unknown() {
    let active_trigger_fixture = fixture();
    let mut active_trigger_backend = backend(&active_trigger_fixture);
    std::fs::write(active_trigger_fixture.led.join("trigger"), "none [timer]\n")
        .expect("activate timer fixture");
    assert!(
        active_trigger_backend
            .write_level(brightness_level(0))
            .is_err()
    );
    assert!(active_trigger_backend.into_transport().writes.is_empty());
    active_trigger_fixture.remove();

    let missing_trigger_fixture = fixture();
    let mut missing_trigger_backend = backend(&missing_trigger_fixture);
    std::fs::remove_file(missing_trigger_fixture.led.join("trigger"))
        .expect("remove trigger fixture");
    assert!(
        missing_trigger_backend
            .write_level(brightness_level(0))
            .is_err()
    );
    assert!(missing_trigger_backend.into_transport().writes.is_empty());
    missing_trigger_fixture.remove();
}

#[test]
fn refuses_to_call_asusd_after_the_selected_led_is_removed() {
    let fixture = fixture();
    let mut backend = backend(&fixture);
    std::fs::remove_dir_all(&fixture.led).expect("remove selected LED fixture");

    assert!(backend.write_level(brightness_level(1)).is_err());
    assert!(backend.into_transport().writes.is_empty());
    fixture.remove();
}

#[test]
fn writes_only_through_asusd_when_none_trigger_is_confirmed() {
    let fixture = fixture();
    let mut backend = backend(&fixture);
    let outcome = backend
        .write_level(brightness_level(3))
        .expect("none trigger permits the daemon request");
    assert_eq!(outcome.requested, 3);
    assert_eq!(outcome.observed, 3);
    assert_eq!(backend.into_transport().writes, [3]);
    fixture.remove();
}

#[test]
fn refuses_success_when_a_trigger_changes_during_the_write() {
    let fixture = fixture();
    let mut backend = AsusdBackend::from_transport(
        TriggerSwitchingAura {
            observed: 2,
            trigger: fixture.led.join("trigger"),
        },
        &fixture.led,
    )
    .expect("contiguous supported levels");

    let error = backend
        .write_level(brightness_level(1))
        .expect_err("post-write trigger changed");
    assert_eq!(error.kind(), io::ErrorKind::Other);
    fixture.remove();
}

struct TriggerSwitchingAura {
    observed: u32,
    trigger: PathBuf,
}

impl AuraTransport for TriggerSwitchingAura {
    fn brightness(&mut self) -> io::Result<u32> {
        Ok(self.observed)
    }

    fn supported_brightness(&mut self) -> io::Result<Vec<u32>> {
        Ok(vec![0, 1, 2, 3])
    }

    fn set_brightness(&mut self, value: u32) -> io::Result<()> {
        self.observed = value;
        std::fs::write(&self.trigger, "none [timer]\n")
    }
}

#[test]
fn rejects_a_successful_dbus_call_when_brightness_readback_does_not_match() {
    let fixture = fixture();
    let mut backend = AsusdBackend::from_transport(
        FakeAura {
            supported: vec![0, 1, 2, 3],
            observed: 2,
            writes: Vec::new(),
            updates_state: false,
        },
        &fixture.led,
    )
    .expect("contiguous supported levels");

    let result = backend.write_level(brightness_level(1));
    assert_eq!(
        result.expect_err("readback mismatch").kind(),
        io::ErrorKind::Other
    );
    assert_eq!(backend.into_transport().writes, [1]);
    fixture.remove();
}

fn brightness_level(value: u32) -> duo_control::backlight::BrightnessLevel {
    BrightnessRange::new(3)
        .expect("usable range")
        .validate(value)
        .expect("valid level")
}

fn backend(fixture: &Fixture) -> AsusdBackend<FakeAura> {
    AsusdBackend::from_transport(
        FakeAura {
            supported: vec![0, 1, 2, 3],
            observed: 2,
            writes: Vec::new(),
            updates_state: true,
        },
        &fixture.led,
    )
    .expect("fixture supports native levels")
}

struct Fixture {
    root: PathBuf,
    led: PathBuf,
}

impl Fixture {
    fn remove(self) {
        std::fs::remove_dir_all(self.root).expect("remove fixture");
    }
}

fn fixture() -> Fixture {
    fixture_with_vendor("0b05")
}

fn fixture_with_vendor(vendor: &str) -> Fixture {
    fixture_with_identity(vendor, "19b6")
}

fn fixture_with_product(product: &str) -> Fixture {
    fixture_with_identity("0b05", product)
}

fn fixture_with_identity(vendor: &str, product: &str) -> Fixture {
    static NEXT_ID: AtomicUsize = AtomicUsize::new(0);
    let root = std::env::temp_dir().join(format!(
        "duo-control-asusd-{}-{}",
        std::process::id(),
        NEXT_ID.fetch_add(1, Ordering::Relaxed)
    ));
    let led = root.join("class/leds/asus::kbd_backlight");
    let usb_device = root.join("devices/usb1/1-4");
    let interface = usb_device.join("1-4:1.0");
    let hid_device = interface.join("0003:0B05:19B6.0005");
    let asus_driver = root.join("drivers/asus");
    std::fs::create_dir_all(&led).expect("create LED fixture");
    std::fs::create_dir_all(&hid_device).expect("create HID fixture");
    std::fs::create_dir_all(&asus_driver).expect("create ASUS driver fixture");
    std::fs::write(usb_device.join("idVendor"), format!("{vendor}\n")).expect("write USB vendor");
    std::fs::write(usb_device.join("idProduct"), format!("{product}\n"))
        .expect("write USB product");
    std::fs::write(usb_device.join("devnum"), "2\n").expect("write USB device number");
    std::fs::write(usb_device.join("devpath"), "3\n").expect("write USB device path");
    std::fs::write(interface.join("bInterfaceClass"), "03\n").expect("write interface class");
    std::fs::write(interface.join("bInterfaceSubClass"), "01\n").expect("write interface subclass");
    std::fs::write(interface.join("bInterfaceProtocol"), "01\n").expect("write interface protocol");
    std::os::unix::fs::symlink(&asus_driver, hid_device.join("driver")).expect("link ASUS driver");
    std::os::unix::fs::symlink(&hid_device, led.join("device")).expect("link HID device");
    std::fs::write(led.join("trigger"), "[none] timer\n").expect("write trigger");
    Fixture { root, led }
}
