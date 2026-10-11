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
        self.observed = value;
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
fn rejects_leds_without_an_asus_usb_parent() {
    let fixture = fixture_with_vendor("1234");
    assert!(aura_object_path_for_led(&fixture.led).is_err());
    fixture.remove();
}

#[test]
fn reports_asusd_brightness_and_supported_native_range() {
    let fixture = fixture();
    let mut backend = AsusdBackend::from_transport(
        FakeAura {
            supported: vec![0, 1, 2, 3],
            observed: 2,
            writes: Vec::new(),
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
                },
                &fixture.led,
            )
            .is_err()
        );
        fixture.remove();
    }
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
fn writes_only_through_asusd_when_none_trigger_is_confirmed() {
    let fixture = fixture();
    let mut backend = backend(&fixture);
    backend
        .write_level(brightness_level(3))
        .expect("none trigger permits the daemon request");
    assert_eq!(backend.into_transport().writes, [3]);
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
    std::fs::create_dir_all(&led).expect("create LED fixture");
    std::fs::create_dir_all(&usb_device).expect("create USB fixture");
    std::fs::write(usb_device.join("idVendor"), format!("{vendor}\n")).expect("write USB vendor");
    std::fs::write(usb_device.join("idProduct"), format!("{product}\n"))
        .expect("write USB product");
    std::fs::write(usb_device.join("devnum"), "2\n").expect("write USB device number");
    std::fs::write(usb_device.join("devpath"), "3\n").expect("write USB device path");
    std::os::unix::fs::symlink(&usb_device, led.join("device")).expect("link USB device");
    std::fs::write(led.join("trigger"), "[none] timer\n").expect("write trigger");
    Fixture { root, led }
}
