use super::BrightnessLevel;
use super::service::{BacklightBackend, WriteOutcome};
use super::sysfs::{TriggerState, read_trigger};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;
use zbus::blocking::connection::Builder as ConnectionBuilder;
use zbus::blocking::proxy::Builder as ProxyBuilder;
use zbus::blocking::{Connection, Proxy};
use zbus::proxy::CacheProperties;

const ASUSD_SERVICE: &str = "xyz.ljones.Asusd";
const AURA_INTERFACE: &str = "xyz.ljones.Aura";
const DMI_ID_DIRECTORY: &str = "/sys/class/dmi/id";
const LED_CLASS_DIRECTORY: &str = "/sys/class/leds";
const GX650RX_LED_NAME: &str = "asus::kbd_backlight";
const GX650RX_PRODUCT_NAME: &str = "ROG Zephyrus Duo 16 GX650RX_GX650RX";
const GX650RX_BOARD_NAME: &str = "GX650RX";
const DBUS_METHOD_TIMEOUT: Duration = Duration::from_secs(3);

/// Minimal Aura operations used by the backlight backend.
///
/// This narrow Rust interface does not narrow the permissions granted by the
/// system D-Bus policy. Implementations must not expose unrelated Aura methods.
pub trait AuraTransport {
    /// Read the daemon-reported current keyboard brightness.
    fn brightness(&mut self) -> io::Result<u32>;

    /// Read the native levels advertised by the daemon.
    fn supported_brightness(&mut self) -> io::Result<Vec<u32>>;

    /// Request a brightness level through the daemon.
    fn set_brightness(&mut self, value: u32) -> io::Result<()>;
}

/// Backend for one sysfs LED candidate managed through the existing asusd service.
pub struct AsusdBackend<T> {
    transport: T,
    led_directory: std::path::PathBuf,
    max_brightness: u32,
}

impl<T: AuraTransport> AsusdBackend<T> {
    /// Build a backend after validating the daemon's advertised native levels.
    pub fn from_transport(mut transport: T, led_directory: &Path) -> io::Result<Self> {
        let supported = transport.supported_brightness()?;
        let max_brightness = validate_supported_brightness(&supported)?;
        Ok(Self {
            transport,
            led_directory: led_directory.to_path_buf(),
            max_brightness,
        })
    }

    /// Return the maximum level advertised by asusd.
    pub fn max_brightness(&self) -> u32 {
        self.max_brightness
    }

    /// Return the injected transport, primarily for isolated tests.
    pub fn into_transport(self) -> T {
        self.transport
    }
}

impl AsusdBackend<SystemAuraTransport> {
    /// Connect read-only to the Aura object associated with an LED's USB parent.
    ///
    /// Constructing this backend reads D-Bus properties only. Writes occur only
    /// when the caller later invokes `BacklightBackend::write_level`.
    pub fn connect() -> io::Result<Self> {
        validate_system_target()?;
        let led_directory = select_exact_led_directory(Path::new(LED_CLASS_DIRECTORY))?;
        let object_path = aura_object_path_for_led(&led_directory)?;
        let connection = configured_connection(
            ConnectionBuilder::system().map_err(dbus_error)?,
            DBUS_METHOD_TIMEOUT,
        )?;
        let transport = SystemAuraTransport {
            connection,
            object_path,
        };
        Self::from_transport(transport, &led_directory)
    }
}

impl<T: AuraTransport> BacklightBackend for AsusdBackend<T> {
    type Error = io::Error;

    fn read_level(&mut self) -> Result<u32, Self::Error> {
        self.transport.brightness()
    }

    fn write_level(&mut self, level: BrightnessLevel) -> Result<WriteOutcome, Self::Error> {
        if level.value() > self.max_brightness {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                format!(
                    "brightness {} exceeds asusd maximum {}",
                    level.value(),
                    self.max_brightness
                ),
            ));
        }
        let observed = self.transport.brightness()?;
        if observed > self.max_brightness {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!(
                    "asusd pre-write brightness {observed} exceeds supported maximum {}",
                    self.max_brightness
                ),
            ));
        }
        validate_none_trigger(&self.led_directory)?;
        self.transport.set_brightness(level.value())?;

        let observed = self.transport.brightness()?;
        if observed != level.value() {
            return Err(io::Error::other(format!(
                "asusd accepted brightness {}, but readback reported {observed}",
                level.value()
            )));
        }
        validate_none_trigger(&self.led_directory)?;
        Ok(WriteOutcome {
            requested: level.value(),
            observed,
        })
    }
}

