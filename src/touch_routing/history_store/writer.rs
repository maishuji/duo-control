//! New-trial-only evidence writing; never a device writer or recovery owner.

use super::*;
use crate::touch_routing::transition_record::{Transition, TransitionRecord};
use std::io::Write;
use std::os::unix::fs::PermissionsExt;

/// Owns one newly created inert history until drop; never reopened or cloned.
/// This process-bound value writes evidence only, not a device or recovery action.
#[derive(Debug)]
pub struct LockedHistory {
    lock: OwnerLock,
    parent: PathBuf,
    root: File,
    root_metadata: Metadata,
    frozen: Vec<(PathBuf, Metadata)>,
    prepared: PreparedRecord,
    prepared_bytes: Vec<u8>,
    entries: Vec<Vec<u8>>,
    creator_pid: u32,
    eligible: bool,
    state: CheckpointState,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CreationPhase {
    BeforeRoot,
    AfterRoot,
    AfterFormat,
    AfterPreparedDirectory,
    AfterPrepared,
}

trait HistoryIo {
    fn created(&mut self, _file: &File) -> io::Result<()> {
        Ok(())
    }
    fn write_all(&mut self, file: &mut File, bytes: &[u8]) -> io::Result<()>;
    fn sync_file(&mut self, file: &File) -> io::Result<()>;
    fn sync_directory(&mut self, directory: &File) -> io::Result<()>;
}

struct FileHistoryIo;
impl HistoryIo for FileHistoryIo {
    fn write_all(&mut self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
        file.write_all(bytes)
    }
    fn sync_file(&mut self, file: &File) -> io::Result<()> {
        file.sync_all()
    }
    fn sync_directory(&mut self, directory: &File) -> io::Result<()> {
        directory.sync_all()
    }
}

fn write_new(
    directory: &File,
    name: &str,
    bytes: &[u8],
    operations: &mut impl HistoryIo,
) -> io::Result<EvidenceFile> {
    let path = pinned_directory(directory).join(name);
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(O_NOFOLLOW | O_NONBLOCK)
        .open(&path)?;
    file.set_permissions(fs::Permissions::from_mode(0o600))?;
    let metadata = file.metadata()?;
    if !metadata.is_file()
        || metadata.uid() != directory.metadata()?.uid()
        || metadata.mode() & 0o7777 != 0o600
        || metadata.nlink() != 1
    {
        return Err(invalid());
    }
    operations.created(&file)?;
    operations.write_all(&mut file, bytes)?;
    operations.sync_file(&file)?;
    let evidence = EvidenceFile::read(path.clone(), metadata.uid(), bytes.len())?;
    if evidence.bytes != bytes {
        return Err(invalid());
    }
    verify_path(&path, &file.metadata()?)?;
    operations.sync_directory(directory)?;
    evidence.verify()?;
    verify_path(&path, &file.metadata()?)?;
    Ok(evidence)
}

fn same_directory_identity(left: &Metadata, right: &Metadata) -> bool {
    (
        left.dev(),
        left.ino(),
        left.uid(),
        left.mode(),
        left.nlink(),
    ) == (
        right.dev(),
        right.ino(),
        right.uid(),
        right.mode(),
        right.nlink(),
    )
}

impl LockedHistory {
    /// Create only a new history under an absolute, durably established private
    /// parent with trusted ancestors. Existing legacy or versioned evidence is
    /// never adopted, overwritten or removed. Failed creation may leave partial
    /// evidence; even complete evidence after restart cannot produce a live owner.
    pub fn create(parent: &Path, prepared: &PreparedRecord) -> io::Result<Self> {
        Self::create_using(parent, prepared, &mut FileHistoryIo, |_| Ok(()))
    }

    fn create_using(
        parent: &Path,
        prepared: &PreparedRecord,
        operations: &mut impl HistoryIo,
        check: impl FnMut(CreationPhase) -> io::Result<()>,
    ) -> io::Result<Self> {
        Self::create_prepared_using(parent, prepared, operations, check, journal::prepare)
    }

