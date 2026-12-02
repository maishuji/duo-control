//! Inert, single-record J10 journal. No host access, replay, deletion, or restore authority.

#[cfg(not(target_os = "linux"))]
compile_error!("touch J10 journal requires Linux open flags and /proc/self/fd");

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::io::AsRawFd;
use std::path::Path;

// Linux open(2) flags. The directory fd pins the target against path replacement.
const O_DIRECTORY: i32 = 0o200000;
const O_NOFOLLOW: i32 = 0o400000;
const O_NONBLOCK: i32 = 0o4000;
const MAX_PAYLOAD: usize = 64 * 1024;
const HEADER: &[u8] = b"TOUCH-J10\0\x01";
const BEGIN_FIRST: &[u8] = b"TOUCH-J10-BEGIN-FIRST\0\x01";
const BEGIN_FIRST_NAME: &str = "begin-first";

unsafe extern "C" {
    fn geteuid() -> u32;
}

/// A durable prepared record, not evidence of identity or permission to restore.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum JournalState {
    Prepared,
}

/// Read-only classification of a journal entry; never permission to restore.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum JournalInspection {
    Empty,
    EvidenceOnly,
    Uncertain,
}

/// Validated bytes are advisory evidence only, never authenticated identity or replay authority.
#[derive(Debug)]
pub(crate) enum JournalRead {
    Empty,
    Evidence(Vec<u8>),
    Uncertain,
}

/// Classify a record without granting any writer or recovery capability.
pub fn inspect(directory: &Path) -> io::Result<JournalInspection> {
    Ok(match read_validated(directory)? {
        JournalRead::Empty => JournalInspection::Empty,
        JournalRead::Evidence(_) => JournalInspection::EvidenceOnly,
        JournalRead::Uncertain => JournalInspection::Uncertain,
    })
}

/// Read at most one bounded record. The caller must exclusively control the
/// parent and its ancestors; same-UID actors can ignore advisory locks and
/// change file contents between checks. No bytes authenticate a writer or device.
pub(crate) fn read_validated(directory: &Path) -> io::Result<JournalRead> {
    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW)
        .open(directory)?;
    let metadata = dir.metadata()?;
    // SAFETY: geteuid takes no arguments and Linux uid_t is an unsigned 32-bit value.
    let uid = unsafe { geteuid() };
    if !metadata.is_dir() || metadata.uid() != uid || metadata.mode() & 0o7777 != 0o700 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory must be caller-owned and 0700",
        ));
    }
    let pinned = std::path::PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd()));
    let mut entries = fs::read_dir(&pinned)?;
    let Some(entry) = entries.next().transpose()? else {
        return Ok(JournalRead::Empty);
    };
    if entry.file_name() != "record" || entries.next().transpose()?.is_some() {
        return Ok(JournalRead::Uncertain);
    }
    let mut file = match OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW | O_NONBLOCK)
        .open(pinned.join("record"))
    {
        Ok(file) => file,
        Err(_) => return Ok(JournalRead::Uncertain),
    };
    let record_metadata = file.metadata()?;
    let limit = HEADER.len() + 8 + MAX_PAYLOAD;
    if !record_metadata.is_file()
        || record_metadata.uid() != metadata.uid()
        || record_metadata.mode() & 0o7777 != 0o600
        || record_metadata.nlink() != 1
        || record_metadata.len() <= (HEADER.len() + 8) as u64
        || record_metadata.len() > limit as u64
        || require_only_record(&pinned, &file).is_err()
    {
        return Ok(JournalRead::Uncertain);
    }
    let mut bytes = Vec::new();
    if (&mut file)
        .take((limit + 1) as u64)
        .read_to_end(&mut bytes)
        .is_err()
    {
        return Ok(JournalRead::Uncertain);
    }
    let length = bytes
        .get(HEADER.len()..HEADER.len() + 8)
        .and_then(|value| value.try_into().ok())
        .map(u64::from_le_bytes);
    let complete = bytes.starts_with(HEADER)
        && matches!(length, Some(len) if len > 0 && len <= MAX_PAYLOAD as u64 && bytes.len() == HEADER.len() + 8 + len as usize);
    let after = file.metadata()?;
    let current_dir = fs::symlink_metadata(directory);
    if !complete
        || bytes.len() as u64 != record_metadata.len()
        || after.dev() != record_metadata.dev()
        || after.ino() != record_metadata.ino()
        || after.uid() != record_metadata.uid()
        || after.mode() != record_metadata.mode()
        || after.nlink() != 1
        || after.len() != record_metadata.len()
        || require_only_record(&pinned, &file).is_err()
        || !matches!(current_dir, Ok(ref current) if current.is_dir()
            && current.dev() == metadata.dev() && current.ino() == metadata.ino()
            && current.uid() == metadata.uid() && current.mode() == metadata.mode())
    {
        return Ok(JournalRead::Uncertain);
    }
    Ok(JournalRead::Evidence(bytes[HEADER.len() + 8..].to_vec()))
}

