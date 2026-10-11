use std::io;
use std::path::Path;

/// Required HID identity fields observed in an input device's uevent.
#[derive(Debug)]
pub struct HidIdentity {
    /// The HID_NAME value, not a verified hardware model.
    pub name: String,
    /// The HID_ID value in 4hex:8hex:8hex form.
    pub id: String,
    /// The DRIVER value.
    pub driver: String,
}

/// Name-based touchpad candidate evidence, not verified ASUS or NumberPad support.
#[derive(Debug)]
pub struct TouchpadCandidateEvidence {
    /// The inputN entry name.
    pub input: String,
    /// The trimmed input name.
    pub name: String,
    /// Required HID fields, or a candidate-local read or validation error.
    pub hid: io::Result<HidIdentity>,
}

/// An input entry whose name could not be read or validated.
#[derive(Debug)]
pub struct InputReadIssue {
    /// The inputN entry name.
    pub input: String,
    /// The name read or validation error.
    pub source: io::Error,
}

/// All name-based candidates and name-read issues, each sorted by input entry name.
#[derive(Debug)]
pub struct TouchpadInventory {
    /// All candidates without selecting a device.
    pub candidates: Vec<TouchpadCandidateEvidence>,
    /// Input entries with unreadable or malformed names.
    pub unreadable_inputs: Vec<InputReadIssue>,
}

/// Read inputN names and candidate HID uevents under the supplied sysfs class root.
///
/// Root enumeration errors are returned; name errors and candidate HID errors
/// remain in the inventory. A case-insensitive ` Touchpad` name suffix is only
/// a heuristic, not a hardware capability or vendor verification.
pub fn inventory_touchpads(root: &Path) -> io::Result<TouchpadInventory> {
    let mut inputs = Vec::new();
    for entry in std::fs::read_dir(root)? {
        let entry = entry?;
        let name = entry.file_name();
        let Some(name) = name.to_str() else {
            continue;
        };
        if let Some(digits) = name.strip_prefix("input")
            && !digits.is_empty()
            && digits.bytes().all(|byte| byte.is_ascii_digit())
        {
            inputs.push(name.to_owned());
        }
    }
    inputs.sort();

    let mut inventory = TouchpadInventory {
        candidates: Vec::new(),
        unreadable_inputs: Vec::new(),
    };
    for input in inputs {
        let path = root.join(&input);
        let name = match read_name(&path.join("name")) {
            Ok(name) => name,
            Err(source) => {
                inventory
                    .unreadable_inputs
                    .push(InputReadIssue { input, source });
                continue;
            }
        };
        if name.to_ascii_lowercase().ends_with(" touchpad") {
            inventory.candidates.push(TouchpadCandidateEvidence {
                input,
                name,
                hid: read_hid(&path.join("device/uevent")),
            });
        }
    }
    Ok(inventory)
}

fn invalid_data(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn read_name(path: &Path) -> io::Result<String> {
    let contents = std::fs::read_to_string(path)?;
    let name = contents.trim();
    if name.is_empty() || name.contains(['\n', '\r']) {
        return Err(invalid_data("input name must be a single nonempty line"));
    }
    Ok(name.to_owned())
}

fn read_hid(path: &Path) -> io::Result<HidIdentity> {
    let contents = std::fs::read_to_string(path)?;
    let mut name = None;
    let mut id = None;
    let mut driver = None;
    for line in contents.lines() {
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let slot = match key {
            "HID_NAME" => &mut name,
            "HID_ID" => &mut id,
            "DRIVER" => &mut driver,
            _ => continue,
        };
        if slot.is_some() {
            return Err(invalid_data("duplicate required HID field"));
        }
        let value = value.trim();
        if value.is_empty() {
            return Err(invalid_data("required HID field is empty"));
        }
        *slot = Some(value.to_owned());
    }
    let name = name.ok_or_else(|| invalid_data("missing HID_NAME"))?;
    let id = id.ok_or_else(|| invalid_data("missing HID_ID"))?;
    let driver = driver.ok_or_else(|| invalid_data("missing DRIVER"))?;
    let parts: Vec<_> = id.split(':').collect();
    if parts.len() != 3
        || !parts.iter().zip([4, 8, 8]).all(|(part, length)| {
            part.len() == length && part.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
    {
        return Err(invalid_data("HID_ID must have 4hex:8hex:8hex form"));
    }
    Ok(HidIdentity { name, id, driver })
}