    fn create_prepared_using(
        parent: &Path,
        prepared: &PreparedRecord,
        operations: &mut impl HistoryIo,
        mut check: impl FnMut(CreationPhase) -> io::Result<()>,
        prepare_record: impl FnOnce(&Path, &[u8]) -> io::Result<journal::JournalState>,
    ) -> io::Result<Self> {
        if !parent.is_absolute() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "history parent must be absolute",
            ));
        }
        let creator_pid = std::process::id();
        let prepared_bytes = prepared.encode().map_err(|_| invalid())?;
        if inspect_history(prepared, &[]).map_err(|_| invalid())? != CheckpointState::Prepared {
            return Err(invalid());
        }
        let lock = OwnerLock::acquire(parent)?;
        if inspect_locked(parent, &lock, || {})? != HistoryInspection::Absent {
            return Err(invalid());
        }
        let pinned_parent = lock.pinned_directory();
        let uid = fs::metadata(&pinned_parent)?.uid();
        check(CreationPhase::BeforeRoot)?;
        journal::initialize(&pinned_parent, ROOT)?;
        check(CreationPhase::AfterRoot)?;
        let root_path = pinned_parent.join(ROOT);
        let root = open_directory(&root_path, uid)?;
        let format = write_new(&root, "format", FORMAT, operations)?;
        check(CreationPhase::AfterFormat)?;
        let pinned = pinned_directory(&root);
        journal::initialize(&pinned, "prepared")?;
        let prepared_directory = open_directory(&pinned.join("prepared"), uid)?;
        check(CreationPhase::AfterPreparedDirectory)?;
        let prepared_pinned = pinned_directory(&prepared_directory);
        prepare_record(&prepared_pinned, &prepared_bytes)?;
        let record_path = prepared_pinned.join("record");
        let record_metadata = fs::symlink_metadata(&record_path)?;
        check(CreationPhase::AfterPrepared)?;
        format.verify()?;
        verify_path(&record_path, &record_metadata)?;
        verify_path(&pinned.join("prepared"), &prepared_directory.metadata()?)?;
        verify_path(&root_path, &root.metadata()?)?;
        let entries = Vec::new();
        if inspect_expected(parent, &lock, Some((&prepared_bytes, &entries)), || {})?
            != HistoryInspection::Advisory(CheckpointState::Prepared)
        {
            return Err(invalid());
        }
        let root_metadata = root.metadata()?;
        let mut frozen_paths = vec![
            parent.to_owned(),
            pinned.join("prepared"),
            pinned.join("prepared/record"),
        ];
        frozen_paths.extend(
            names(&pinned)?
                .into_iter()
                .filter(|name| name != "prepared")
                .map(|name| pinned.join(name)),
        );
        let frozen = frozen_paths
            .into_iter()
            .map(|path| fs::symlink_metadata(&path).map(|metadata| (path, metadata)))
            .collect::<io::Result<Vec<_>>>()?;
        Ok(Self {
            lock,
            parent: parent.to_owned(),
            root,
            root_metadata,
            frozen,
            prepared: prepared.clone(),
            prepared_bytes,
            entries,
            creator_pid,
            eligible: true,
            state: CheckpointState::Prepared,
        })
    }

    /// Current advisory evidence only. Failure poisons the live instance, not
    /// necessarily the structurally readable disk bytes. No state authorizes I/O
    /// against a device, replay, continuation after restart or restoration.
    pub fn evidence_state(&self) -> CheckpointState {
        self.state
    }

    /// Append one caller-asserted transition exclusively and sync file then root
    /// before returning. Every refusal/error consumes this owner's eligibility;
    /// no automatic retry, replacement, deletion or cross-process transfer occurs.
    /// Matching readbacks and caller assertions are not authenticated completion.
    pub fn append_evidence(&mut self, transition: Transition) -> io::Result<CheckpointState> {
        self.append_using(transition, &mut FileHistoryIo, || Ok(()))
    }

    fn verify_snapshot(&self, root_may_change: bool) -> io::Result<()> {
        for (path, expected) in &self.frozen {
            verify_path(path, expected)?;
        }
        let current = self.root.metadata()?;
        if if root_may_change {
            !same_directory_identity(&current, &self.root_metadata)
        } else {
            !same_metadata(&current, &self.root_metadata)
        } {
            return Err(invalid());
        }
        verify_path(&self.lock.pinned_directory().join(ROOT), &current)
    }

    fn append_using(
        &mut self,
        transition: Transition,
        operations: &mut impl HistoryIo,
        before_final_check: impl FnOnce() -> io::Result<()>,
    ) -> io::Result<CheckpointState> {
        let eligible = self.eligible;
        let previous = self.state;
        self.eligible = false;
        self.state = CheckpointState::Uncertain;
        if !eligible
            || self.creator_pid != std::process::id()
            || self.entries.len() >= MAX_HISTORY_ENTRIES
        {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "no eligible live history owner",
            ));
        }
        self.verify_snapshot(false)?;
        if inspect_expected(
            &self.parent,
            &self.lock,
            Some((&self.prepared_bytes, &self.entries)),
            || {},
        )? != HistoryInspection::Advisory(previous)
        {
            return Err(invalid());
        }
        let record = TransitionRecord {
            sequence: (self.entries.len() + 1) as u8,
            transition,
        }
        .encode()
        .map_err(|_| invalid())?;
        let mut candidate = self.entries.clone();
        candidate.push(record.clone());
        let borrowed: Vec<&[u8]> = candidate.iter().map(Vec::as_slice).collect();
        let state = inspect_history(&self.prepared, &borrowed).map_err(|_| invalid())?;
        let name = format!("step-{:02}", candidate.len());
        let evidence = write_new(&self.root, &name, &record, operations)?;
        before_final_check()?;
        self.verify_snapshot(true)?;
        if inspect_expected(
            &self.parent,
            &self.lock,
            Some((&self.prepared_bytes, &candidate)),
            || {},
        )? != HistoryInspection::Advisory(state)
        {
            return Err(invalid());
        }
        evidence.verify()?;
        self.verify_snapshot(true)?;
        let root_metadata = self.root.metadata()?;
        self.frozen.push((evidence.path, evidence.metadata));
        self.root_metadata = root_metadata;
        self.entries = candidate;
        self.state = state;
        self.eligible = true;
        Ok(state)
    }
}