/// Initialize a dedicated journal directory under a pre-existing, durably
/// established private parent. This never removes or reuses an existing entry.
/// The caller must exclusively control the parent throughout this operation;
/// successful initialization grants no setter or recovery authority.
pub fn initialize(parent: &Path, name: &str) -> io::Result<()> {
    if name.is_empty()
        || name.len() > 64
        || !name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid journal name",
        ));
    }
    let parent_fd = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW)
        .open(parent)?;
    let parent_metadata = parent_fd.metadata()?;
    if !parent_metadata.is_dir() || parent_metadata.mode() & 0o7777 != 0o700 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal parent must be 0700",
        ));
    }
    let pinned = std::path::PathBuf::from(format!("/proc/self/fd/{}", parent_fd.as_raw_fd()));
    let child_path = pinned.join(name);
    let mut builder = fs::DirBuilder::new();
    builder.mode(0o700);
    builder.create(&child_path)?;
    // A restrictive umask may leave the new directory at 0000, so opening it
    // first can fail. The parent must be exclusively controlled throughout:
    // chmod via this pinned path is not safe against a same-UID replacer.
    let created_path = fs::symlink_metadata(&child_path)?;
    if !created_path.is_dir() || created_path.uid() != parent_metadata.uid() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal parent owner differs from new directory",
        ));
    }
    fs::set_permissions(&child_path, fs::Permissions::from_mode(0o700))?;
    // A failed sync leaves the entry intact: a subsequent attempt must refuse.
    let child = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW)
        .open(&child_path)?;
    let opened = child.metadata()?;
    if opened.dev() != created_path.dev() || opened.ino() != created_path.ino() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "journal directory was replaced",
        ));
    }
    if child.metadata()?.mode() & 0o7777 != 0o700 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory permissions differ from 0700",
        ));
    }
    child.sync_all()?;
    parent_fd.sync_all()?;
    let current = fs::symlink_metadata(&child_path)?;
    let created = child.metadata()?;
    if !current.is_dir() || current.dev() != created.dev() || current.ino() != created.ino() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "journal directory was replaced",
        ));
    }
    Ok(())
}

/// Write one opaque, caller-supplied record into an existing dedicated 0700 directory.
/// The caller must own and exclusively control the directory; this does not defend
/// against another process with the same filesystem credentials. No value in the
/// record authenticates a device, session, writer, or recovery owner. Even a valid
/// record never grants permission to replay, set, or restore anything.
///
/// On any error (including a crash between creation and sync), leave the entry in
/// place. A future call refuses *any* existing entry, even a partial or stale one.
/// `Prepared` is returned only after syncing the file and then the directory.
/// Requires Linux `/proc/self/fd` to address the pinned directory without `openat`.
pub fn prepare(directory: &Path, payload: &[u8]) -> io::Result<JournalState> {
    prepare_impl(directory, payload, &mut FilePrepareIo)
}

pub(super) trait PrepareIo {
    fn created(&mut self, _record: &File) -> io::Result<()> {
        Ok(())
    }
    fn write_all(&mut self, record: &mut File, bytes: &[u8]) -> io::Result<()>;
    fn sync_file(&mut self, record: &File) -> io::Result<()>;
    fn sync_directory(&mut self, directory: &File) -> io::Result<()>;
}

struct FilePrepareIo;
impl PrepareIo for FilePrepareIo {
    fn write_all(&mut self, record: &mut File, bytes: &[u8]) -> io::Result<()> {
        record.write_all(bytes)
    }
    fn sync_file(&mut self, record: &File) -> io::Result<()> {
        record.sync_all()
    }
    fn sync_directory(&mut self, directory: &File) -> io::Result<()> {
        directory.sync_all()
    }
}

