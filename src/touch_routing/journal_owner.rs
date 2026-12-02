//! Inert, lock-held journal inspection and preparation. No XInput writer or recovery service.

use super::journal::{self, JournalRead};
use super::owner_lock::OwnerLock;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

const TRIAL: &str = "trial";

/// Advisory evidence for a single trial, never an authorization to replay.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrialEvidence {
    Vacant,
    EvidenceOnly,
    Uncertain,
}

/// Holds the filesystem lock while one inert trial is inspected or prepared.
/// Dropping this value releases the lock, but never clears a journal entry.
#[derive(Debug)]
pub struct LockedJournal {
    lock: OwnerLock,
    state: TrialEvidence,
    recovered_payload: Option<Vec<u8>>,
    live_prepared: bool,
}

impl LockedJournal {
    /// Acquire the existing private parent's lock before inspecting its trial.
    /// A pre-existing empty directory is uncertain: a previous writer might
    /// have stopped between directory creation and record preparation.
    pub fn open(parent: &Path) -> io::Result<Self> {
        let lock = OwnerLock::acquire(parent)?;
        let trial = Self::trial_path(&lock);
        let (state, recovered_payload) = match fs::symlink_metadata(&trial) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => (TrialEvidence::Vacant, None),
            Err(error) => return Err(error),
            Ok(_) => match journal::read_validated(&trial) {
                Ok(JournalRead::Evidence(payload)) => (TrialEvidence::EvidenceOnly, Some(payload)),
                Ok(JournalRead::Empty | JournalRead::Uncertain) | Err(_) => {
                    (TrialEvidence::Uncertain, None)
                }
            },
        };
        Ok(Self {
            lock,
            state,
            recovered_payload,
            live_prepared: false,
        })
    }

    /// Current classification, not session identity or permission to write.
    pub fn evidence(&self) -> TrialEvidence {
        self.state
    }

    /// Borrow the validated payload observed during `open`, if any. This is
    /// advisory evidence, not authenticated identity or authority to write or
    /// replay. Newly prepared evidence is not recovered by this accessor.
    pub fn recovered_payload(&self) -> Option<&[u8]> {
        self.recovered_payload.as_deref()
    }

    /// Prepare opaque evidence while holding the lock. Any failed attempt
    /// becomes uncertain and is never retried by this instance.
    pub fn prepare_evidence(&mut self, payload: &[u8]) -> io::Result<()> {
        if self.state != TrialEvidence::Vacant {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "trial evidence is not vacant",
            ));
        }
        self.state = TrialEvidence::Uncertain;
        let parent = self.lock.pinned_directory();
        journal::initialize(&parent, TRIAL)?;
        journal::prepare(&parent.join(TRIAL), payload)?;
        self.state = TrialEvidence::EvidenceOnly;
        self.live_prepared = true;
        Ok(())
    }

    /// Append the single fixed BeginFirst intent to this live prepared trial.
    /// This consumes the append opportunity even on failure, never grants
    /// setter or replay authority, and cannot be used on a reopened trial.
    /// Failure before file creation may leave only prepared evidence on disk;
    /// the poisoned live state is not yet a durable attempt record.
    pub fn append_begin_first(&mut self) -> io::Result<()> {
        self.append_begin_first_with(journal::append_begin_first)
    }

    fn append_begin_first_with(
        &mut self,
        append: impl FnOnce(&Path) -> io::Result<()>,
    ) -> io::Result<()> {
        let eligible = self.live_prepared && self.state == TrialEvidence::EvidenceOnly;
        self.live_prepared = false;
        self.state = TrialEvidence::Uncertain;
        self.recovered_payload = None;
        if !eligible {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "no live prepared trial available for BeginFirst",
            ));
        }
        append(&Self::trial_path(&self.lock))
    }

    #[cfg(test)]
    fn simulate_after_marker(
        &mut self,
        check: impl FnMut(journal::MarkerPhase) -> io::Result<()>,
        fake_setter: impl FnOnce(),
    ) -> io::Result<()> {
        self.append_begin_first_with(|trial| journal::append_begin_first_checked(trial, check))?;
        fake_setter();
        Ok(())
    }

    #[cfg(test)]
    fn simulate_with_marker_io<M: journal::MarkerIo>(
        &mut self,
        operations: &mut M,
        fake_setter: impl FnOnce(&mut M),
    ) -> io::Result<()> {
        self.append_begin_first_with(|trial| {
            journal::append_begin_first_using_io(trial, operations)
        })?;
        fake_setter(operations);
        Ok(())
    }

    fn trial_path(lock: &OwnerLock) -> PathBuf {
        lock.pinned_directory().join(TRIAL)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct PrivateParent(PathBuf);

    impl PrivateParent {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-journal-owner-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700);
            builder.create(&path).unwrap();
            Self(path)
        }
    }

    impl Drop for PrivateParent {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn prepared_evidence_remains_read_only_after_owner_restarts() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::Vacant);
        assert_eq!(owner.recovered_payload(), None);
        assert!(LockedJournal::open(&parent.0).is_err());
        owner.prepare_evidence(b"test evidence").unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::EvidenceOnly);
        assert_eq!(owner.recovered_payload(), None);
        assert!(owner.prepare_evidence(b"retry").is_err());
        drop(owner);
        let mut restarted = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(restarted.evidence(), TrialEvidence::EvidenceOnly);
        assert_eq!(
            restarted.recovered_payload(),
            Some(b"test evidence".as_slice())
        );
        assert!(restarted.prepare_evidence(b"retry").is_err());
        assert_eq!(fs::read_dir(parent.0.join(TRIAL)).unwrap().count(), 1);
    }

    #[test]
    fn recovered_payload_survives_process_restart_without_replay() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        owner.prepare_evidence(b"opaque restart bytes").unwrap();
        drop(owner);
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::journal_owner::tests::restart_reader_child")
            .env("DUO_J10_RESTART_TRIAL", &parent.0)
            .status()
            .unwrap();
        assert!(result.success());
        assert_eq!(fs::read_dir(parent.0.join(TRIAL)).unwrap().count(), 1);
    }

    #[test]
    fn restart_reader_child() {
        let Some(parent) = std::env::var_os("DUO_J10_RESTART_TRIAL") else {
            return;
        };
        let mut restarted = LockedJournal::open(Path::new(&parent)).unwrap();
        assert_eq!(restarted.evidence(), TrialEvidence::EvidenceOnly);
        assert_eq!(
            restarted.recovered_payload(),
            Some(b"opaque restart bytes".as_slice())
        );
        assert!(restarted.prepare_evidence(b"retry").is_err());
    }

    #[test]
    fn empty_or_partial_existing_trial_refuses_new_attempt() {
        for partial in [false, true] {
            let parent = PrivateParent::new();
            journal::initialize(&parent.0, TRIAL).unwrap();
            if partial {
                fs::write(parent.0.join(TRIAL).join("record"), b"partial").unwrap();
            }
            let mut owner = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
            assert!(owner.prepare_evidence(b"retry").is_err());
        }
    }

    #[test]
    fn malformed_or_ambiguous_restart_never_exposes_payload() {
        for kind in [
            "truncated",
            "bad_header",
            "bad_length",
            "extra_bytes",
            "extra_entry",
            "symlink",
            "hardlink",
        ] {
            let parent = PrivateParent::new();
            journal::initialize(&parent.0, TRIAL).unwrap();
            let trial = parent.0.join(TRIAL);
            journal::prepare(&trial, b"sensitive evidence").unwrap();
            let record = trial.join("record");
            match kind {
                "truncated" => {
                    let mut bytes = fs::read(&record).unwrap();
                    bytes.pop();
                    fs::write(&record, bytes).unwrap();
                }
                "bad_header" => {
                    let mut bytes = fs::read(&record).unwrap();
                    bytes[0] ^= 1;
                    fs::write(&record, bytes).unwrap();
                }
                "bad_length" => {
                    let mut bytes = fs::read(&record).unwrap();
                    bytes[b"TOUCH-J10\0\x01".len()] = 0;
                    fs::write(&record, bytes).unwrap();
                }
                "extra_bytes" => {
                    use std::io::Write;
                    fs::OpenOptions::new()
                        .append(true)
                        .open(&record)
                        .unwrap()
                        .write_all(b"!")
                        .unwrap();
                }
                "extra_entry" => fs::write(trial.join("other"), b"x").unwrap(),
                "symlink" => {
                    fs::rename(&record, trial.join("other")).unwrap();
                    std::os::unix::fs::symlink("other", &record).unwrap();
                }
                "hardlink" => fs::hard_link(&record, parent.0.join("other")).unwrap(),
                _ => unreachable!(),
            }
            let mut restarted = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(restarted.evidence(), TrialEvidence::Uncertain, "{kind}");
            assert_eq!(restarted.recovered_payload(), None, "{kind}");
            assert!(restarted.prepare_evidence(b"retry").is_err(), "{kind}");
        }
    }

    #[test]
    fn failed_preparation_stays_uncertain_without_retry() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        assert!(owner.prepare_evidence(b"").is_err());
        assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
        assert!(owner.prepare_evidence(b"blind retry").is_err());
        drop(owner);
        assert_eq!(
            LockedJournal::open(&parent.0).unwrap().evidence(),
            TrialEvidence::Uncertain
        );
    }

    #[test]
    fn live_owner_appends_once_without_replay_or_second_owner() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        owner.prepare_evidence(b"evidence").unwrap();
        assert!(LockedJournal::open(&parent.0).is_err());
        owner.append_begin_first().unwrap();
        assert!(owner.append_begin_first().is_err());
        assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
        let trial = parent.0.join(TRIAL);
        assert_eq!(fs::read_dir(&trial).unwrap().count(), 2);
        assert_eq!(
            fs::read(trial.join("begin-first")).unwrap(),
            b"TOUCH-J10-BEGIN-FIRST\0\x01"
        );
        assert_eq!(
            fs::metadata(trial.join("begin-first"))
                .unwrap()
                .permissions()
                .mode()
                & 0o7777,
            0o600
        );
        assert!(matches!(
            journal::read_validated(&trial).unwrap(),
            JournalRead::Uncertain
        ));
        assert_eq!(
            journal::inspect(&trial).unwrap(),
            journal::JournalInspection::Uncertain
        );
        drop(owner);
        let mut reopened = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(reopened.evidence(), TrialEvidence::Uncertain);
        assert_eq!(reopened.recovered_payload(), None);
        assert!(reopened.append_begin_first().is_err());
        assert!(reopened.prepare_evidence(b"retry").is_err());
    }

    #[test]
    fn refused_append_on_reopened_prepared_record_clears_advisory_payload() {
        let parent = PrivateParent::new();
        let mut initial = LockedJournal::open(&parent.0).unwrap();
        initial.prepare_evidence(b"prepared only").unwrap();
        drop(initial);
        let mut reopened = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(
            reopened.recovered_payload(),
            Some(b"prepared only".as_slice())
        );
        assert!(reopened.append_begin_first().is_err());
        assert_eq!(reopened.evidence(), TrialEvidence::Uncertain);
        assert_eq!(reopened.recovered_payload(), None);
    }

    #[test]
    fn premature_append_poison_owner_without_creating_a_trial() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        assert!(owner.append_begin_first().is_err());
        assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
        assert!(owner.prepare_evidence(b"retry").is_err());
        assert!(!parent.0.join(TRIAL).exists());
        drop(owner);
        // A pre-creation failure has no durable marker: the next owner sees
        // vacancy, not proof that the previous owner tried to append.
        assert_eq!(
            LockedJournal::open(&parent.0).unwrap().evidence(),
            TrialEvidence::Vacant
        );
    }

    #[test]
    fn process_exit_after_marker_never_allows_retry() {
        let parent = PrivateParent::new();
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::journal_owner::tests::marker_writer_child")
            .env("DUO_BEGIN_FIRST_TRIAL", &parent.0)
            .status()
            .unwrap();
        assert!(result.success());
        let mut reopened = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(reopened.evidence(), TrialEvidence::Uncertain);
        assert!(reopened.append_begin_first().is_err());
        assert_eq!(fs::read_dir(parent.0.join(TRIAL)).unwrap().count(), 2);
    }

    #[test]
    fn marker_writer_child() {
        let Some(parent) = std::env::var_os("DUO_BEGIN_FIRST_TRIAL") else {
            return;
        };
        let mut owner = LockedJournal::open(Path::new(&parent)).unwrap();
        owner.prepare_evidence(b"evidence").unwrap();
        owner.append_begin_first().unwrap();
    }

    #[test]
    fn failed_or_partial_marker_poison_owner_without_writing() {
        for existing in ["begin-first", "other"] {
            let parent = PrivateParent::new();
            let mut owner = LockedJournal::open(&parent.0).unwrap();
            owner.prepare_evidence(b"evidence").unwrap();
            let trial = parent.0.join(TRIAL);
            fs::write(trial.join(existing), b"partial").unwrap();
            assert!(owner.append_begin_first().is_err());
            assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
            assert!(owner.append_begin_first().is_err());
            assert_eq!(fs::read(trial.join(existing)).unwrap(), b"partial");
            assert_eq!(fs::read_dir(&trial).unwrap().count(), 2);
            assert!(matches!(
                journal::read_validated(&trial).unwrap(),
                JournalRead::Uncertain
            ));
        }
    }

    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum IoFailure {
        Write,
        PartialWrite,
        FileSync,
        DirectorySync,
    }

    struct InjectedMarkerIo {
        failure: Option<IoFailure>,
        calls: Vec<&'static str>,
    }

    impl journal::MarkerIo for InjectedMarkerIo {
        fn write_all(&mut self, marker: &mut fs::File, bytes: &[u8]) -> io::Result<()> {
            use std::io::Write;
            self.calls.push("write");
            match self.failure {
                Some(IoFailure::Write) => Err(io::Error::from_raw_os_error(28)),
                Some(IoFailure::PartialWrite) => {
                    marker.write_all(&bytes[..bytes.len() / 2])?;
                    Err(io::Error::from_raw_os_error(28))
                }
                _ => marker.write_all(bytes),
            }
        }

        fn sync_file(&mut self, marker: &fs::File) -> io::Result<()> {
            self.calls.push("file-sync");
            if self.failure == Some(IoFailure::FileSync) {
                Err(io::Error::from_raw_os_error(5))
            } else {
                marker.sync_all()
            }
        }

        fn sync_directory(&mut self, directory: &fs::File) -> io::Result<()> {
            self.calls.push("directory-sync");
            if self.failure == Some(IoFailure::DirectorySync) {
                Err(io::Error::from_raw_os_error(5))
            } else {
                directory.sync_all()
            }
        }
    }

    #[test]
    fn marker_io_errors_stop_before_fake_action_and_preserve_uncertain_evidence() {
        for failure in [
            IoFailure::Write,
            IoFailure::PartialWrite,
            IoFailure::FileSync,
            IoFailure::DirectorySync,
        ] {
            let parent = PrivateParent::new();
            let mut owner = LockedJournal::open(&parent.0).unwrap();
            owner.prepare_evidence(b"evidence").unwrap();
            let trial = parent.0.join(TRIAL);
            let prepared = fs::read(trial.join("record")).unwrap();
            let mut operations = InjectedMarkerIo {
                failure: Some(failure),
                calls: vec![],
            };
            let mut called = false;
            let error = owner
                .simulate_with_marker_io(&mut operations, |_| called = true)
                .unwrap_err();
            assert_eq!(
                error.raw_os_error(),
                Some(match failure {
                    IoFailure::Write | IoFailure::PartialWrite => 28,
                    _ => 5,
                })
            );
            assert!(!called, "{failure:?}");
            assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
            assert_eq!(
                operations.calls,
                match failure {
                    IoFailure::Write | IoFailure::PartialWrite => vec!["write"],
                    IoFailure::FileSync => vec!["write", "file-sync"],
                    IoFailure::DirectorySync => vec!["write", "file-sync", "directory-sync"],
                }
            );
            let expected = b"TOUCH-J10-BEGIN-FIRST\0\x01";
            let length = match failure {
                IoFailure::Write => 0,
                IoFailure::PartialWrite => expected.len() / 2,
                _ => expected.len(),
            };
            assert_eq!(
                fs::read(trial.join("begin-first")).unwrap(),
                expected[..length]
            );
            assert_eq!(fs::read(trial.join("record")).unwrap(), prepared);
            assert!(owner.append_begin_first().is_err());
            assert!(LockedJournal::open(&parent.0).is_err());
            drop(owner);
            let mut restarted = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(restarted.evidence(), TrialEvidence::Uncertain);
            assert_eq!(restarted.recovered_payload(), None);
            assert!(restarted.append_begin_first().is_err());
            assert_eq!(fs::read_dir(trial).unwrap().count(), 2);
        }
    }

    #[test]
    fn marker_io_success_orders_both_syncs_before_fake_action_under_lock() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        owner.prepare_evidence(b"evidence").unwrap();
        let mut operations = InjectedMarkerIo {
            failure: None,
            calls: vec![],
        };
        let mut called = false;
        owner
            .simulate_with_marker_io(&mut operations, |operations| {
                assert_eq!(operations.calls, ["write", "file-sync", "directory-sync"]);
                assert!(LockedJournal::open(&parent.0).is_err());
                called = true;
            })
            .unwrap();
        assert!(called);
        assert_eq!(operations.calls, ["write", "file-sync", "directory-sync"]);
        assert!(owner.append_begin_first().is_err());
    }

    #[test]
    fn failed_marker_steps_never_invoke_fake_setter_or_allow_live_retry() {
        use journal::MarkerPhase;
        for phase in [
            MarkerPhase::BeforeCreate,
            MarkerPhase::AfterCreate,
            MarkerPhase::AfterWrite,
            MarkerPhase::AfterFileSync,
            MarkerPhase::AfterDirectorySync,
        ] {
            let parent = PrivateParent::new();
            let mut owner = LockedJournal::open(&parent.0).unwrap();
            owner.prepare_evidence(b"evidence").unwrap();
            let mut called = false;
            let failure = owner.simulate_after_marker(
                |at| {
                    if at == phase {
                        Err(io::Error::other("injected marker failure"))
                    } else {
                        Ok(())
                    }
                },
                || called = true,
            );
            assert!(failure.is_err(), "{phase:?}");
            assert!(!called, "{phase:?}");
            assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
            assert!(owner.append_begin_first().is_err());
            assert!(LockedJournal::open(&parent.0).is_err());
            drop(owner);
            let mut restarted = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(
                restarted.evidence(),
                if phase == MarkerPhase::BeforeCreate {
                    TrialEvidence::EvidenceOnly
                } else {
                    TrialEvidence::Uncertain
                },
                "{phase:?}"
            );
            assert!(restarted.append_begin_first().is_err());
        }
    }

    #[test]
    fn process_exit_during_marker_append_never_enables_restart_append() {
        for (name, expected) in [
            ("before-create", TrialEvidence::EvidenceOnly),
            ("after-create", TrialEvidence::Uncertain),
            ("after-write", TrialEvidence::Uncertain),
            ("after-file-sync", TrialEvidence::Uncertain),
            ("after-directory-sync", TrialEvidence::Uncertain),
        ] {
            let parent = PrivateParent::new();
            let result = std::process::Command::new(std::env::current_exe().unwrap())
                .arg("--exact")
                .arg("touch_routing::journal_owner::tests::exit_during_marker_child")
                .env("DUO_MARKER_EXIT_TRIAL", &parent.0)
                .env("DUO_MARKER_EXIT_PHASE", name)
                .status()
                .unwrap();
            assert_eq!(result.code(), Some(42), "{name}");
            let mut restarted = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(restarted.evidence(), expected, "{name}");
            assert_eq!(
                restarted.recovered_payload(),
                if expected == TrialEvidence::EvidenceOnly {
                    Some(b"evidence".as_slice())
                } else {
                    None
                },
                "{name}"
            );
            assert!(restarted.append_begin_first().is_err(), "{name}");
            assert_eq!(restarted.recovered_payload(), None, "{name}");
        }
    }

    #[test]
    fn exit_during_marker_child() {
        let (Some(parent), Some(phase)) = (
            std::env::var_os("DUO_MARKER_EXIT_TRIAL"),
            std::env::var_os("DUO_MARKER_EXIT_PHASE"),
        ) else {
            return;
        };
        let mut owner = LockedJournal::open(Path::new(&parent)).unwrap();
        owner.prepare_evidence(b"evidence").unwrap();
        let result = owner.simulate_after_marker(
            |at| {
                let at_name = match at {
                    journal::MarkerPhase::BeforeCreate => "before-create",
                    journal::MarkerPhase::AfterCreate => "after-create",
                    journal::MarkerPhase::AfterWrite => "after-write",
                    journal::MarkerPhase::AfterFileSync => "after-file-sync",
                    journal::MarkerPhase::AfterDirectorySync => "after-directory-sync",
                };
                if phase == at_name {
                    std::process::exit(42);
                }
                Ok(())
            },
            || panic!("fake setter must not run before simulated exit"),
        );
        panic!("injection did not exit: {result:?}");
    }

    #[test]
    fn complete_marker_precedes_fake_setter_and_is_not_replayable() {
        let parent = PrivateParent::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        owner.prepare_evidence(b"evidence").unwrap();
        let trial = parent.0.join(TRIAL);
        let mut called = false;
        owner
            .simulate_after_marker(
                |_| Ok(()),
                || {
                    assert_eq!(
                        fs::read(trial.join("begin-first")).unwrap(),
                        b"TOUCH-J10-BEGIN-FIRST\0\x01"
                    );
                    assert!(LockedJournal::open(&parent.0).is_err());
                    called = true;
                },
            )
            .unwrap();
        assert!(called);
        assert!(owner.append_begin_first().is_err());
        drop(owner);
        assert_eq!(
            LockedJournal::open(&parent.0).unwrap().evidence(),
            TrialEvidence::Uncertain
        );
    }

    #[test]
    fn rejects_nonprivate_parent_and_does_not_change_permissions() {
        let parent = PrivateParent::new();
        fs::set_permissions(&parent.0, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(LockedJournal::open(&parent.0).is_err());
        assert_eq!(
            fs::metadata(&parent.0).unwrap().permissions().mode() & 0o7777,
            0o755
        );
    }
}
