//! Lock-held inert history evidence. No host writer, replay or restoration authority.

mod writer;
pub use writer::LockedHistory;

use super::checkpoint::CheckpointState;
use super::journal::{self, JournalRead};
use super::owner_lock::OwnerLock;
use super::transition_record::{MAX_ENTRY_BYTES, MAX_HISTORY_ENTRIES, inspect_history};
use super::typed_record::PreparedRecord;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};

const O_DIRECTORY: i32 = 0o200000;
const O_NOFOLLOW: i32 = 0o400000;
const O_NONBLOCK: i32 = 0o4000;

const ROOT: &str = "history-v1";
const FORMAT: &[u8] = b"TOUCH-HISTORY\0\x01";

/// Classification only; no recovered checkpoint, append, resume or return authority.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HistoryInspection {
    Absent,
    Uncertain,
    Advisory(CheckpointState),
}

/// Inspect without modifying history. Acquiring the advisory owner lock may
/// create and sync `owner.lock`; reads may update access times. Lock failures
/// are errors, not absence. The caller must exclusively control the parent and
/// trust its ancestors. This non-atomic snapshot does not protect against same-UID
/// writers ignoring the advisory lock, authenticate writer/device/session identity,
/// or establish durability. No returned state permits replay or restoration.
pub fn inspect_persisted_history(parent: &Path) -> io::Result<HistoryInspection> {
    let lock = OwnerLock::acquire(parent)?;
    Ok(inspect_locked(parent, &lock, || {}).unwrap_or(HistoryInspection::Uncertain))
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "uncertain history evidence")
}

fn same_metadata(left: &Metadata, right: &Metadata) -> bool {
    (
        left.dev(),
        left.ino(),
        left.uid(),
        left.mode(),
        left.nlink(),
        left.len(),
        left.mtime(),
        left.mtime_nsec(),
        left.ctime(),
        left.ctime_nsec(),
    ) == (
        right.dev(),
        right.ino(),
        right.uid(),
        right.mode(),
        right.nlink(),
        right.len(),
        right.mtime(),
        right.mtime_nsec(),
        right.ctime(),
        right.ctime_nsec(),
    )
}

fn verify_path(path: &Path, expected: &Metadata) -> io::Result<()> {
    if !same_metadata(&fs::symlink_metadata(path)?, expected) {
        return Err(invalid());
    }
    Ok(())
}

fn require_absent(path: &Path) -> io::Result<()> {
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error),
        Ok(_) => Err(invalid()),
    }
}

fn open_directory(path: &Path, uid: u32) -> io::Result<File> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK)
        .open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_dir() || metadata.uid() != uid || metadata.mode() & 0o7777 != 0o700 {
        return Err(invalid());
    }
    verify_path(path, &metadata)?;
    Ok(file)
}

fn pinned_directory(file: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}/.", file.as_raw_fd()))
}

fn names(directory: &Path) -> io::Result<Vec<String>> {
    let mut names = Vec::new();
    for entry in fs::read_dir(directory)? {
        if names.len() == MAX_HISTORY_ENTRIES + 2 {
            return Err(invalid());
        }
        names.push(entry?.file_name().into_string().map_err(|_| invalid())?);
    }
    if names.len() < 2 {
        return Err(invalid());
    }
    names.sort();
    let mut expected = vec!["format".to_owned(), "prepared".to_owned()];
    expected.extend((1..=names.len() - 2).map(|index| format!("step-{index:02}")));
    if names != expected {
        return Err(invalid());
    }
    Ok(names)
}

struct EvidenceFile {
    file: File,
    path: PathBuf,
    metadata: Metadata,
    bytes: Vec<u8>,
}