#[cfg(test)]
pub(super) fn prepare_using_io(
    directory: &Path,
    payload: &[u8],
    operations: &mut impl PrepareIo,
) -> io::Result<JournalState> {
    prepare_impl(directory, payload, operations)
}

fn prepare_impl(
    directory: &Path,
    payload: &[u8],
    operations: &mut impl PrepareIo,
) -> io::Result<JournalState> {
    if payload.is_empty() || payload.len() > MAX_PAYLOAD {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid journal payload length",
        ));
    }

    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW)
        .open(directory)?;
    let metadata = dir.metadata()?;
    if !metadata.is_dir() || metadata.mode() & 0o7777 != 0o700 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory must be 0700",
        ));
    }

    // /proc/self/fd resolves to the already-open directory, not to a path a
    // concurrent rename can redirect. Failure to access procfs fails closed.
    let pinned = std::path::PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd()));
    require_empty(&pinned)?;
    let mut record = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(O_NOFOLLOW)
        .open(pinned.join("record"))?;
    operations.created(&record)?;
    if record.metadata()?.uid() != metadata.uid() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory owner differs from writer",
        ));
    }
    record.set_permissions(fs::Permissions::from_mode(0o600))?;
    if record.metadata()?.mode() & 0o7777 != 0o600 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal record permissions differ from 0600",
        ));
    }
    operations.write_all(&mut record, HEADER)?;
    operations.write_all(&mut record, &(payload.len() as u64).to_le_bytes())?;
    operations.write_all(&mut record, payload)?;
    operations.sync_file(&record)?;
    require_only_record(&pinned, &record)?;
    operations.sync_directory(&dir)?;
    require_only_record(&pinned, &record)?;
    Ok(JournalState::Prepared)
}

/// Append one fixed, inert intent marker to an already validated single-record
/// trial. The caller must hold the owner lock throughout; this low-level
/// function does not acquire it. No bytes are accepted as acknowledgement,
/// and neither this marker nor success authorizes a setter.
/// Failures leave any created entry in place for uncertain restart inspection.
pub(super) fn append_begin_first(directory: &Path) -> io::Result<()> {
    append_begin_first_impl(directory, |_| Ok(()), &mut FileMarkerIo)
}

/// Test injection points are internal to the journal; they never authorize a host setter.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum MarkerPhase {
    BeforeCreate,
    AfterCreate,
    AfterWrite,
    AfterFileSync,
    AfterDirectorySync,
}

#[cfg(test)]
pub(super) fn append_begin_first_checked(
    directory: &Path,
    check: impl FnMut(MarkerPhase) -> io::Result<()>,
) -> io::Result<()> {
    append_begin_first_impl(directory, check, &mut FileMarkerIo)
}

/// Internal operations seam; injected implementations are only admitted by test helpers.
pub(super) trait MarkerIo {
    fn write_all(&mut self, marker: &mut File, bytes: &[u8]) -> io::Result<()>;
    fn sync_file(&mut self, marker: &File) -> io::Result<()>;
    fn sync_directory(&mut self, directory: &File) -> io::Result<()>;
}

struct FileMarkerIo;

impl MarkerIo for FileMarkerIo {
    fn write_all(&mut self, marker: &mut File, bytes: &[u8]) -> io::Result<()> {
        marker.write_all(bytes)
    }

    fn sync_file(&mut self, marker: &File) -> io::Result<()> {
        marker.sync_all()
    }

    fn sync_directory(&mut self, directory: &File) -> io::Result<()> {
        directory.sync_all()
    }
}

#[cfg(test)]
pub(super) fn append_begin_first_using_io(
    directory: &Path,
    operations: &mut impl MarkerIo,
) -> io::Result<()> {
    append_begin_first_impl(directory, |_| Ok(()), operations)
}

