use super::BrightnessError;
use super::service::BacklightStatus;
use std::fs;
use std::io;
use std::path::Path;

/// Failure to read or validate attributes of one explicitly selected LED directory.
#[derive(Debug)]
pub enum LedReadError {
    /// An attribute could not be read.
    Io {
        attribute: &'static str,
        source: io::Error,
    },
    /// An attribute was not a native unsigned integer.
    InvalidNumber(&'static str),
    /// The reported maximum was unusable.
    InvalidRange(BrightnessError),
    /// The reported level exceeded the maximum.
    InvalidLevel(BrightnessError),
}

/// Observed LED trigger attribute state. Missing is not the same as selected none.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TriggerState {
    /// No trigger attribute was present for an existing LED directory.
    Missing,
    /// The name selected by the trigger attribute, including the literal none.
    Active(String),
}

/// Failure to inspect an LED trigger attribute.
#[derive(Debug)]
pub enum TriggerReadError {
    /// Reading the LED directory or its trigger attribute failed.
    Io(io::Error),
    /// The attribute did not contain exactly one bracketed selection.
    InvalidFormat,
}

/// Read the active trigger of an explicitly specified LED directory without writing.
///
/// This snapshot does not reserve the trigger or establish a safe write policy.
pub fn read_trigger(directory: &Path) -> Result<TriggerState, TriggerReadError> {
    let contents = match fs::read_to_string(directory.join("trigger")) {
        Ok(contents) => contents,
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            fs::metadata(directory).map_err(TriggerReadError::Io)?;
            return Ok(TriggerState::Missing);
        }
        Err(error) => return Err(TriggerReadError::Io(error)),
    };
    let mut active = None;
    for token in contents.split_whitespace() {
        if token.contains(['[', ']']) {
            let name = token
                .strip_prefix('[')
                .and_then(|token| token.strip_suffix(']'))
                .filter(|name| !name.is_empty())
                .ok_or(TriggerReadError::InvalidFormat)?;
            if active.replace(name).is_some() {
                return Err(TriggerReadError::InvalidFormat);
            }
        }
    }
    active
        .map(|name| TriggerState::Active(name.to_owned()))
        .ok_or(TriggerReadError::InvalidFormat)
}

/// Read the resolved parent driver name of an explicitly specified LED directory.
///
/// Driver names are evidence, not proof of keyboard identity or authorization.
pub fn read_driver_name(directory: &Path) -> io::Result<String> {
    let target = fs::canonicalize(directory.join("device/driver"))?;
    target
        .file_name()
        .and_then(|name| name.to_str())
        .filter(|name| !name.is_empty())
        .map(str::to_owned)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "driver name is not UTF-8"))
}

/// USB device and interface attributes observed through a keyboard LED's device link.
///
/// These values are descriptive evidence only. They do not prove that a device is
/// internal or authorize selecting it for writes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UsbInterfaceEvidence {
    /// USB vendor ID read from the interface's parent device.
    pub vendor_id: String,
    /// USB product ID read from the interface's parent device.
    pub product_id: String,
    /// USB interface class as reported by sysfs.
    pub interface_class: String,
    /// USB interface subclass as reported by sysfs.
    pub interface_subclass: String,
    /// USB interface protocol as reported by sysfs.
    pub interface_protocol: String,
}

/// Read USB device and interface attributes for an explicitly specified LED.
///
/// Returns `NotFound` when the LED is not backed by a USB interface.
pub fn read_usb_interface_evidence(directory: &Path) -> io::Result<UsbInterfaceEvidence> {
    let device = fs::canonicalize(directory.join("device"))?;
    for interface in device.ancestors() {
        let interface_class = match read_sysfs_attribute(interface, "bInterfaceClass") {
            Ok(value) => value,
            Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
            Err(error) => return Err(error),
        };
        let usb_device = interface.parent().ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                "USB interface has no parent device",
            )
        })?;
        return Ok(UsbInterfaceEvidence {
            vendor_id: read_sysfs_attribute(usb_device, "idVendor")?,
            product_id: read_sysfs_attribute(usb_device, "idProduct")?,
            interface_class,
            interface_subclass: read_sysfs_attribute(interface, "bInterfaceSubClass")?,
            interface_protocol: read_sysfs_attribute(interface, "bInterfaceProtocol")?,
        });
    }
    Err(io::Error::new(
        io::ErrorKind::NotFound,
        "LED device is not attached to a USB interface",
    ))
}

fn read_sysfs_attribute(directory: &Path, attribute: &str) -> io::Result<String> {
    Ok(fs::read_to_string(directory.join(attribute))?
        .trim()
        .to_owned())
}

/// List plausible keyboard LED names under a caller-provided LED class root.
///
/// Names alone do not establish device identity or authorize selection.
pub fn list_keyboard_led_candidates(class_root: &Path) -> io::Result<Vec<String>> {
    let mut names = Vec::new();
    for entry in fs::read_dir(class_root)? {
        let name = entry?.file_name().into_string().map_err(|_| {
            io::Error::new(io::ErrorKind::InvalidData, "LED entry name is not UTF-8")
        })?;
        if name.ends_with(":kbd_backlight") {
            names.push(name);
        }
    }
    names.sort_unstable();
    Ok(names)
}

/// Independent read-only observations for one plausible LED, not a selected device.
#[derive(Debug)]
pub struct CandidateEvidence {
    /// The LED class entry name, not a verified device identifier.
    pub name: String,
    /// Resolved parent-driver name or the failure to obtain it.
    pub driver: io::Result<String>,
    /// USB device/interface attributes or the failure to obtain them.
    pub usb_interface: io::Result<UsbInterfaceEvidence>,
    /// Validated native level and maximum or the failure to obtain them.
    pub level: Result<BacklightStatus, LedReadError>,
    /// Observed trigger state or the failure to read it.
    pub trigger: Result<TriggerState, TriggerReadError>,
}

/// Inventory plausible LEDs under a caller-provided root without selecting one.
///
/// These independent reads are not atomic and cannot establish device identity
/// or authorize hardware writes.
pub fn inventory_keyboard_led_candidates(class_root: &Path) -> io::Result<Vec<CandidateEvidence>> {
    let mut evidence = Vec::new();
    for name in list_keyboard_led_candidates(class_root)? {
        let directory = class_root.join(&name);
        evidence.push(CandidateEvidence {
            name,
            driver: read_driver_name(&directory),
            usb_interface: read_usb_interface_evidence(&directory),
            level: read_led(&directory),
            trigger: read_trigger(&directory),
        });
    }
    Ok(evidence)
}

fn read_number(directory: &Path, attribute: &'static str) -> Result<u32, LedReadError> {
    let contents = fs::read_to_string(directory.join(attribute))
        .map_err(|source| LedReadError::Io { attribute, source })?;
    contents
        .trim()
        .parse()
        .map_err(|_| LedReadError::InvalidNumber(attribute))
}

/// Read native brightness from an explicit LED directory without writing to it.
///
/// The caller must separately establish device identity and handle trigger ownership;
/// this read alone cannot confirm visible illumination or authorize a write.
pub fn read_led(directory: &Path) -> Result<BacklightStatus, LedReadError> {
    let max = read_number(directory, "max_brightness")?;
    let range = super::BrightnessRange::new(max).map_err(LedReadError::InvalidRange)?;
    let observed = read_number(directory, "brightness")?;
    Ok(BacklightStatus {
        observed: range
            .validate(observed)
            .map_err(LedReadError::InvalidLevel)?,
        max: range.max(),
    })
}