#[cfg(test)]
mod tests {
    use super::super::tests::{Fixture, entries, prepared, snapshot};
    use super::*;
    use crate::touch_routing::TouchProperty;

    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum Failure {
        Create,
        Write,
        PartialWrite,
        CompleteWrite,
        FileSync,
        DirectorySync,
    }

    struct FaultIo {
        failure: Option<Failure>,
        calls: Vec<&'static str>,
    }
    impl HistoryIo for FaultIo {
        fn created(&mut self, _file: &File) -> io::Result<()> {
            self.calls.push("create");
            if self.failure == Some(Failure::Create) {
                Err(io::Error::from_raw_os_error(5))
            } else {
                Ok(())
            }
        }
        fn write_all(&mut self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
            self.calls.push("write");
            if self.failure == Some(Failure::Write) {
                return Err(io::Error::from_raw_os_error(28));
            }
            if self.failure == Some(Failure::PartialWrite) {
                file.write_all(&bytes[..bytes.len() / 2])?;
                return Err(io::Error::from_raw_os_error(28));
            }
            file.write_all(bytes)?;
            if self.failure == Some(Failure::CompleteWrite) {
                return Err(io::Error::from_raw_os_error(5));
            }
            Ok(())
        }
        fn sync_file(&mut self, file: &File) -> io::Result<()> {
            self.calls.push("file-sync");
            if self.failure == Some(Failure::FileSync) {
                Err(io::Error::from_raw_os_error(5))
            } else {
                file.sync_all()
            }
        }
        fn sync_directory(&mut self, file: &File) -> io::Result<()> {
            self.calls.push("directory-sync");
            if self.failure == Some(Failure::DirectorySync) {
                Err(io::Error::from_raw_os_error(5))
            } else {
                file.sync_all()
            }
        }
    }

    fn transitions(prepared: &PreparedRecord, first_only: bool) -> Vec<Transition> {
        entries(prepared, first_only)
            .iter()
            .map(|bytes| TransitionRecord::decode(bytes).unwrap().transition)
            .collect()
    }