impl EvidenceFile {
    fn read(path: PathBuf, uid: u32, limit: usize) -> io::Result<Self> {
        let mut file = OpenOptions::new()
            .read(true)
            .custom_flags(O_NOFOLLOW | O_NONBLOCK)
            .open(&path)?;
        let metadata = file.metadata()?;
        if !metadata.is_file()
            || metadata.uid() != uid
            || metadata.mode() & 0o7777 != 0o600
            || metadata.nlink() != 1
            || metadata.len() == 0
            || metadata.len() > limit as u64
        {
            return Err(invalid());
        }
        let mut bytes = Vec::new();
        (&mut file)
            .take((limit + 1) as u64)
            .read_to_end(&mut bytes)?;
        if bytes.len() as u64 != metadata.len() {
            return Err(invalid());
        }
        let evidence = Self {
            file,
            path,
            metadata,
            bytes,
        };
        evidence.verify()?;
        Ok(evidence)
    }

    fn verify(&self) -> io::Result<()> {
        if !same_metadata(&self.file.metadata()?, &self.metadata) {
            return Err(invalid());
        }
        verify_path(&self.path, &self.metadata)
    }
}

// The callback is private and used by tests to change paths at a deterministic
// boundary. Production supplies a no-op; no caller-controlled hook is exposed.
fn inspect_locked(
    original_parent: &Path,
    lock: &OwnerLock,
    before_final_check: impl FnOnce(),
) -> io::Result<HistoryInspection> {
    inspect_expected(original_parent, lock, None, before_final_check)
}