fn append_begin_first_impl(
    directory: &Path,
    mut check: impl FnMut(MarkerPhase) -> io::Result<()>,
    operations: &mut impl MarkerIo,
) -> io::Result<()> {
    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(O_DIRECTORY | O_NOFOLLOW)
        .open(directory)?;
    let metadata = dir.metadata()?;
    // SAFETY: geteuid takes no arguments and Linux uid_t is an unsigned 32-bit value.
    let uid = unsafe { geteuid() };
    if !metadata.is_dir() || metadata.uid() != uid || metadata.mode() & 0o7777 != 0o700 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory must be caller-owned and 0700",
        ));
    }
    let pinned = std::path::PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd()));
    if !matches!(read_validated(directory)?, JournalRead::Evidence(_)) {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "trial lacks sole validated evidence",
        ));
    }
    let record = OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW | O_NONBLOCK)
        .open(pinned.join("record"))?;
    require_only_record(&pinned, &record)?;
    check(MarkerPhase::BeforeCreate)?;
    let mut marker = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(O_NOFOLLOW)
        .open(pinned.join(BEGIN_FIRST_NAME))?;
    check(MarkerPhase::AfterCreate)?;
    let created = marker.metadata()?;
    if !created.is_file() || created.uid() != uid || created.nlink() != 1 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "marker owner or type differs",
        ));
    }
    marker.set_permissions(fs::Permissions::from_mode(0o600))?;
    if marker.metadata()?.mode() & 0o7777 != 0o600 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "marker permissions differ from 0600",
        ));
    }
    operations.write_all(&mut marker, BEGIN_FIRST)?;
    check(MarkerPhase::AfterWrite)?;
    operations.sync_file(&marker)?;
    check(MarkerPhase::AfterFileSync)?;
    require_record_and_marker(&pinned, &record, &marker)?;
    operations.sync_directory(&dir)?;
    check(MarkerPhase::AfterDirectorySync)?;
    require_record_and_marker(&pinned, &record, &marker)?;
    Ok(())
}

fn require_record_and_marker(directory: &Path, record: &File, marker: &File) -> io::Result<()> {
    let mut found_record = false;
    let mut found_marker = false;
    for entry in fs::read_dir(directory)? {
        match entry?.file_name().to_str() {
            Some("record") if !found_record => found_record = true,
            Some(BEGIN_FIRST_NAME) if !found_marker => found_marker = true,
            _ => {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "ambiguous journal directory",
                ));
            }
        }
    }
    if !found_record || !found_marker {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "incomplete journal directory",
        ));
    }
    for (name, file) in [("record", record), (BEGIN_FIRST_NAME, marker)] {
        let expected = file.metadata()?;
        let actual = fs::symlink_metadata(directory.join(name))?;
        if !actual.is_file()
            || actual.dev() != expected.dev()
            || actual.ino() != expected.ino()
            || actual.uid() != expected.uid()
            || actual.mode() & 0o7777 != 0o600
            || actual.nlink() != 1
            || (name == BEGIN_FIRST_NAME && expected.len() != BEGIN_FIRST.len() as u64)
        {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "journal entry changed",
            ));
        }
    }
    Ok(())
}

fn require_empty(directory: &Path) -> io::Result<()> {
    if fs::read_dir(directory)?.next().transpose()?.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "journal directory is not empty",
        ));
    }
    Ok(())
}

