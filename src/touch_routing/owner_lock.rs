//! Inert Linux J10 ownership lock. No device access, journal reads, or replay.

#[cfg(not(target_os = "linux"))]
compile_error!("touch J10 owner lock requires Linux flock and open flags");

use std::fs::{self, File, OpenOptions};
use std::io;
use std::os::raw::c_int;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::io::AsRawFd;
use std::path::Path;

// Linux open(2) and flock(2) constants. A forked child can retain the open
// file description until exec even with CLOEXEC; normal owner drop unlocks it.
const O_DIRECTORY: i32 = 0o200000;
const O_NOFOLLOW: i32 = 0o400000;
const O_NONBLOCK: i32 = 0o4000;
const LOCK_EX: c_int = 2;
const LOCK_NB: c_int = 4;
const LOCK_UN: c_int = 8;

unsafe extern "C" {
    fn flock(fd: c_int, operation: c_int) -> c_int;
    fn geteuid() -> u32;
    fn getpid() -> c_int;
}

fn refused(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, message)
}

/// Holds the transaction's exclusive lock for the acquiring process.
/// Do not transfer this guard or continue a transaction across fork.
#[derive(Debug)]
pub struct OwnerLock {
    _file: File,
    _directory: File,
    acquiring_pid: c_int,
}

impl Drop for OwnerLock {
    fn drop(&mut self) {
        self.unlock_in_acquiring_process();
    }
}

impl OwnerLock {
    fn unlock_in_acquiring_process(&self) {
        // SAFETY: getpid is argument-free; the file owns a live descriptor.
        // A child must not unlock the shared description on its parent's behalf.
        // Unlock is best-effort; field drop still closes both descriptors.
        unsafe {
            if getpid() == self.acquiring_pid {
                let _ = flock(self._file.as_raw_fd(), LOCK_UN);
            }
        }
    }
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
        // Arm cleanup before any further fallible operation, including sync.
        let owner = Self {
            _file: file,
            _directory: directory,
            // SAFETY: getpid takes no arguments and returns this process's PID.
            acquiring_pid: unsafe { getpid() },
        };
        // Every acquirer syncs the entry and its directory while holding the
        // lock: a second process can win before the creator reaches this step.
        owner._file.sync_all()?;
        owner._directory.sync_all()?;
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
        Ok(owner)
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
    fn owner_drop_releases_lock_while_forked_child_keeps_descriptor() {
        use std::ffi::c_void;
        use std::io::Read;
        use std::os::unix::net::UnixStream;
        use std::time::Duration;

        unsafe extern "C" {
            fn fork() -> c_int;
            fn kill(pid: c_int, signal: c_int) -> c_int;
            fn read(fd: c_int, buffer: *mut c_void, count: usize) -> isize;
            fn write(fd: c_int, buffer: *const c_void, count: usize) -> isize;
            fn waitpid(pid: c_int, status: *mut c_int, options: c_int) -> c_int;
            fn _exit(status: c_int) -> !;
        }

        let dir = PrivateDir::new();
        let owner = OwnerLock::acquire(&dir.0).unwrap();
        let (mut parent, child) = UnixStream::pair().unwrap();
        parent
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();

        let child_fd = child.as_raw_fd();
        // SAFETY: the child calls only async-signal-safe C functions and _exit;
        // it never allocates, unwinds, runs Rust destructors or accesses hardware.
        let pid = unsafe { fork() };
        assert!(pid >= 0);
        if pid == 0 {
            // SAFETY: child_fd is inherited and live; both buffers are stack bytes.
            unsafe {
                owner.unlock_in_acquiring_process();
                let ready = 1u8;
                let mut release = 0u8;
                if write(child_fd, (&raw const ready).cast(), 1) != 1
                    || read(child_fd, (&raw mut release).cast(), 1) != 1
                    || release != 2
                {
                    _exit(43);
                }
                _exit(42);
            }
        }
        let mut ready = [0];
        let handshake = parent.read_exact(&mut ready);
        let still_held = OwnerLock::acquire(&dir.0);
        drop(owner);
        let reacquired = OwnerLock::acquire(&dir.0);
        // SAFETY: pid identifies our unreaped child. SIGKILL cannot be ignored
        // or blocked; cleanup does not depend on inherited signal handlers.
        let killed = unsafe { kill(pid, 9) };
        let mut status = 0;
        let reaped = loop {
            // SAFETY: pid is our child and status is writable. Reap before asserting.
            let result = unsafe { waitpid(pid, &mut status, 0) };
            if result == -1 && io::Error::last_os_error().kind() == io::ErrorKind::Interrupted {
                continue;
            }
            break result;
        };
        assert!(handshake.is_ok());
        assert_eq!(ready, [1]);
        assert_eq!(killed, 0);
        assert_eq!(reaped, pid);
        assert_eq!(status, 9);
        assert!(matches!(still_held, Err(ref error) if error.kind() == io::ErrorKind::WouldBlock));
        assert!(
            reacquired.is_ok(),
            "owner drop did not release: {reacquired:?}"
        );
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
