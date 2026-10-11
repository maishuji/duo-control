use duo_control::input::inventory_touchpads;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

const HID: &str =
    "HID_NAME=ASUE140F:00 04F3:31F7\nHID_ID=0018:000004F3:000031F7\nDRIVER=hid-multitouch\n";

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "duo-control-input-inventory-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).expect("create isolated fixture");
        Self(root)
    }

    fn input(&self, entry: &str, name: &str, hid: Option<&str>) {
        let path = self.0.join(entry);
        fs::create_dir_all(path.join("device")).expect("create input fixture");
        fs::write(path.join("name"), name).expect("write name");
        if let Some(hid) = hid {
            fs::write(path.join("device/uevent"), hid).expect("write uevent");
        }
    }

    fn root(&self) -> &Path {
        &self.0
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).expect("remove isolated fixture");
    }
}

#[test]
fn observes_target_identity_without_returning_serial_fields() {
    let fixture = Fixture::new();
    fixture.input(
        "input7",
        "  ASUE140F:00 04F3:31F7 Touchpad\n",
        Some(&format!("{HID}HID_UNIQ=private-serial\nOTHER=ignored\n")),
    );
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    assert!(inventory.unreadable_inputs.is_empty());
    assert_eq!(inventory.candidates.len(), 1);
    let candidate = &inventory.candidates[0];
    assert_eq!(candidate.input, "input7");
    assert_eq!(candidate.name, "ASUE140F:00 04F3:31F7 Touchpad");
    let identity = candidate.hid.as_ref().expect("HID identity");
    assert_eq!(identity.name, "ASUE140F:00 04F3:31F7");
    assert_eq!(identity.id, "0018:000004F3:000031F7");
    assert_eq!(identity.driver, "hid-multitouch");
    assert!(!format!("{identity:?}").contains("private-serial"));
}

#[test]
fn returns_all_generic_candidates_in_lexical_input_order() {
    let fixture = Fixture::new();
    for entry in ["input2", "input10", "input01"] {
        fixture.input(entry, "Generic tOuChPaD\n", Some(HID));
    }
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    let inputs: Vec<_> = inventory
        .candidates
        .iter()
        .map(|item| item.input.as_str())
        .collect();
    assert_eq!(inputs, ["input01", "input10", "input2"]);
    assert!(inventory.candidates.iter().all(|item| item.hid.is_ok()));
}

#[test]
fn ignores_non_input_entries_and_non_touchpad_names() {
    let fixture = Fixture::new();
    for entry in [
        "event0",
        "mouse0",
        "devices",
        "input",
        "input-1",
        "input1extra",
        "input１",
    ] {
        // No readable name: accidentally inspecting these would produce issues.
        fs::create_dir(fixture.root().join(entry)).expect("create unrelated entry");
    }
    for (entry, name) in [
        ("input0", "Keyboard"),
        ("input1", "Touchpad"),
        ("input2", "Generic Touchpad Buttons"),
    ] {
        fixture.input(entry, name, None);
    }
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    assert!(inventory.candidates.is_empty());
    assert!(inventory.unreadable_inputs.is_empty());
}

#[test]
fn preserves_missing_and_malformed_names_in_sorted_order() {
    let fixture = Fixture::new();
    fs::create_dir(fixture.root().join("input9")).expect("missing name fixture");
    for (entry, name) in [
        ("input2", " \n"),
        ("input10", "Generic Touchpad\nsecond line\n"),
        ("input3", "Generic\nTouchpad"),
    ] {
        fixture.input(entry, name, Some(HID));
    }
    fixture.input("input4", "Generic Touchpad", Some(HID));
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    assert_eq!(inventory.candidates.len(), 1);
    let issues: Vec<_> = inventory
        .unreadable_inputs
        .iter()
        .map(|item| (item.input.as_str(), item.source.kind()))
        .collect();
    assert_eq!(
        issues,
        [
            ("input10", ErrorKind::InvalidData),
            ("input2", ErrorKind::InvalidData),
            ("input3", ErrorKind::InvalidData),
            ("input9", ErrorKind::NotFound)
        ]
    );
}