/// Derive asusd's per-device Aura object path from a keyboard LED's USB parent.
pub fn aura_object_path_for_led(led_directory: &Path) -> io::Result<String> {
    let candidate_name = led_directory
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "LED candidate name is not UTF-8",
            )
        })?;
    if !candidate_name.ends_with(":kbd_backlight") {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "asusd backend requires a keyboard backlight LED candidate",
        ));
    }
    let device = fs::canonicalize(led_directory.join("device"))?;
    validate_hid_ancestry(&device)?;
    for ancestor in device.ancestors() {
        let vendor_path = ancestor.join("idVendor");
        let Ok(vendor) = fs::read_to_string(&vendor_path) else {
            continue;
        };
        if vendor.trim() != "0b05" {
            continue;
        }
        let product = read_usb_attribute(ancestor, "idProduct")?;
        if product != "19b6" {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("unapproved ASUS USB product {product}"),
            ));
        }
        let device_number = read_usb_attribute(ancestor, "devnum")?;
        let device_path = read_usb_attribute(ancestor, "devpath")?.replace('.', "");
        for component in [&product, &device_number, &device_path] {
            if component.is_empty()
                || !component
                    .chars()
                    .all(|character| character.is_ascii_alphanumeric() || character == '_')
            {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "USB identity contains an invalid D-Bus path component",
                ));
            }
        }
        return Ok(format!(
            "/xyz/ljones/aura/{product}_{device_number}_{device_path}"
        ));
    }
    Err(io::Error::new(
        io::ErrorKind::NotFound,
        "keyboard LED has no ASUS USB parent for asusd Aura selection",
    ))
}

fn validate_none_trigger(led_directory: &Path) -> io::Result<()> {
    match read_trigger(led_directory) {
        Ok(TriggerState::Active(name)) if name == "none" => Ok(()),
        Ok(TriggerState::Active(name)) => Err(io::Error::other(format!(
            "active LED trigger {name}; refusing brightness write"
        ))),
        Ok(TriggerState::Missing) => Err(io::Error::other(
            "LED trigger state is unavailable; refusing brightness write",
        )),
        Err(error) => Err(io::Error::other(format!(
            "cannot verify LED trigger state: {error:?}"
        ))),
    }
}

fn validate_hid_ancestry(device: &Path) -> io::Result<()> {
    let driver = fs::canonicalize(device.join("driver"))?;
    if driver.file_name().and_then(|name| name.to_str()) != Some("asus") {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "keyboard LED is not bound to the asus HID driver",
        ));
    }

    let interface = device
        .ancestors()
        .find(|ancestor| ancestor.join("bInterfaceClass").exists())
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                "keyboard LED has no USB HID interface metadata",
            )
        })?;
    for (attribute, expected) in [
        ("bInterfaceClass", "03"),
        ("bInterfaceSubClass", "01"),
        ("bInterfaceProtocol", "01"),
    ] {
        let observed = fs::read_to_string(interface.join(attribute))?;
        if observed.trim() != expected {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!(
                    "unexpected USB HID interface {attribute}: {}",
                    observed.trim()
                ),
            ));
        }
    }
    Ok(())
}

fn select_exact_led_directory(class_root: &Path) -> io::Result<PathBuf> {
    let candidates = super::sysfs::list_keyboard_led_candidates(class_root)?;
    match candidates.as_slice() {
        [] => Err(io::Error::new(
            io::ErrorKind::NotFound,
            "no keyboard backlight LED candidate is available",
        )),
        [candidate] if candidate == GX650RX_LED_NAME => Ok(class_root.join(candidate)),
        [_] => Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "the only keyboard backlight LED is not the validated GX650RX candidate",
        )),
        _ => Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "multiple keyboard backlight LED candidates; refusing selection",
        )),
    }
}

fn validate_system_target() -> io::Result<()> {
    let dmi_directory = Path::new(DMI_ID_DIRECTORY);
    let product_name = fs::read_to_string(dmi_directory.join("product_name"))?;
    let board_name = fs::read_to_string(dmi_directory.join("board_name"))?;
    if !is_supported_target(product_name.trim(), board_name.trim()) {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "asusd writes are limited to the validated GX650RX product and board",
        ));
    }
    Ok(())
}

fn is_supported_target(product_name: &str, board_name: &str) -> bool {
    product_name == GX650RX_PRODUCT_NAME && board_name == GX650RX_BOARD_NAME
}

fn read_usb_attribute(device: &Path, attribute: &str) -> io::Result<String> {
    let value = fs::read_to_string(device.join(attribute))?;
    Ok(value.trim().to_owned())
}

