//! Inert, single-record J10 journal. No host access, replay, deletion, or restore authority.

#[cfg(not(target_os = "linux"))]
compile_error!("touch J10 journal requires Linux open flags and /proc/self/fd");

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::io::AsRawFd;
use std::path::Path;

// Linux open(2) flags. The directory fd pins the target against path replacement.
const O_DIRECTORY: i32 = 0o200000;
const O_NOFOLLOW: i32 = 0o400000;
const MAX_PAYLOAD: usize = 64 * 1024;
const HEADER: &[u8] = b"TOUCH-J10\0\x01";

/// A durable prepared record, not evidence of identity or permission to restore.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum JournalState {
    Prepared,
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
    if record.metadata()?.uid() != metadata.uid() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "journal directory owner differs from writer",
        ));
    }
    record.write_all(HEADER)?;
    record.write_all(&(payload.len() as u64).to_le_bytes())?;
    record.write_all(payload)?;
    record.sync_all()?;
    require_only_record(&pinned, &record)?;
    dir.sync_all()?;
    require_only_record(&pinned, &record)?;
    Ok(JournalState::Prepared)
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