#[test]
fn preserves_missing_uevent_as_a_candidate_local_error() {
    let fixture = Fixture::new();
    fixture.input("input0", "Generic Touchpad", None);
    fixture.input("input1", "Generic Touchpad", Some(HID));
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    assert_eq!(inventory.candidates.len(), 2);
    assert_eq!(
        inventory.candidates[0].hid.as_ref().unwrap_err().kind(),
        ErrorKind::NotFound
    );
    assert!(inventory.candidates[1].hid.is_ok());
    assert!(inventory.unreadable_inputs.is_empty());
}

#[test]
fn rejects_missing_empty_and_duplicate_required_hid_fields() {
    for field in ["HID_NAME", "HID_ID", "DRIVER"] {
        let without = HID
            .lines()
            .filter(|line| !line.starts_with(&format!("{field}=")))
            .collect::<Vec<_>>()
            .join("\n");
        for uevent in [
            without.clone(),
            format!("{without}\n{field}=   \n"),
            format!("{HID}{field}=duplicate\n"),
        ] {
            let fixture = Fixture::new();
            fixture.input("input0", "Generic Touchpad", Some(&uevent));
            let inventory = inventory_touchpads(fixture.root()).expect("inventory");
            assert_eq!(inventory.candidates.len(), 1);
            assert_eq!(
                inventory.candidates[0].hid.as_ref().unwrap_err().kind(),
                ErrorKind::InvalidData,
                "{field}: {uevent}"
            );
        }
    }
}

#[test]
fn rejects_malformed_hid_ids() {
    for id in [
        "018:000004F3:00002A00",
        "0018:00004F3:00002A00",
        "0018:000004F3:0002A00",
        "0018:000004FG:00002A00",
        "0018:000004F3:00002A00:0000",
        "0018000004F300002A00",
    ] {
        let fixture = Fixture::new();
        fixture.input(
            "input0",
            "Generic Touchpad",
            Some(&HID.replace("0018:000004F3:000031F7", id)),
        );
        let inventory = inventory_touchpads(fixture.root()).expect("inventory");
        assert_eq!(
            inventory.candidates[0].hid.as_ref().unwrap_err().kind(),
            ErrorKind::InvalidData,
            "{id}"
        );
    }
}

#[test]
fn preserves_invalid_utf8_read_errors() {
    let fixture = Fixture::new();
    fixture.input("input0", "Generic Touchpad", Some(HID));
    fixture.input("input1", "Generic Touchpad", Some(HID));
    fs::write(fixture.root().join("input0/name"), [0xff]).expect("invalid name");
    fs::write(fixture.root().join("input1/device/uevent"), [0xff]).expect("invalid uevent");
    let inventory = inventory_touchpads(fixture.root()).expect("inventory");
    assert_eq!(
        inventory.unreadable_inputs[0].source.kind(),
        ErrorKind::InvalidData
    );
    assert_eq!(
        inventory.candidates[0].hid.as_ref().unwrap_err().kind(),
        ErrorKind::InvalidData
    );
}

#[test]
fn empty_root_is_an_empty_inventory() {
    let fixture = Fixture::new();
    let inventory = inventory_touchpads(fixture.root()).expect("empty inventory");
    assert!(inventory.candidates.is_empty());
    assert!(inventory.unreadable_inputs.is_empty());
}

#[test]
fn root_errors_are_not_reported_as_empty_inventory() {
    let fixture = Fixture::new();
    let missing = inventory_touchpads(&fixture.root().join("missing")).unwrap_err();
    assert_eq!(missing.kind(), ErrorKind::NotFound);
    fs::write(fixture.root().join("file"), "not a directory").expect("file root");
    assert!(inventory_touchpads(&fixture.root().join("file")).is_err());
}