fn validate_supported_brightness(supported: &[u32]) -> io::Result<u32> {
    if supported.is_empty() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "asusd reports no supported brightness levels",
        ));
    }
    let max = u32::try_from(supported.len() - 1).map_err(|_| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            "asusd reports too many brightness levels",
        )
    })?;
    let mut sorted = supported.to_vec();
    sorted.sort_unstable();
    if sorted
        .iter()
        .copied()
        .enumerate()
        .any(|(index, level)| u32::try_from(index) != Ok(level))
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "asusd brightness levels must be unique and contiguous from zero",
        ));
    }
    Ok(max)
}

fn dbus_error(error: zbus::Error) -> io::Error {
    io::Error::other(error.to_string())
}

fn configured_connection(builder: ConnectionBuilder, timeout: Duration) -> io::Result<Connection> {
    builder.method_timeout(timeout).build().map_err(dbus_error)
}

/// The concrete system-bus D-Bus transport for the exact-target Aura backend.
pub struct SystemAuraTransport {
    connection: Connection,
    object_path: String,
}

impl SystemAuraTransport {
    fn proxy(&self) -> io::Result<Proxy<'_>> {
        ProxyBuilder::new(&self.connection)
            .destination(ASUSD_SERVICE)
            .map_err(dbus_error)?
            .path(self.object_path.as_str())
            .map_err(dbus_error)?
            .interface(AURA_INTERFACE)
            .map_err(dbus_error)?
            .cache_properties(CacheProperties::No)
            .build()
            .map_err(dbus_error)
    }
}

impl AuraTransport for SystemAuraTransport {
    fn brightness(&mut self) -> io::Result<u32> {
        self.proxy()?.get_property("Brightness").map_err(dbus_error)
    }

    fn supported_brightness(&mut self) -> io::Result<Vec<u32>> {
        self.proxy()?
            .get_property("SupportedBrightness")
            .map_err(dbus_error)
    }

    fn set_brightness(&mut self, value: u32) -> io::Result<()> {
        self.proxy()?
            .set_property("Brightness", value)
            .map_err(|error| io::Error::other(error.to_string()))
    }
}

#[cfg(test)]
mod tests {
    use super::{
        ASUSD_SERVICE, AsusdBackend, AuraTransport, SystemAuraTransport, is_supported_target,
        select_exact_led_directory,
    };
    use crate::backlight::BrightnessRange;
    use crate::backlight::service::BacklightBackend;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::time::{Duration, Instant};
    use zbus::blocking::connection::Builder;

    #[zbus::interface(name = "xyz.ljones.Aura")]
    impl MockAura {
        #[zbus(property)]
        fn brightness(&self) -> u32 {
            self.brightness
        }

        #[zbus(property)]
        fn set_brightness(&mut self, value: u32) -> zbus::fdo::Result<()> {
            if self.rejected_brightness == Some(value) {
                return Err(zbus::fdo::Error::AccessDenied("test denial".to_owned()));
            }
            if !self.ignore_writes {
                self.brightness = value;
            }
            Ok(())
        }

        #[zbus(property)]
        fn supported_brightness(&self) -> Vec<u32> {
            vec![0, 1, 2, 3]
        }
    }

    struct MockAura {
        brightness: u32,
        rejected_brightness: Option<u32>,
        ignore_writes: bool,
    }

    #[derive(Default)]
    struct RecordingTransport {
        brightness: u32,
        writes: Vec<u32>,
    }

    impl AuraTransport for RecordingTransport {
        fn brightness(&mut self) -> std::io::Result<u32> {
            Ok(self.brightness)
        }

        fn supported_brightness(&mut self) -> std::io::Result<Vec<u32>> {
            Ok(vec![0, 1, 2, 3])
        }

        fn set_brightness(&mut self, value: u32) -> std::io::Result<()> {
            self.writes.push(value);
            self.brightness = value;
            Ok(())
        }
    }

    static SLOW_SET_CALLS: AtomicUsize = AtomicUsize::new(0);

    struct SlowAura {
        brightness: u32,
    }

    #[zbus::interface(name = "xyz.ljones.Aura")]
    impl SlowAura {
        #[zbus(property)]
        fn brightness(&self) -> u32 {
            self.brightness
        }

        #[zbus(property)]
        fn set_brightness(&mut self, value: u32) {
            SLOW_SET_CALLS.fetch_add(1, Ordering::Relaxed);
            std::thread::sleep(Duration::from_millis(500));
            self.brightness = value;
        }

        #[zbus(property)]
        fn supported_brightness(&self) -> Vec<u32> {
            vec![0, 1, 2, 3]
        }
    }

    struct OtherInterface;

