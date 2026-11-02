//! Inert Linux J10 ownership lock. No device access, journal reads, or replay.

#[cfg(not(target_os = "linux"))]
compile_error!("touch J10 owner lock requires Linux flock and open flags");

use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::raw::c_int;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::io::AsRawFd;
use std::path::Path;

// Linux open(2) and flock(2) constants. flock is associated with the open
// file description; closing the sole owned fd on drop releases the lock.
const O_DIRECTORY: i32 = 0o200000;
const O_NOFOLLOW: i32 = 0o400000;
const O_NONBLOCK: i32 = 0o4000;
const LOCK_EX: c_int = 2;
const LOCK_NB: c_int = 4;

unsafe extern "C" {
    fn flock(fd: c_int, operation: c_int) -> c_int;
    fn geteuid() -> u32;
}

fn refused(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, message)
}

/// Holds the transaction's exclusive lock until this value is dropped.
#[derive(Debug)]
pub struct OwnerLock {
    _file: File,
    _directory: File,
}

impl OwnerLock {
    /// Acquire a nonblocking exclusive lock in a caller-controlled, pre-existing
    /// 0700 directory owned by the effective user. The caller must exclusively
    /// control this directory for the entire transaction: another process with
    /// the same UID can replace entries or ignore advisory locks. Ancestor paths
    /// must also be trusted. The persistent entry is never unlinked by this API.
    /// This lock alone does not authorize host writes or establish recovery.
    pub fn acquire(parent: &Path) -> io::Result<Self> {
        let directory = OpenOptions::new()
            .read(true)
            .custom_flags(O_DIRECTORY | O_NOFOLLOW)
            .open(parent)?;
        let parent_info = directory.metadata()?;
        // SAFETY: geteuid has no arguments and returns the calling process's
        // effective UID; the Linux C ABI declares uid_t as unsigned 32-bit.
        let uid = unsafe { geteuid() };
        if !parent_info.is_dir() || parent_info.uid() != uid || parent_info.mode() & 0o7777 != 0o700
        {
            return Err(refused("lock parent must be owned by caller and 0700"));
        }
        // Address the opened directory, not a replaceable pathname. If procfs
        // is unavailable, opening the entry fails rather than falling back.
        let pinned = format!("/proc/self/fd/{}", directory.as_raw_fd());
        let entry = Path::new(&pinned).join("owner.lock");
        let (file, created) = match OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(O_NOFOLLOW | O_NONBLOCK)
            .open(&entry)
        {
            Ok(file) => (file, true),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => (
                OpenOptions::new()
                    .read(true)
                    .write(true)
                    .custom_flags(O_NOFOLLOW | O_NONBLOCK)
                    .open(&entry)?,
                false,
            ),
            Err(error) => return Err(error),
        };
        if created {
            // fchmod on the fd (not a path) corrects a restrictive umask.
            file.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        let info = file.metadata()?;
        if !info.is_file()
            || info.uid() != uid
            || info.mode() & 0o7777 != 0o600
            || info.nlink() != 1
        {
            return Err(refused(
                "lock entry must be owned regular 0600 with one link",
            ));
        }
        // SAFETY: file owns a live fd, and flock takes an integer fd and flags.
        // This is nonblocking; a conflicting owner produces an OS error.
        if unsafe { flock(file.as_raw_fd(), LOCK_EX | LOCK_NB) } != 0 {
            return Err(io::Error::last_os_error());
        }
        // Every acquirer syncs the entry and its directory while holding the
        // lock: a second process can win before the creator reaches this step.
        file.sync_all()?;
        directory.sync_all()?;
        let current = fs::symlink_metadata(&entry)?;
        if !current.is_file()
            || current.dev() != info.dev()
            || current.ino() != info.ino()
            || current.uid() != uid
            || current.mode() & 0o7777 != 0o600
            || current.nlink() != 1
        {
            return Err(refused("lock entry changed while acquiring"));
        }
        Ok(Self {
            _file: file,
            _directory: directory,
        })
    }

    /// Resolve paths under the pinned parent only while this lock is held.
    pub(crate) fn pinned_directory(&self) -> std::path::PathBuf {
        // The final component is ".", not the procfs fd symlink: callers
        // opening the directory with O_NOFOLLOW can still pin this descriptor.
        std::path::PathBuf::from(format!("/proc/self/fd/{}/.", self._directory.as_raw_fd()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::{self, OpenOptions};
    use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct PrivateDir(PathBuf);

    impl PrivateDir {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-owner-lock-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700);
            builder.create(&path).unwrap();
            Self(path)
        }

        fn lock_path(&self) -> PathBuf {
            self.0.join("owner.lock")
        }
    }

    impl Drop for PrivateDir {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn second_owner_refused_while_first_is_held() {
        let dir = PrivateDir::new();
        let first = OwnerLock::acquire(&dir.0).unwrap();
        assert!(OwnerLock::acquire(&dir.0).is_err());
        drop(first);
        assert!(dir.lock_path().exists());
    }

    #[test]
    fn restart_child() {
        let Some(path) = std::env::var_os("DUO_OWNER_LOCK_CHILD_DIR") else {
            return;
        };
        if std::env::var_os("DUO_OWNER_LOCK_EXPECT_BUSY").is_some() {
            assert_eq!(
                OwnerLock::acquire(Path::new(&path)).unwrap_err().kind(),
                io::ErrorKind::WouldBlock
            );
            return;
        }
        let lock = OwnerLock::acquire(Path::new(&path)).unwrap();
        assert_eq!(
            lock._file.metadata().unwrap().ino(),
            std::env::var("DUO_OWNER_LOCK_INODE")
                .unwrap()
                .parse::<u64>()
                .unwrap()
        );
    }

    #[test]
    fn another_process_refuses_while_owner_is_alive() {
        let dir = PrivateDir::new();
        let first = OwnerLock::acquire(&dir.0).unwrap();
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::owner_lock::tests::restart_child")
            .env("DUO_OWNER_LOCK_CHILD_DIR", &dir.0)
            .env("DUO_OWNER_LOCK_EXPECT_BUSY", "1")
            .status()
            .unwrap();
        assert!(result.success());
        drop(first);
    }

    #[test]
    fn after_drop_new_process_acquires_same_inode() {
        let dir = PrivateDir::new();
        let first = OwnerLock::acquire(&dir.0).unwrap();
        let inode = first._file.metadata().unwrap().ino();
        drop(first);
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::owner_lock::tests::restart_child")
            .env("DUO_OWNER_LOCK_CHILD_DIR", &dir.0)
            .env("DUO_OWNER_LOCK_INODE", inode.to_string())
            .status()
            .unwrap();
        assert!(result.success());
        assert_eq!(fs::metadata(dir.lock_path()).unwrap().ino(), inode);
    }

    #[test]
    fn interrupted_creation_leaves_inaccessible_entry_for_review() {
        if let Some(path) = std::env::var_os("DUO_OWNER_LOCK_PARTIAL_CHILD") {
            OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o000)
                .open(Path::new(&path).join("owner.lock"))
                .unwrap();
            // Simulate loss before mode correction and directory sync.
            std::process::exit(42);
        }
        let dir = PrivateDir::new();
        let result = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::owner_lock::tests::interrupted_creation_leaves_inaccessible_entry_for_review")
            .env("DUO_OWNER_LOCK_PARTIAL_CHILD", &dir.0)
            .status()
            .unwrap();
        assert_eq!(result.code(), Some(42));
        let before = fs::symlink_metadata(dir.lock_path()).unwrap();
        assert_eq!(before.mode() & 0o7777, 0);
        assert!(OwnerLock::acquire(&dir.0).is_err());
        assert_eq!(
            fs::symlink_metadata(dir.lock_path()).unwrap().ino(),
            before.ino()
        );
    }

    #[test]
    fn rejects_symlink_and_wrong_mode_entries() {
        let dir = PrivateDir::new();
        std::os::unix::fs::symlink("missing", dir.lock_path()).unwrap();
        assert!(OwnerLock::acquire(&dir.0).is_err());
        fs::remove_file(dir.lock_path()).unwrap();
        let entry = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(dir.lock_path())
            .unwrap();
        entry
            .set_permissions(fs::Permissions::from_mode(0o644))
            .unwrap();
        assert_eq!(
            OwnerLock::acquire(&dir.0).unwrap_err().kind(),
            io::ErrorKind::PermissionDenied
        );
    }

    #[test]
    fn rejects_hardlinked_entry() {
        let dir = PrivateDir::new();
        let entry = dir.lock_path();
        let other = dir.0.join("other");
        let file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&entry)
            .unwrap();
        file.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        fs::hard_link(&entry, &other).unwrap();
        assert_eq!(
            OwnerLock::acquire(&dir.0).unwrap_err().kind(),
            io::ErrorKind::PermissionDenied
        );
    }

    #[test]
    fn rejects_non_private_or_symlink_parent() {
        let dir = PrivateDir::new();
        let link = dir.0.with_extension("link");
        std::os::unix::fs::symlink(&dir.0, &link).unwrap();
        assert!(OwnerLock::acquire(&link).is_err());
        fs::remove_file(link).unwrap();
        fs::set_permissions(&dir.0, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(OwnerLock::acquire(&dir.0).is_err());
    }
}