fn inspect_expected(
    original_parent: &Path,
    lock: &OwnerLock,
    expected: Option<(&[u8], &[Vec<u8>])>,
    before_final_check: impl FnOnce(),
) -> io::Result<HistoryInspection> {
    let parent = lock.pinned_directory();
    let parent_metadata = fs::metadata(&parent)?;
    verify_path(original_parent, &parent_metadata)?;
    let legacy = parent.join("trial");
    require_absent(&legacy)?;
    let root_path = parent.join(ROOT);
    match fs::symlink_metadata(&root_path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            before_final_check();
            require_absent(&legacy)?;
            require_absent(&root_path)?;
            verify_path(original_parent, &parent_metadata)?;
            return Ok(HistoryInspection::Absent);
        }
        Err(error) => return Err(error),
        Ok(_) => {}
    }
    let root = open_directory(&root_path, parent_metadata.uid())?;
    let root_metadata = root.metadata()?;
    let pinned = pinned_directory(&root);
    let initial_names = names(&pinned)?;
    let format = EvidenceFile::read(pinned.join("format"), parent_metadata.uid(), FORMAT.len())?;
    if format.bytes != FORMAT {
        return Err(invalid());
    }
    let prepared_path = pinned.join("prepared");
    let prepared_directory = open_directory(&prepared_path, parent_metadata.uid())?;
    let prepared_metadata = prepared_directory.metadata()?;
    let prepared_pinned = pinned_directory(&prepared_directory);
    let record_path = prepared_pinned.join("record");
    let record_metadata = fs::symlink_metadata(&record_path)?;
    let JournalRead::Evidence(payload) = journal::read_validated(&prepared_pinned)? else {
        return Err(invalid());
    };
    let prepared = PreparedRecord::decode(&payload).map_err(|_| invalid())?;
    let mut steps = Vec::new();
    for name in initial_names.iter().skip(2) {
        steps.push(EvidenceFile::read(
            pinned.join(name),
            parent_metadata.uid(),
            MAX_ENTRY_BYTES,
        )?);
    }
    if let Some((expected_payload, expected_steps)) = expected {
        if payload != expected_payload
            || steps.len() != expected_steps.len()
            || steps
                .iter()
                .zip(expected_steps)
                .any(|(actual, expected)| &actual.bytes != expected)
        {
            return Err(invalid());
        }
    }
    let entries: Vec<&[u8]> = steps.iter().map(|step| step.bytes.as_slice()).collect();
    let state = inspect_history(&prepared, &entries).map_err(|_| invalid())?;
    before_final_check();
    format.verify()?;
    for step in &steps {
        step.verify()?;
    }
    verify_path(&record_path, &record_metadata)?;
    if !matches!(journal::read_validated(&prepared_pinned)?, JournalRead::Evidence(ref current) if current == &payload)
        || names(&pinned)? != initial_names
    {
        return Err(invalid());
    }
    verify_path(&prepared_path, &prepared_metadata)?;
    verify_path(&root_path, &root_metadata)?;
    require_absent(&legacy)?;
    verify_path(original_parent, &parent_metadata)?;
    Ok(HistoryInspection::Advisory(state))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::touch_routing::journal;
    use crate::touch_routing::typed_record::PreparedRecord;
    use crate::touch_routing::{
        TouchDevice, TouchMatrix, TouchOutput, TouchProperties, TouchProperty,
    };
    use std::fs::{self, OpenOptions};
    use std::io::Write;
    use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);

    pub(super) struct Fixture(pub(super) PathBuf);
    impl Fixture {
        pub(super) fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-history-store-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700).create(&path).unwrap();
            Self(path)
        }

        pub(super) fn populate(&self, prepared: &PreparedRecord, entries: &[Vec<u8>]) {
            journal::initialize(&self.0, ROOT).unwrap();
            let root = self.0.join(ROOT);
            Self::write(&root.join("format"), FORMAT);
            journal::initialize(&root, "prepared").unwrap();
            journal::prepare(&root.join("prepared"), &prepared.encode().unwrap()).unwrap();
            for (index, bytes) in entries.iter().enumerate() {
                Self::write(&root.join(format!("step-{:02}", index + 1)), bytes);
            }
            fs::File::open(root).unwrap().sync_all().unwrap();
        }

        pub(super) fn write(path: &Path, bytes: &[u8]) {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(path)
                .unwrap();
            file.set_permissions(fs::Permissions::from_mode(0o600))
                .unwrap();
            file.write_all(bytes).unwrap();
            file.sync_all().unwrap();
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    pub(super) fn prepared(first: TouchProperty) -> PreparedRecord {
        let upper = TouchOutput {
            name: "eDP".into(),
            connected: true,
            enabled: true,
            x: 0,
            y: 0,
            width: 1920,
            height: 1080,
            scale: 1.0,
            rotation: 1,
        };
        let mut lower = upper.clone();
        lower.name = "DisplayPort-0".into();
        lower.y = 1080;
        let before = TouchProperties {
            calibration: TouchMatrix::IDENTITY,
            transformation: TouchMatrix::IDENTITY,
        };
        PreparedRecord {
            session: "caller-session".into(),
            xinput_id: 17,
            device_node: "/dev/input/event9".into(),
            lifetime: "caller-lifetime".into(),
            device_snapshot: TouchDevice {
                name: "ELAN".into(),
                vendor: 1,
                product: 2,
                physical: true,
                finger: true,
            },
            output_snapshots: [upper, lower],
            output_name: "eDP".into(),
            first,
            before,
            proposed: TouchProperties {
                calibration: TouchMatrix([0.5, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]),
                transformation: TouchMatrix([1.0, 0.0, 0.0, 0.0, 0.5, 0.5, 0.0, 0.0, 1.0]),
            },
        }
    }

    pub(super) fn entries(prepared: &PreparedRecord, first_only: bool) -> Vec<Vec<u8>> {
        use crate::touch_routing::transition_record::{
            Acknowledgement, Transition, TransitionRecord,
        };
        let half = match prepared.first {
            TouchProperty::Calibration => TouchProperties {
                calibration: prepared.proposed.calibration,
                transformation: prepared.before.transformation,
            },
            TouchProperty::Transformation => TouchProperties {
                calibration: prepared.before.calibration,
                transformation: prepared.proposed.transformation,
            },
        };
        let ack = |readback| Acknowledgement {
            completed: true,
            readback,
        };
        let mut events = vec![
            Transition::BeginFirst,
            Transition::AcknowledgeFirst(ack(half)),
        ];
        if first_only {
            events.extend([
                Transition::BeginFirstOnlyReturn,
                Transition::AcknowledgeFirstOnlyReturn(ack(prepared.before)),
            ]);
        } else {
            events.extend([
                Transition::BeginSecond,
                Transition::AcknowledgeSecond(ack(prepared.proposed)),
                Transition::BeginCalibrationReturn,
                Transition::AcknowledgeCalibrationReturn(ack(TouchProperties {
                    calibration: prepared.before.calibration,
                    transformation: prepared.proposed.transformation,
                })),
                Transition::BeginTransformationReturn,
                Transition::AcknowledgeTransformationReturn(ack(prepared.before)),
            ]);
        }
        events
            .into_iter()
            .enumerate()
            .map(|(index, transition)| {
                TransitionRecord {
                    sequence: (index + 1) as u8,
                    transition,
                }
                .encode()
                .unwrap()
            })
            .collect()
    }

    fn inspect_with_hook(fixture: &Fixture, hook: impl FnOnce()) -> HistoryInspection {
        let lock = OwnerLock::acquire(&fixture.0).unwrap();
        inspect_locked(&fixture.0, &lock, hook).unwrap_or(HistoryInspection::Uncertain)
    }

    #[test]
    fn absent_requires_no_legacy_conflict_and_no_incomplete_root() {
        let fixture = Fixture::new();
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Absent
        );
        assert!(fixture.0.join("owner.lock").is_file());
        journal::initialize(&fixture.0, ROOT).unwrap();
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Uncertain
        );
        for with_history in [false, true] {
            for dangling in [false, true] {
                let fixture = Fixture::new();
                if with_history {
                    fixture.populate(&prepared(TouchProperty::Transformation), &[]);
                }
                if dangling {
                    std::os::unix::fs::symlink("missing", fixture.0.join("trial")).unwrap();
                } else {
                    journal::initialize(&fixture.0, "trial").unwrap();
                }
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap(),
                    HistoryInspection::Uncertain
                );
            }
        }
    }

    #[test]
    fn every_valid_persisted_prefix_is_only_advisory() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let prepared = prepared(first);
            for first_only in [false, true] {
                let all = entries(&prepared, first_only);
                for length in 0..=all.len() {
                    let fixture = Fixture::new();
                    fixture.populate(&prepared, &all[..length]);
                    let borrowed: Vec<&[u8]> = all[..length].iter().map(Vec::as_slice).collect();
                    let expected = inspect_history(&prepared, &borrowed).unwrap();
                    assert_eq!(
                        inspect_persisted_history(&fixture.0).unwrap(),
                        HistoryInspection::Advisory(expected)
                    );
                }
            }
        }
    }

    #[test]
    fn malformed_layout_format_typed_data_and_steps_never_become_absent() {
        use std::os::unix::ffi::OsStringExt;
        for case in [
            "missing-format",
            "missing-prepared",
            "empty-prepared",
            "extra-prepared",
            "partial-record",
            "typed-v1",
            "bad-format",
            "trailing-format",
            "gap",
            "wrong-sequence",
            "step-00",
            "step-09",
            "too-many",
            "extra",
            "non-utf8",
            "old-marker",
            "failed-ack",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let all = entries(&prepared, false);
            fixture.populate(&prepared, &[]);
            let root = fixture.0.join(ROOT);
            match case {
                "missing-format" => fs::remove_file(root.join("format")).unwrap(),
                "missing-prepared" => fs::remove_dir_all(root.join("prepared")).unwrap(),
                "empty-prepared" => fs::remove_file(root.join("prepared/record")).unwrap(),
                "extra-prepared" => Fixture::write(&root.join("prepared/extra"), b"x"),
                "partial-record" => fs::write(root.join("prepared/record"), b"partial").unwrap(),
                "typed-v1" => {
                    let path = root.join("prepared/record");
                    let mut bytes = fs::read(&path).unwrap();
                    let offset =
                        bytes.len() - prepared.encode().unwrap().len() + b"TOUCH-TYPED\0".len();
                    bytes[offset] = 1;
                    fs::write(path, bytes).unwrap();
                }
                "bad-format" => fs::write(root.join("format"), b"unknown").unwrap(),
                "trailing-format" => {
                    fs::write(root.join("format"), [FORMAT, b"x"].concat()).unwrap()
                }
                "gap" => Fixture::write(&root.join("step-02"), &all[1]),
                "wrong-sequence" => Fixture::write(&root.join("step-01"), &all[1]),
                "step-00" | "step-09" => Fixture::write(&root.join(case), &all[0]),
                "too-many" => {
                    for index in 1..=9 {
                        Fixture::write(&root.join(format!("step-{index:02}")), &all[0]);
                    }
                }
                "extra" => Fixture::write(&root.join("extra"), b"x"),
                "non-utf8" => {
                    Fixture::write(&root.join(std::ffi::OsString::from_vec(vec![255])), b"x")
                }
                "old-marker" => {
                    Fixture::write(&root.join("step-01"), b"TOUCH-J10-BEGIN-FIRST\0\x01")
                }
                "failed-ack" => {
                    Fixture::write(&root.join("step-01"), &all[0]);
                    let mut bytes = all[1].clone();
                    bytes[b"TOUCH-STEP\0".len() + 3] = 0;
                    Fixture::write(&root.join("step-02"), &bytes);
                }
                _ => unreachable!(),
            }
            assert_eq!(
                inspect_persisted_history(&fixture.0).unwrap(),
                HistoryInspection::Uncertain,
                "{case}"
            );
            assert!(OwnerLock::acquire(&fixture.0).is_ok());
        }
    }

    #[test]
    fn unsafe_file_entries_are_refused_without_following_or_blocking() {
        use std::os::unix::ffi::OsStrExt;
        unsafe extern "C" {
            fn mkfifo(path: *const std::os::raw::c_char, mode: u32) -> i32;
        }
        for relative in ["format", "prepared/record", "step-01"] {
            for kind in [
                "symlink",
                "hardlink",
                "mode",
                "special-mode",
                "fifo",
                "socket",
                "directory",
                "oversized",
                "empty",
            ] {
                let fixture = Fixture::new();
                let prepared = prepared(TouchProperty::Transformation);
                fixture.populate(&prepared, &entries(&prepared, false)[..1]);
                let path = fixture.0.join(ROOT).join(relative);
                match kind {
                    "hardlink" => fs::hard_link(&path, fixture.0.join("other-link")).unwrap(),
                    "mode" => {
                        fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap()
                    }
                    "special-mode" => {
                        fs::set_permissions(&path, fs::Permissions::from_mode(0o4600)).unwrap()
                    }
                    "oversized" => fs::OpenOptions::new()
                        .write(true)
                        .open(&path)
                        .unwrap()
                        .set_len(70_000)
                        .unwrap(),
                    "empty" => fs::write(&path, b"").unwrap(),
                    _ => {
                        fs::remove_file(&path).unwrap();
                        match kind {
                            "symlink" => std::os::unix::fs::symlink("missing", &path).unwrap(),
                            "directory" => fs::create_dir(&path).unwrap(),
                            "socket" => {
                                let _socket =
                                    std::os::unix::net::UnixListener::bind(&path).unwrap();
                            }
                            "fifo" => {
                                let name =
                                    std::ffi::CString::new(path.as_os_str().as_bytes()).unwrap();
                                // SAFETY: name is a terminated path in our disposable private fixture.
                                assert_eq!(unsafe { mkfifo(name.as_ptr(), 0o600) }, 0);
                            }
                            _ => unreachable!(),
                        }
                    }
                }
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap(),
                    HistoryInspection::Uncertain,
                    "{relative}: {kind}"
                );
            }
        }
    }

    #[test]
    fn unsafe_directory_paths_and_parent_modes_are_refused() {
        for relative in [ROOT, "history-v1/prepared"] {
            for symlink in [false, true] {
                let fixture = Fixture::new();
                fixture.populate(&prepared(TouchProperty::Transformation), &[]);
                let path = fixture.0.join(relative);
                if symlink {
                    let saved = fixture.0.join("saved-dir");
                    fs::rename(&path, &saved).unwrap();
                    std::os::unix::fs::symlink(&saved, &path).unwrap();
                } else {
                    fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
                }
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap(),
                    HistoryInspection::Uncertain
                );
            }
        }
        let fixture = Fixture::new();
        fs::set_permissions(&fixture.0, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(inspect_persisted_history(&fixture.0).is_err());
    }

    #[test]
    fn path_replacement_in_place_mutation_and_late_entries_refuse_success() {
        for case in [
            "parent",
            "root",
            "prepared",
            "record",
            "format",
            "step",
            "mutate-record",
            "mutate-format",
            "mutate-step",
            "extra",
            "extra-prepared",
            "legacy",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let all = entries(&prepared, false);
            fixture.populate(&prepared, &all[..1]);
            let root = fixture.0.join(ROOT);
            let moved_parent = fixture.0.with_extension("moved");
            let result = inspect_with_hook(&fixture, || match case {
                "parent" => {
                    fs::rename(&fixture.0, &moved_parent).unwrap();
                    let mut builder = fs::DirBuilder::new();
                    builder.mode(0o700).create(&fixture.0).unwrap();
                }
                "root" => {
                    fs::rename(&root, fixture.0.join("saved-root")).unwrap();
                    fixture.populate(&prepared, &all[..1]);
                }
                "prepared" => {
                    fs::rename(root.join("prepared"), fixture.0.join("saved-prepared")).unwrap();
                    journal::initialize(&root, "prepared").unwrap();
                    journal::prepare(&root.join("prepared"), &prepared.encode().unwrap()).unwrap();
                }
                "extra" => Fixture::write(&root.join("extra"), b"x"),
                "extra-prepared" => Fixture::write(&root.join("prepared/extra"), b"x"),
                "legacy" => std::os::unix::fs::symlink("missing", fixture.0.join("trial")).unwrap(),
                _ => {
                    let name = match case {
                        "record" | "mutate-record" => "prepared/record",
                        "format" | "mutate-format" => "format",
                        _ => "step-01",
                    };
                    let path = root.join(name);
                    let mut bytes = fs::read(&path).unwrap();
                    if case.starts_with("mutate-") {
                        bytes[0] ^= 1;
                        fs::write(path, bytes).unwrap();
                    } else {
                        fs::rename(&path, fixture.0.join("saved-file")).unwrap();
                        Fixture::write(&path, &bytes);
                    }
                }
            });
            assert_eq!(result, HistoryInspection::Uncertain, "{case}");
            if moved_parent.exists() {
                fs::remove_dir_all(moved_parent).unwrap();
            }
        }
    }

    #[test]
    fn late_creation_never_returns_absent_and_lock_is_held_during_validation() {
        for legacy in [false, true] {
            let fixture = Fixture::new();
            assert_eq!(
                inspect_with_hook(&fixture, || {
                    if legacy {
                        std::os::unix::fs::symlink("missing", fixture.0.join("trial")).unwrap();
                    } else {
                        journal::initialize(&fixture.0, ROOT).unwrap();
                    }
                }),
                HistoryInspection::Uncertain
            );
        }
        let fixture = Fixture::new();
        fixture.populate(&prepared(TouchProperty::Transformation), &[]);
        assert_eq!(
            inspect_with_hook(&fixture, || {
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap_err().kind(),
                    io::ErrorKind::WouldBlock
                );
            }),
            HistoryInspection::Advisory(CheckpointState::Prepared)
        );
        assert!(OwnerLock::acquire(&fixture.0).is_ok());
    }

    #[test]
    fn valid_same_length_mutations_and_late_metadata_changes_are_refused() {
        for case in [
            "valid-record",
            "valid-step",
            "record-mode",
            "step-mode",
            "record-link",
            "step-link",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            fixture.populate(&prepared, &entries(&prepared, false)[..1]);
            let root = fixture.0.join(ROOT);
            assert_eq!(
                inspect_with_hook(&fixture, || {
                    let path = root.join(if case.contains("record") {
                        "prepared/record"
                    } else {
                        "step-01"
                    });
                    match case {
                        "valid-record" => {
                            let mut bytes = fs::read(&path).unwrap();
                            let label = b"caller-session";
                            let offset = bytes
                                .windows(label.len())
                                .position(|part| part == label)
                                .unwrap();
                            bytes[offset + label.len() - 1] = b'X';
                            fs::write(path, bytes).unwrap();
                        }
                        "valid-step" => {
                            let mut bytes = fs::read(&path).unwrap();
                            bytes[b"TOUCH-STEP\0".len() + 2] = 3;
                            assert!(
                                crate::touch_routing::transition_record::TransitionRecord::decode(
                                    &bytes
                                )
                                .is_ok()
                            );
                            fs::write(path, bytes).unwrap();
                        }
                        "record-mode" | "step-mode" => {
                            fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap()
                        }
                        _ => fs::hard_link(path, fixture.0.join("late-link")).unwrap(),
                    }
                }),
                HistoryInspection::Uncertain,
                "{case}"
            );
        }
    }

    #[test]
    fn replacing_an_absent_parent_never_reports_absent() {
        let fixture = Fixture::new();
        let moved = fixture.0.with_extension("moved");
        let result = inspect_with_hook(&fixture, || {
            fs::rename(&fixture.0, &moved).unwrap();
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700).create(&fixture.0).unwrap();
        });
        assert_eq!(result, HistoryInspection::Uncertain);
        fs::remove_dir_all(moved).unwrap();
    }

    pub(super) fn snapshot(root: &Path) -> Vec<(PathBuf, u32, u64, Vec<u8>)> {
        fn visit(root: &Path, path: &Path, result: &mut Vec<(PathBuf, u32, u64, Vec<u8>)>) {
            let metadata = fs::symlink_metadata(path).unwrap();
            let bytes = if metadata.is_file() {
                fs::read(path).unwrap()
            } else {
                vec![]
            };
            result.push((
                path.strip_prefix(root).unwrap().to_owned(),
                metadata.mode(),
                metadata.ino(),
                bytes,
            ));
            if metadata.is_dir() {
                for entry in fs::read_dir(path).unwrap() {
                    visit(root, &entry.unwrap().path(), result);
                }
            }
        }
        let mut result = Vec::new();
        visit(root, root, &mut result);
        result.sort();
        result
    }

    #[test]
    fn process_inspection_preserves_history_bytes_names_modes_and_inodes() {
        let fixture = Fixture::new();
        let prepared = prepared(TouchProperty::Transformation);
        fixture.populate(&prepared, &entries(&prepared, false)[..4]);
        let before = snapshot(&fixture.0.join(ROOT));
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::history_store::tests::inspection_child")
            .env("DUO_HISTORY_INSPECT_PARENT", &fixture.0)
            .status()
            .unwrap();
        assert!(result.success());
        assert_eq!(snapshot(&fixture.0.join(ROOT)), before);
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::BothConfirmed)
        );
        assert_eq!(snapshot(&fixture.0.join(ROOT)), before);
        assert_eq!(
            fs::metadata(fixture.0.join("owner.lock")).unwrap().mode() & 0o7777,
            0o600
        );
    }

    #[test]
    fn another_process_is_refused_while_reader_holds_owner_lock() {
        let fixture = Fixture::new();
        fixture.populate(&prepared(TouchProperty::Transformation), &[]);
        assert_eq!(
            inspect_with_hook(&fixture, || {
                let result = std::process::Command::new(std::env::current_exe().unwrap())
                    .arg("--exact")
                    .arg("touch_routing::history_store::tests::inspection_child")
                    .env("DUO_HISTORY_INSPECT_PARENT", &fixture.0)
                    .env("DUO_HISTORY_EXPECT_BUSY", "1")
                    .status()
                    .unwrap();
                assert!(result.success());
            }),
            HistoryInspection::Advisory(CheckpointState::Prepared)
        );
    }

    #[test]
    fn inspection_child() {
        let Some(parent) = std::env::var_os("DUO_HISTORY_INSPECT_PARENT") else {
            return;
        };
        if std::env::var_os("DUO_HISTORY_EXPECT_BUSY").is_some() {
            assert_eq!(
                inspect_persisted_history(Path::new(&parent))
                    .unwrap_err()
                    .kind(),
                io::ErrorKind::WouldBlock
            );
        } else {
            assert_eq!(
                inspect_persisted_history(Path::new(&parent)).unwrap(),
                HistoryInspection::Advisory(CheckpointState::BothConfirmed)
            );
        }
    }

    #[test]
    fn prepared_disk_history_is_advisory_not_an_append_capability() {
        let fixture = Fixture::new();
        fixture.populate(&prepared(TouchProperty::Transformation), &[]);
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::Prepared)
        );
    }
}