    #[zbus::interface(name = "example.NotAura")]
    impl OtherInterface {
        fn ping(&self) -> &'static str {
            "pong"
        }
    }

    #[test]
    fn selects_only_the_single_expected_keyboard_led_candidate() {
        let root = led_class_fixture(&["asus::kbd_backlight"]);
        assert_eq!(
            select_exact_led_directory(&root).expect("one approved candidate"),
            root.join("asus::kbd_backlight")
        );
        std::fs::remove_dir_all(root).expect("remove LED class fixture");
    }

    #[test]
    fn refuses_zero_multiple_or_unapproved_keyboard_led_candidates() {
        for candidates in [
            vec![],
            vec!["asus::kbd_backlight", "other:kbd_backlight"],
            vec!["other:kbd_backlight"],
        ] {
            let root = led_class_fixture(&candidates);
            assert!(select_exact_led_directory(&root).is_err());
            std::fs::remove_dir_all(root).expect("remove LED class fixture");
        }
    }

    #[test]
    fn refuses_missing_active_and_malformed_triggers_before_calling_the_transport() {
        for trigger in [
            None,
            Some("timer [timer]"),
            Some("timer none"),
            Some("[none] [timer]"),
        ] {
            let led = disposable_led_fixture();
            if let Some(trigger) = trigger {
                std::fs::write(led.join("trigger"), trigger).expect("write trigger fixture");
            } else {
                std::fs::remove_file(led.join("trigger")).expect("remove trigger fixture");
            }
            let transport = RecordingTransport {
                brightness: 1,
                writes: Vec::new(),
            };
            let mut backend = AsusdBackend::from_transport(transport, &led)
                .expect("construct fake-backed backend");
            let level = BrightnessRange::new(3)
                .expect("usable range")
                .validate(2)
                .expect("construct level");
            assert!(backend.write_level(level).is_err());
            assert!(
                backend.into_transport().writes.is_empty(),
                "trigger state {trigger:?} must prevent the Aura setter"
            );
            std::fs::remove_dir_all(led).expect("remove LED fixture");
        }
    }

    fn led_class_fixture(candidates: &[&str]) -> PathBuf {
        static NEXT_ID: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "duo-control-led-class-{}-{}",
            std::process::id(),
            NEXT_ID.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir_all(&root).expect("create LED class fixture");
        for candidate in candidates {
            std::fs::create_dir(root.join(candidate)).expect("create LED candidate");
        }
        root
    }

    #[test]
    #[ignore = "requires an isolated D-Bus session; run under dbus-run-session"]
    fn system_aura_transport_round_trips_a_brightness_write_on_a_disposable_bus() {
        let object_path = "/xyz/ljones/aura/19b6_2_3";
        let _service = Builder::session()
            .and_then(|builder| builder.name(ASUSD_SERVICE))
            .and_then(|builder| {
                builder.serve_at(
                    object_path,
                    MockAura {
                        brightness: 2,
                        rejected_brightness: Some(2),
                        ignore_writes: false,
                    },
                )
            })
            .and_then(|builder| {
                builder.serve_at(
                    "/xyz/ljones/aura/stale",
                    MockAura {
                        brightness: 2,
                        rejected_brightness: None,
                        ignore_writes: true,
                    },
                )
            })
            .and_then(|builder| builder.serve_at("/xyz/ljones/aura/not_aura", OtherInterface))
            .and_then(|builder| {
                builder.serve_at("/xyz/ljones/aura/slow", SlowAura { brightness: 2 })
            })
            .and_then(Builder::build)
            .expect("create disposable Aura D-Bus service");
        let connection = super::configured_connection(
            Builder::session().expect("build disposable D-Bus session connection"),
            super::DBUS_METHOD_TIMEOUT,
        )
        .expect("connect to disposable D-Bus session with a bounded timeout");
        assert_eq!(
            connection.method_timeout(),
            Some(super::DBUS_METHOD_TIMEOUT)
        );
        let led = disposable_led_fixture();
        let mut backend = AsusdBackend::from_transport(
            SystemAuraTransport {
                connection,
                object_path: object_path.to_owned(),
            },
            &led,
        )
        .expect("read service capabilities");

        let level = BrightnessRange::new(3)
            .expect("usable range")
            .validate(3)
            .expect("construct level");
        let outcome = backend
            .write_level(level)
            .expect("set and verify through D-Bus");
        assert_eq!(outcome.requested, 3);
        assert_eq!(outcome.observed, 3);

        let denied_level = BrightnessRange::new(3)
            .expect("usable range")
            .validate(2)
            .expect("construct denied level");
        assert!(backend.write_level(denied_level).is_err());
        assert_eq!(
            BacklightBackend::read_level(&mut backend).expect("read after denial"),
            3
        );

        let wrong_interface = AsusdBackend::from_transport(
            SystemAuraTransport {
                connection: super::configured_connection(
                    Builder::session().expect("build disposable D-Bus session connection"),
                    Duration::from_millis(20),
                )
                .expect("connect to disposable D-Bus session with a bounded timeout"),
                object_path: "/xyz/ljones/aura/not_aura".to_owned(),
            },
            &led,
        );
        assert!(
            wrong_interface.is_err(),
            "wrong Aura interface must fail closed"
        );

        let missing_object = AsusdBackend::from_transport(
            SystemAuraTransport {
                connection: super::configured_connection(
                    Builder::session().expect("build disposable D-Bus session connection"),
                    Duration::from_millis(20),
                )
                .expect("connect to disposable D-Bus session with a bounded timeout"),
                object_path: "/xyz/ljones/aura/missing".to_owned(),
            },
            &led,
        );
        assert!(
            missing_object.is_err(),
            "missing Aura object must fail closed"
        );

        let stale_transport = SystemAuraTransport {
            connection: super::configured_connection(
                Builder::session().expect("build disposable D-Bus session connection"),
                Duration::from_millis(20),
            )
            .expect("connect to disposable D-Bus session with a bounded timeout"),
            object_path: "/xyz/ljones/aura/stale".to_owned(),
        };
        let mut stale_backend = AsusdBackend::from_transport(stale_transport, &led)
            .expect("read stale object's supported levels");
        let stale_level = BrightnessRange::new(3)
            .expect("usable range")
            .validate(3)
            .expect("construct requested level");
        assert!(
            stale_backend.write_level(stale_level).is_err(),
            "a successful setter with stale readback must not report success"
        );

        SLOW_SET_CALLS.store(0, Ordering::Relaxed);
        let slow_transport = SystemAuraTransport {
            connection: super::configured_connection(
                Builder::session().expect("build disposable D-Bus session connection"),
                Duration::from_millis(20),
            )
            .expect("connect with a short test timeout"),
            object_path: "/xyz/ljones/aura/slow".to_owned(),
        };
        let mut slow_backend = AsusdBackend::from_transport(slow_transport, &led)
            .expect("read slow service capabilities");
        let slow_level = BrightnessRange::new(3)
            .expect("usable range")
            .validate(3)
            .expect("construct requested level");
        let call_started = Instant::now();
        slow_backend
            .write_level(slow_level)
            .expect_err("a delayed Aura setter must time out");
        assert!(
            call_started.elapsed() < Duration::from_millis(200),
            "the setter should return before the delayed service response"
        );
        std::thread::sleep(Duration::from_millis(520));
        assert_eq!(SLOW_SET_CALLS.load(Ordering::Relaxed), 1);

        drop(_service);
        assert!(
            BacklightBackend::read_level(&mut backend).is_err(),
            "service disappearance must be reported rather than retried through a fallback"
        );

        let _restarted_service = Builder::session()
            .and_then(|builder| builder.name(ASUSD_SERVICE))
            .and_then(|builder| {
                builder.serve_at(
                    object_path,
                    MockAura {
                        brightness: 1,
                        rejected_brightness: None,
                        ignore_writes: false,
                    },
                )
            })
            .and_then(Builder::build)
            .expect("restart disposable Aura service");
        assert_eq!(
            BacklightBackend::read_level(&mut backend).expect("read after service restart"),
            1
        );

        std::fs::remove_dir_all(led).expect("remove disposable LED fixture");
    }

    fn disposable_led_fixture() -> PathBuf {
        static NEXT_ID: AtomicUsize = AtomicUsize::new(0);
        let led = std::env::temp_dir().join(format!(
            "duo-control-dbus-led-{}-{}",
            std::process::id(),
            NEXT_ID.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::create_dir_all(&led).expect("create disposable LED fixture");
        std::fs::write(led.join("trigger"), "[none] timer\n").expect("write trigger fixture");
        led
    }

    #[test]
    fn accepts_the_recorded_exact_gx650rx_product_and_board() {
        assert!(is_supported_target(
            "ROG Zephyrus Duo 16 GX650RX_GX650RX",
            "GX650RX"
        ));
    }

    #[test]
    fn rejects_other_products_and_boards() {
        assert!(!is_supported_target(
            "ROG Zephyrus Duo 16 GX650RX_GX650RX",
            "GX650R"
        ));
        assert!(!is_supported_target(
            "ROG Zephyrus Duo 16 GX650R_GX650R",
            "GX650RX"
        ));
    }
}