fn require_only_record(directory: &Path, record: &File) -> io::Result<()> {
    let mut entries = fs::read_dir(directory)?;
    let first = entries.next().transpose()?;
    if first.as_ref().map(|entry| entry.file_name()) != Some("record".into())
        || entries.next().transpose()?.is_some()
    {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "ambiguous journal directory",
        ));
    }
    let expected = record.metadata()?;
    let actual = fs::symlink_metadata(directory.join("record"))?;
    if !actual.is_file() || actual.dev() != expected.dev() || actual.ino() != expected.ino() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "journal record was replaced",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt, symlink};
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::{Arc, Barrier};

    unsafe extern "C" {
        fn umask(mask: u32) -> u32;
    }

    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct Fixture(std::path::PathBuf);

    impl Fixture {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-j10-{}-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .expect("clock")
                    .as_nanos(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700);
            builder.create(&path).expect("private test directory");
            Self(path)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn initialized_directory_accepts_a_single_prepared_record() {
        let parent = Fixture::new();
        initialize(&parent.0, "trial").expect("initialize private directory");
        let directory = parent.0.join("trial");
        assert_eq!(fs::metadata(&directory).unwrap().mode() & 0o7777, 0o700);
        assert_eq!(inspect(&directory).unwrap(), JournalInspection::Empty);
        prepare(&directory, b"opaque evidence").expect("prepare record");
        assert_eq!(
            inspect(&directory).unwrap(),
            JournalInspection::EvidenceOnly
        );
        assert!(initialize(&parent.0, "trial").is_err());
        assert_eq!(
            inspect(&directory).unwrap(),
            JournalInspection::EvidenceOnly
        );
    }

    #[test]
    fn initialization_refuses_insecure_parent_and_untrusted_names() {
        let parent = Fixture::new();
        for name in ["", ".", "..", "a/b", "a\\b", " name", "a\0b"] {
            assert!(initialize(&parent.0, name).is_err(), "accepted {name:?}");
        }
        let link = parent.0.with_extension("link");
        symlink(&parent.0, &link).unwrap();
        assert!(initialize(&link, "trial").is_err());
        fs::remove_file(link).unwrap();
        fs::set_permissions(&parent.0, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(initialize(&parent.0, "trial").is_err());
        fs::set_permissions(&parent.0, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(parent.0.join("trial"), b"existing").unwrap();
        assert!(initialize(&parent.0, "trial").is_err());
        assert_eq!(fs::read(parent.0.join("trial")).unwrap(), b"existing");
    }

    #[test]
    fn process_exit_preserves_complete_evidence_but_refuses_partial_restart() {
        if let Some(kind) = std::env::var_os("DUO_JOURNAL_EXIT_CHILD") {
            let directory = std::path::PathBuf::from(
                std::env::var_os("DUO_JOURNAL_EXIT_DIRECTORY").expect("child directory"),
            );
            match kind.to_str().expect("test kind") {
                "complete" => {
                    prepare(&directory, b"saved evidence").expect("durable preparation");
                }
                "partial" => {
                    fs::write(directory.join("record"), HEADER).expect("incomplete record");
                }
                _ => panic!("unexpected child case"),
            }
            // Exit without running Rust destructors: the parent must inspect
            // independently after the writer process is gone.
            std::process::exit(42);
        }
        for (kind, expected) in [
            ("complete", JournalInspection::EvidenceOnly),
            ("partial", JournalInspection::Uncertain),
        ] {
            let parent = Fixture::new();
            initialize(&parent.0, "trial").expect("private directory");
            let directory = parent.0.join("trial");
            let result = std::process::Command::new(std::env::current_exe().unwrap())
                .arg("--exact")
                .arg("touch_routing::journal::tests::process_exit_preserves_complete_evidence_but_refuses_partial_restart")
                .env("DUO_JOURNAL_EXIT_CHILD", kind)
                .env("DUO_JOURNAL_EXIT_DIRECTORY", &directory)
                .status()
                .expect("writer child");
            assert_eq!(result.code(), Some(42));
            assert_eq!(inspect(&directory).unwrap(), expected);
            assert!(prepare(&directory, b"blind retry").is_err());
            assert!(initialize(&parent.0, "trial").is_err());
        }
    }

    #[test]
    fn inspection_classifies_complete_missing_and_partial_records_without_replay() {
        let dir = Fixture::new();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Empty);
        prepare(&dir.0, b"observed evidence").unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::EvidenceOnly);
        let mut wrong_header = fs::read(dir.0.join("record")).unwrap();
        wrong_header[0] ^= 1;
        fs::write(dir.0.join("record"), wrong_header).unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
        fs::write(dir.0.join("record"), HEADER).unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
    }

    #[test]
    fn inspection_refuses_ambiguous_oversized_symlink_and_insecure_entries() {
        let dir = Fixture::new();
        prepare(&dir.0, b"evidence").unwrap();
        let record = dir.0.join("record");
        fs::write(&record, vec![0; MAX_PAYLOAD + HEADER.len() + 9]).unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
        fs::remove_file(&record).unwrap();
        symlink("missing", &record).unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
        fs::remove_file(&record).unwrap();
        prepare(&dir.0, b"fresh").unwrap();
        fs::set_permissions(&record, fs::Permissions::from_mode(0o644)).unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
        fs::write(dir.0.join("unexpected"), b"x").unwrap();
        assert_eq!(inspect(&dir.0).unwrap(), JournalInspection::Uncertain);
    }

    #[test]
    fn prepared_entry_remains_inspectable_with_restrictive_umask() {
        if std::env::var_os("DUO_JOURNAL_UMASK_CHILD").is_some() {
            let parent = Fixture::new();
            // Only this isolated test child changes its process-wide umask.
            unsafe { umask(0o777) };
            initialize(&parent.0, "trial").unwrap();
            let directory = parent.0.join("trial");
            prepare(&directory, b"evidence").unwrap();
            assert_eq!(
                inspect(&directory).unwrap(),
                JournalInspection::EvidenceOnly
            );
            return;
        }
        let status = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::journal::tests::prepared_entry_remains_inspectable_with_restrictive_umask")
            .env("DUO_JOURNAL_UMASK_CHILD", "1")
            .status()
            .unwrap();
        assert!(status.success());
    }

    #[test]
    fn prepares_one_record_without_replacing_or_removing_it() {
        let dir = Fixture::new();
        assert_eq!(
            prepare(&dir.0, b"opaque evidence").expect("durable record"),
            JournalState::Prepared
        );
        let bytes = fs::read(dir.0.join("record")).expect("record");
        let mut expected = HEADER.to_vec();
        expected.extend_from_slice(&(b"opaque evidence".len() as u64).to_le_bytes());
        expected.extend_from_slice(b"opaque evidence");
        assert_eq!(bytes, expected);
        assert_eq!(
            fs::metadata(dir.0.join("record")).expect("metadata").mode() & 0o077,
            0
        );
        assert!(prepare(&dir.0, b"replacement").is_err());
        assert_eq!(fs::read(dir.0.join("record")).expect("unchanged"), bytes);
    }

    #[test]
    fn refuses_ambiguous_and_partial_existing_entries() {
        let dir = Fixture::new();
        fs::write(dir.0.join("unknown"), b"stale").expect("stale entry");
        assert!(prepare(&dir.0, b"new").is_err());
        assert_eq!(
            fs::read(dir.0.join("unknown")).expect("preserved"),
            b"stale"
        );
        fs::remove_file(dir.0.join("unknown")).expect("remove fixture entry");
        fs::write(dir.0.join("record"), b"partial").expect("partial record");
        assert!(prepare(&dir.0, b"new").is_err());
        assert_eq!(
            fs::read(dir.0.join("record")).expect("preserved"),
            b"partial"
        );
    }

    #[test]
    fn refuses_symlinks_and_nonprivate_directories() {
        let dir = Fixture::new();
        let link = dir.0.with_extension("link");
        symlink(&dir.0, &link).expect("directory symlink");
        assert!(prepare(&link, b"evidence").is_err());
        fs::remove_file(&link).expect("remove fixture link");
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o755)).expect("public mode");
        assert!(prepare(&dir.0, b"evidence").is_err());
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o700)).expect("private mode");
        symlink("missing", dir.0.join("record")).expect("record symlink");
        assert!(prepare(&dir.0, b"evidence").is_err());
        assert_eq!(
            fs::read_link(dir.0.join("record")).expect("preserved link"),
            Path::new("missing")
        );
    }

    #[test]
    fn concurrent_preparation_allows_only_one_record() {
        let dir = Fixture::new();
        let barrier = Arc::new(Barrier::new(3));
        let tasks: Vec<_> = (0..2)
            .map(|_| {
                let path = dir.0.clone();
                let barrier = Arc::clone(&barrier);
                std::thread::spawn(move || {
                    barrier.wait();
                    prepare(&path, b"one trial")
                })
            })
            .collect();
        barrier.wait();
        let results: Vec<_> = tasks
            .into_iter()
            .map(|task| task.join().expect("thread"))
            .collect();
        assert_eq!(results.iter().filter(|result| result.is_ok()).count(), 1);
        assert_eq!(fs::read_dir(&dir.0).expect("directory").count(), 1);
    }

    #[test]
    fn refuses_empty_or_oversized_input_without_creating_a_record() {
        let dir = Fixture::new();
        assert!(prepare(&dir.0, b"").is_err());
        assert!(prepare(&dir.0, &vec![0; 65_537]).is_err());
        assert_eq!(fs::read_dir(&dir.0).expect("directory").count(), 0);
    }
}
