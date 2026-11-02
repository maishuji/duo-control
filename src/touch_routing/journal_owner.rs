//! Inert, lock-held journal inspection and preparation. No XInput writer or recovery service.

use super::journal::{self, JournalInspection};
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
}

impl LockedJournal {
    /// Acquire the existing private parent's lock before inspecting its trial.
    /// A pre-existing empty directory is uncertain: a previous writer might
    /// have stopped between directory creation and record preparation.
    pub fn open(parent: &Path) -> io::Result<Self> {
        let lock = OwnerLock::acquire(parent)?;
        let trial = Self::trial_path(&lock);
        let state = match fs::symlink_metadata(&trial) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => TrialEvidence::Vacant,
            Err(error) => return Err(error),
            Ok(_) => match journal::inspect(&trial) {
                Ok(JournalInspection::EvidenceOnly) => TrialEvidence::EvidenceOnly,
                Ok(JournalInspection::Empty | JournalInspection::Uncertain) | Err(_) => {
                    TrialEvidence::Uncertain
                }
            },
        };
        Ok(Self { lock, state })
    }

    /// Current classification, not session identity or permission to write.
    pub fn evidence(&self) -> TrialEvidence {
        self.state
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
        assert!(LockedJournal::open(&parent.0).is_err());
        owner.prepare_evidence(b"test evidence").unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::EvidenceOnly);
        assert!(owner.prepare_evidence(b"retry").is_err());
        drop(owner);
        let mut restarted = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(restarted.evidence(), TrialEvidence::EvidenceOnly);
        assert!(restarted.prepare_evidence(b"retry").is_err());
        assert_eq!(fs::read_dir(parent.0.join(TRIAL)).unwrap().count(), 1);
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