    #[test]
    fn both_branches_persist_in_order_and_cannot_restart_as_live_owners() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            for first_only in [false, true] {
                let fixture = Fixture::new();
                let prepared = prepared(first);
                let all = entries(&prepared, first_only);
                let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
                for (index, bytes) in all.iter().enumerate() {
                    let event = TransitionRecord::decode(bytes).unwrap().transition;
                    let borrowed: Vec<&[u8]> = all[..=index].iter().map(Vec::as_slice).collect();
                    let expected = inspect_history(&prepared, &borrowed).unwrap();
                    assert_eq!(owner.append_evidence(event).unwrap(), expected);
                    assert_eq!(owner.evidence_state(), expected);
                    assert_eq!(
                        fs::read(fixture.0.join(ROOT).join(format!("step-{:02}", index + 1)))
                            .unwrap(),
                        *bytes
                    );
                    assert_eq!(
                        inspect_locked(&fixture.0, &owner.lock, || {}).unwrap(),
                        HistoryInspection::Advisory(expected)
                    );
                }
                let before = snapshot(&fixture.0.join(ROOT));
                assert!(owner.append_evidence(Transition::BeginFirst).is_err());
                assert_eq!(snapshot(&fixture.0.join(ROOT)), before);
                drop(owner);
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap(),
                    HistoryInspection::Advisory(CheckpointState::Returned)
                );
                assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
                assert_eq!(snapshot(&fixture.0.join(ROOT)), before);
            }
        }
    }

    #[test]
    fn creation_refuses_existing_or_legacy_namespaces_without_mutation() {
        for case in [
            "legacy",
            "legacy-link",
            "root-empty",
            "root-complete",
            "root-link",
            "root-file",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            match case {
                "legacy" => journal::initialize(&fixture.0, "trial").unwrap(),
                "legacy-link" => {
                    std::os::unix::fs::symlink("missing", fixture.0.join("trial")).unwrap()
                }
                "root-empty" => journal::initialize(&fixture.0, ROOT).unwrap(),
                "root-complete" => fixture.populate(&prepared, &[]),
                "root-link" => std::os::unix::fs::symlink("missing", fixture.0.join(ROOT)).unwrap(),
                _ => Fixture::write(&fixture.0.join(ROOT), b"existing"),
            }
            let path = fixture.0.join(if case.starts_with("legacy") {
                "trial"
            } else {
                ROOT
            });
            let before = fs::symlink_metadata(&path).unwrap();
            assert!(
                LockedHistory::create(&fixture.0, &prepared).is_err(),
                "{case}"
            );
            assert!(
                same_metadata(&before, &fs::symlink_metadata(&path).unwrap()),
                "{case}"
            );
        }
        let fixture = Fixture::new();
        let mut bad = prepared(TouchProperty::Transformation);
        bad.session.clear();
        assert!(LockedHistory::create(&fixture.0, &bad).is_err());
        assert!(require_absent(&fixture.0.join(ROOT)).is_ok());
        assert!(
            LockedHistory::create(Path::new("."), &prepared(TouchProperty::Transformation))
                .is_err()
        );
    }

    #[test]
    fn invalid_append_and_pid_mismatch_poison_before_filesystem_mutation() {
        use crate::touch_routing::transition_record::Acknowledgement;
        for case in ["order", "false-ack", "bad-readback", "pid"] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
            let mut event = Transition::BeginSecond;
            if matches!(case, "false-ack" | "bad-readback") {
                owner.append_evidence(Transition::BeginFirst).unwrap();
                event = Transition::AcknowledgeFirst(Acknowledgement {
                    completed: case != "false-ack",
                    readback: prepared.before,
                });
            }
            if case == "pid" {
                owner.creator_pid = std::process::id().wrapping_add(1);
                event = Transition::BeginFirst;
            }
            let before = snapshot(&fixture.0.join(ROOT));
            assert!(owner.append_evidence(event).is_err());
            assert!(!owner.eligible);
            assert_eq!(owner.evidence_state(), CheckpointState::Uncertain);
            owner.creator_pid = std::process::id();
            assert!(owner.append_evidence(Transition::BeginFirst).is_err());
            assert_eq!(snapshot(&fixture.0.join(ROOT)), before);
            assert_eq!(
                OwnerLock::acquire(&fixture.0).unwrap_err().kind(),
                io::ErrorKind::WouldBlock
            );
        }
    }

    #[test]
    fn format_and_step_io_failures_preserve_evidence_without_live_retry() {
        for failure in [
            Failure::Create,
            Failure::Write,
            Failure::PartialWrite,
            Failure::CompleteWrite,
            Failure::FileSync,
            Failure::DirectorySync,
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let mut operations = FaultIo {
                failure: Some(failure),
                calls: vec![],
            };
            assert!(
                LockedHistory::create_using(&fixture.0, &prepared, &mut operations, |_| Ok(()))
                    .is_err()
            );
            assert_eq!(
                inspect_persisted_history(&fixture.0).unwrap(),
                HistoryInspection::Uncertain
            );
            assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
            for ack in [false, true] {
                let fixture = Fixture::new();
                let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
                let all = transitions(&prepared, false);
                if ack {
                    owner.append_evidence(all[0]).unwrap();
                }
                let event = all[usize::from(ack)];
                let prepared_before =
                    fs::read(fixture.0.join(ROOT).join("prepared/record")).unwrap();
                let mut operations = FaultIo {
                    failure: Some(failure),
                    calls: vec![],
                };
                let error = owner
                    .append_using(event, &mut operations, || Ok(()))
                    .unwrap_err();
                assert_eq!(
                    error.raw_os_error(),
                    Some(
                        if matches!(failure, Failure::Write | Failure::PartialWrite) {
                            28
                        } else {
                            5
                        }
                    )
                );
                let calls = operations.calls.clone();
                assert_eq!(
                    calls,
                    match failure {
                        Failure::Create => vec!["create"],
                        Failure::Write | Failure::PartialWrite | Failure::CompleteWrite =>
                            vec!["create", "write"],
                        Failure::FileSync => vec!["create", "write", "file-sync"],
                        Failure::DirectorySync =>
                            vec!["create", "write", "file-sync", "directory-sync"],
                    }
                );
                assert!(
                    owner
                        .append_using(event, &mut operations, || Ok(()))
                        .is_err()
                );
                assert_eq!(operations.calls, calls);
                assert_eq!(
                    fs::read(fixture.0.join(ROOT).join("prepared/record")).unwrap(),
                    prepared_before
                );
                assert!(!owner.eligible);
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap_err().kind(),
                    io::ErrorKind::WouldBlock
                );
                drop(owner);
                let expected = if matches!(
                    failure,
                    Failure::Create | Failure::Write | Failure::PartialWrite
                ) {
                    HistoryInspection::Uncertain
                } else {
                    HistoryInspection::Advisory(if ack {
                        CheckpointState::FirstConfirmed
                    } else {
                        CheckpointState::Uncertain
                    })
                };
                assert_eq!(inspect_persisted_history(&fixture.0).unwrap(), expected);
                assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
            }
        }
    }

    #[test]
    fn constructor_boundary_failures_leave_no_adoptable_owner() {
        for cut in [
            CreationPhase::BeforeRoot,
            CreationPhase::AfterRoot,
            CreationPhase::AfterFormat,
            CreationPhase::AfterPreparedDirectory,
            CreationPhase::AfterPrepared,
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            assert!(
                LockedHistory::create_using(&fixture.0, &prepared, &mut FileHistoryIo, |phase| {
                    if phase == cut {
                        Err(io::Error::other("injected boundary failure"))
                    } else {
                        Ok(())
                    }
                })
                .is_err()
            );
            let expected = match cut {
                CreationPhase::BeforeRoot => HistoryInspection::Absent,
                CreationPhase::AfterPrepared => {
                    HistoryInspection::Advisory(CheckpointState::Prepared)
                }
                _ => HistoryInspection::Uncertain,
            };
            assert_eq!(inspect_persisted_history(&fixture.0).unwrap(), expected);
            if cut != CreationPhase::BeforeRoot {
                assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
            }
        }
    }

    #[test]
    fn successful_io_order_and_post_sync_verification_failure_are_distinct() {
        for fail_final in [false, true] {
            let fixture = Fixture::new();
            let mut owner =
                LockedHistory::create(&fixture.0, &prepared(TouchProperty::Transformation))
                    .unwrap();
            let mut operations = FaultIo {
                failure: None,
                calls: vec![],
            };
            let result = owner.append_using(Transition::BeginFirst, &mut operations, || {
                if fail_final {
                    Err(io::Error::other("final validation refusal"))
                } else {
                    Ok(())
                }
            });
            assert_eq!(result.is_err(), fail_final);
            assert_eq!(
                operations.calls,
                ["create", "write", "file-sync", "directory-sync"]
            );
            assert_eq!(owner.eligible, !fail_final);
            drop(owner);
            assert_eq!(
                inspect_persisted_history(&fixture.0).unwrap(),
                HistoryInspection::Advisory(CheckpointState::Uncertain)
            );
        }
    }

    fn change_signed_zero(path: &Path) {
        let mut bytes = fs::read(path).unwrap();
        let original = TransitionRecord::decode(&bytes).unwrap();
        let offset = b"TOUCH-STEP\0".len() + 3 + 1 + 8;
        bytes[offset..offset + 8].copy_from_slice(&(-0.0_f64).to_bits().to_le_bytes());
        assert_eq!(TransitionRecord::decode(&bytes), Ok(original));
        fs::write(path, bytes).unwrap();
    }

    #[test]
    fn immutable_drift_and_detached_paths_poison_before_a_new_step() {
        for case in [
            "format",
            "record",
            "step",
            "prepared",
            "root",
            "root-link",
            "parent",
            "valid-record",
            "signed-zero",
            "mode",
            "link",
            "extra",
            "non-utf8",
            "missing",
            "legacy",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let all = entries(&prepared, false);
            let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
            for bytes in &all[..2] {
                owner
                    .append_evidence(TransitionRecord::decode(bytes).unwrap().transition)
                    .unwrap();
            }
            let root = fixture.0.join(ROOT);
            let moved = fixture.0.with_extension("moved");
            match case {
                "format" | "record" | "step" => {
                    let path = root.join(match case {
                        "format" => "format",
                        "record" => "prepared/record",
                        _ => "step-02",
                    });
                    let bytes = fs::read(&path).unwrap();
                    fs::rename(&path, fixture.0.join("saved-file")).unwrap();
                    Fixture::write(&path, &bytes);
                }
                "prepared" => {
                    fs::rename(root.join("prepared"), fixture.0.join("saved-prepared")).unwrap();
                    journal::initialize(&root, "prepared").unwrap();
                    journal::prepare(&root.join("prepared"), &prepared.encode().unwrap()).unwrap();
                }
                "root" | "root-link" => {
                    let saved = fixture.0.join("saved-root");
                    fs::rename(&root, &saved).unwrap();
                    if case == "root-link" {
                        std::os::unix::fs::symlink(saved, &root).unwrap();
                    } else {
                        fixture.populate(&prepared, &all[..2]);
                    }
                }
                "parent" => {
                    fs::rename(&fixture.0, &moved).unwrap();
                    let mut builder = fs::DirBuilder::new();
                    use std::os::unix::fs::DirBuilderExt;
                    builder.mode(0o700).create(&fixture.0).unwrap();
                }
                "valid-record" => {
                    let path = root.join("prepared/record");
                    let mut bytes = fs::read(&path).unwrap();
                    let label = b"caller-session";
                    let offset = bytes
                        .windows(label.len())
                        .position(|part| part == label)
                        .unwrap();
                    bytes[offset] = b'X';
                    fs::write(path, bytes).unwrap();
                }
                "signed-zero" => change_signed_zero(&root.join("step-02")),
                "mode" => {
                    fs::set_permissions(root.join("step-02"), fs::Permissions::from_mode(0o644))
                        .unwrap()
                }
                "link" => {
                    fs::hard_link(root.join("step-02"), fixture.0.join("extra-link")).unwrap()
                }
                "extra" => Fixture::write(&root.join("extra"), b"x"),
                "non-utf8" => {
                    use std::os::unix::ffi::OsStringExt;
                    Fixture::write(&root.join(std::ffi::OsString::from_vec(vec![255])), b"x");
                }
                "missing" => fs::remove_file(root.join("step-01")).unwrap(),
                _ => std::os::unix::fs::symlink("missing", fixture.0.join("trial")).unwrap(),
            }
            assert!(
                owner.append_evidence(Transition::BeginSecond).is_err(),
                "{case}"
            );
            assert!(!owner.eligible);
            assert!(
                !pinned_directory(&owner.root).join("step-03").exists(),
                "{case}"
            );
            assert!(owner.append_evidence(Transition::BeginSecond).is_err());
            drop(owner);
            if moved.exists() {
                fs::remove_dir_all(moved).unwrap();
            }
        }
    }

    #[test]
    fn expected_byte_checks_refuse_numerically_equal_signed_zero_drift() {
        let fixture = Fixture::new();
        let prepared = prepared(TouchProperty::Transformation);
        let all = transitions(&prepared, false);
        let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
        owner.append_evidence(all[0]).unwrap();
        owner.append_evidence(all[1]).unwrap();
        change_signed_zero(&fixture.0.join(ROOT).join("step-02"));
        // Bypass metadata detection in this test only to isolate the byte guard.
        for (path, metadata) in &mut owner.frozen {
            *metadata = fs::symlink_metadata(path).unwrap();
        }
        assert!(owner.append_evidence(all[2]).is_err());
        assert!(!fixture.0.join(ROOT).join("step-03").exists());
    }

    #[test]
    fn post_sync_same_byte_replacement_does_not_rebaseline_old_evidence() {
        for target in ["format", "prepared/record", "step-01"] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let all = transitions(&prepared, false);
            let mut owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
            owner.append_evidence(all[0]).unwrap();
            let path = fixture.0.join(ROOT).join(target);
            let result = owner.append_using(all[1], &mut FileHistoryIo, || {
                let bytes = fs::read(&path).unwrap();
                fs::rename(&path, fixture.0.join("saved-file")).unwrap();
                Fixture::write(&path, &bytes);
                Ok(())
            });
            assert!(result.is_err(), "{target}");
            assert!(!owner.eligible);
            assert!(fixture.0.join(ROOT).join("step-02").is_file());
            assert!(owner.append_evidence(all[2]).is_err());
        }
    }

    struct PreparedFaultIo<'a> {
        cut: &'a str,
        exit: bool,
        writes: usize,
    }
    impl PreparedFaultIo<'_> {
        fn stop(&self) -> io::Result<()> {
            if self.exit {
                std::process::exit(42);
            }
            Err(io::Error::from_raw_os_error(5))
        }
    }
    impl journal::PrepareIo for PreparedFaultIo<'_> {
        fn created(&mut self, _file: &File) -> io::Result<()> {
            if self.cut == "created" {
                self.stop()
            } else {
                Ok(())
            }
        }
        fn write_all(&mut self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
            self.writes += 1;
            if self.writes == 3 && self.cut == "partial" {
                file.write_all(&bytes[..bytes.len() / 2])?;
                return self.stop();
            }
            file.write_all(bytes)?;
            if self.writes == 3 && self.cut == "written" {
                self.stop()
            } else {
                Ok(())
            }
        }
        fn sync_file(&mut self, file: &File) -> io::Result<()> {
            if self.cut == "file-synced" && !self.exit {
                return self.stop();
            }
            file.sync_all()?;
            if self.cut == "file-synced" {
                self.stop()
            } else {
                Ok(())
            }
        }
        fn sync_directory(&mut self, file: &File) -> io::Result<()> {
            if self.cut == "directory-synced" && !self.exit {
                return self.stop();
            }
            file.sync_all()?;
            if self.cut == "directory-synced" {
                self.stop()
            } else {
                Ok(())
            }
        }
    }

    #[test]
    fn prepared_envelope_errors_in_the_constructor_never_return_a_live_owner() {
        for cut in [
            "created",
            "partial",
            "written",
            "file-synced",
            "directory-synced",
        ] {
            let fixture = Fixture::new();
            let prepared = prepared(TouchProperty::Transformation);
            let mut operations = PreparedFaultIo {
                cut,
                exit: false,
                writes: 0,
            };
            let error = LockedHistory::create_prepared_using(
                &fixture.0,
                &prepared,
                &mut FileHistoryIo,
                |_| Ok(()),
                |path, payload| journal::prepare_using_io(path, payload, &mut operations),
            )
            .unwrap_err();
            assert_eq!(error.raw_os_error(), Some(5));
            assert_eq!(operations.writes, if cut == "created" { 0 } else { 3 });
            let expected = if matches!(cut, "created" | "partial") {
                HistoryInspection::Uncertain
            } else {
                HistoryInspection::Advisory(CheckpointState::Prepared)
            };
            assert_eq!(inspect_persisted_history(&fixture.0).unwrap(), expected);
            assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
        }
    }

    struct ExitIo<'a> {
        cut: &'a str,
    }
    impl HistoryIo for ExitIo<'_> {
        fn created(&mut self, _file: &File) -> io::Result<()> {
            if self.cut == "created" {
                std::process::exit(42);
            }
            Ok(())
        }
        fn write_all(&mut self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
            if self.cut == "partial" {
                file.write_all(&bytes[..bytes.len() / 2])?;
                std::process::exit(42);
            }
            file.write_all(bytes)?;
            if self.cut == "written" {
                std::process::exit(42);
            }
            Ok(())
        }
        fn sync_file(&mut self, file: &File) -> io::Result<()> {
            file.sync_all()?;
            if self.cut == "file-synced" {
                std::process::exit(42);
            }
            Ok(())
        }
        fn sync_directory(&mut self, file: &File) -> io::Result<()> {
            file.sync_all()?;
            if self.cut == "directory-synced" {
                std::process::exit(42);
            }
            Ok(())
        }
    }

    fn creation_name(phase: CreationPhase) -> &'static str {
        match phase {
            CreationPhase::BeforeRoot => "before-root",
            CreationPhase::AfterRoot => "after-root",
            CreationPhase::AfterFormat => "after-format",
            CreationPhase::AfterPreparedDirectory => "after-prepared-directory",
            CreationPhase::AfterPrepared => "after-prepared",
        }
    }

    #[test]
    fn process_exits_leave_inspectable_or_uncertain_but_never_adoptable_evidence() {
        for cut in [
            "creation:before-root",
            "creation:after-root",
            "creation:after-format",
            "creation:after-prepared-directory",
            "creation:after-prepared",
            "prepared:created",
            "prepared:partial",
            "prepared:written",
            "prepared:file-synced",
            "prepared:directory-synced",
            "format:created",
            "format:partial",
            "format:written",
            "format:file-synced",
            "format:directory-synced",
            "before",
            "created",
            "partial",
            "written",
            "file-synced",
            "directory-synced",
            "before-verification",
            "finished",
        ] {
            for ack in [false, true] {
                if cut.contains(':') && ack {
                    continue;
                }
                let fixture = Fixture::new();
                let result = std::process::Command::new(std::env::current_exe().unwrap())
                    .arg("--exact")
                    .arg("touch_routing::history_store::writer::tests::writer_exit_child")
                    .env("DUO_HISTORY_WRITER_PARENT", &fixture.0)
                    .env("DUO_HISTORY_WRITER_CUT", cut)
                    .env("DUO_HISTORY_WRITER_ACK", if ack { "1" } else { "0" })
                    .status()
                    .unwrap();
                assert_eq!(result.code(), Some(42), "{cut}/{ack}");
                let expected = match cut {
                    "creation:before-root" => HistoryInspection::Absent,
                    "creation:after-prepared" => {
                        HistoryInspection::Advisory(CheckpointState::Prepared)
                    }
                    "prepared:written" | "prepared:file-synced" | "prepared:directory-synced" => {
                        HistoryInspection::Advisory(CheckpointState::Prepared)
                    }
                    value if value.contains(':') => HistoryInspection::Uncertain,
                    "before" => HistoryInspection::Advisory(if ack {
                        CheckpointState::Uncertain
                    } else {
                        CheckpointState::Prepared
                    }),
                    "created" | "partial" => HistoryInspection::Uncertain,
                    _ => HistoryInspection::Advisory(if ack {
                        CheckpointState::FirstConfirmed
                    } else {
                        CheckpointState::Uncertain
                    }),
                };
                assert_eq!(
                    inspect_persisted_history(&fixture.0).unwrap(),
                    expected,
                    "{cut}/{ack}"
                );
                if cut != "creation:before-root" {
                    assert!(
                        LockedHistory::create(&fixture.0, &prepared(TouchProperty::Transformation))
                            .is_err()
                    );
                }
            }
        }
    }

    #[test]
    fn restrictive_umask_still_creates_private_readable_evidence() {
        let fixture = Fixture::new();
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::history_store::writer::tests::writer_exit_child")
            .env("DUO_HISTORY_WRITER_PARENT", &fixture.0)
            .env("DUO_HISTORY_WRITER_UMASK", "1")
            .status()
            .unwrap();
        assert!(result.success());
        for (_, mode, _, _) in snapshot(&fixture.0.join(ROOT)) {
            let expected = if mode & 0o170000 == 0o040000 {
                0o700
            } else {
                0o600
            };
            assert_eq!(mode & 0o7777, expected);
        }
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::Uncertain)
        );
    }

    #[test]
    fn writer_exit_child() {
        let Some(parent) = std::env::var_os("DUO_HISTORY_WRITER_PARENT") else {
            return;
        };
        let parent = Path::new(&parent);
        let prepared = prepared(TouchProperty::Transformation);
        if std::env::var_os("DUO_HISTORY_WRITER_UMASK").is_some() {
            unsafe extern "C" {
                fn umask(mask: u32) -> u32;
            }
            // SAFETY: this exact-test subprocess owns its process-global umask.
            let saved = unsafe { umask(0o777) };
            let result = (|| {
                let mut owner = LockedHistory::create(parent, &prepared)?;
                owner.append_evidence(Transition::BeginFirst)?;
                Ok::<(), io::Error>(())
            })();
            // SAFETY: restore the original subprocess mask before asserting.
            unsafe {
                umask(saved);
            }
            result.unwrap();
            return;
        }
        let cut = std::env::var("DUO_HISTORY_WRITER_CUT").unwrap();
        if let Some(target) = cut.strip_prefix("creation:") {
            let result =
                LockedHistory::create_using(parent, &prepared, &mut FileHistoryIo, |phase| {
                    if creation_name(phase) == target {
                        std::process::exit(42);
                    }
                    Ok(())
                });
            panic!("creation did not exit: {result:?}");
        }
        if let Some(target) = cut.strip_prefix("format:") {
            let result =
                LockedHistory::create_using(parent, &prepared, &mut ExitIo { cut: target }, |_| {
                    Ok(())
                });
            panic!("format I/O did not exit: {result:?}");
        }
        if let Some(target) = cut.strip_prefix("prepared:") {
            let mut operations = PreparedFaultIo {
                cut: target,
                exit: true,
                writes: 0,
            };
            let result = LockedHistory::create_prepared_using(
                parent,
                &prepared,
                &mut FileHistoryIo,
                |_| Ok(()),
                |path, payload| journal::prepare_using_io(path, payload, &mut operations),
            );
            panic!("prepared I/O did not exit: {result:?}");
        }
        let mut owner = LockedHistory::create(parent, &prepared).unwrap();
        let all = transitions(&prepared, false);
        let ack = std::env::var("DUO_HISTORY_WRITER_ACK").unwrap() == "1";
        if ack {
            owner.append_evidence(all[0]).unwrap();
        }
        if cut == "before" {
            std::process::exit(42);
        }
        owner
            .append_using(all[usize::from(ack)], &mut ExitIo { cut: &cut }, || {
                if cut == "before-verification" {
                    std::process::exit(42);
                }
                Ok(())
            })
            .unwrap();
        assert_eq!(cut, "finished");
        std::process::exit(42);
    }

    #[test]
    fn new_history_keeps_lock_until_live_owner_drops_and_cannot_be_adopted() {
        let fixture = Fixture::new();
        let prepared = prepared(TouchProperty::Transformation);
        let owner = LockedHistory::create(&fixture.0, &prepared).unwrap();
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        drop(owner);
        assert_eq!(
            inspect_persisted_history(&fixture.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::Prepared)
        );
        assert!(LockedHistory::create(&fixture.0, &prepared).is_err());
    }
}
