//! Read-only evidence for a captured XInput event node; not session or panel authentication.

use std::fs;
use std::io;
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::path::{Path, PathBuf};

const EXPECTED_NAME: &str = "ELAN9009:00 04F3:2A5A";

/// Filesystem identity of the captured character node, without opening its event stream.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CharNode {
    pub is_char_device: bool,
    pub filesystem_device: u64,
    pub inode: u64,
    pub major: u64,
    pub minor: u64,
}

/// Read-only stat adapter; tests can supply synthetic character-node metadata.
pub trait NodeInspector {
    fn inspect(&self, path: &Path) -> io::Result<CharNode>;
}

/// Production lstat of a device node. A symlink is never accepted as the node.
pub struct RealNodeInspector;

impl NodeInspector for RealNodeInspector {
    fn inspect(&self, path: &Path) -> io::Result<CharNode> {
        let metadata = fs::symlink_metadata(path)?;
        let rdev = metadata.rdev();
        Ok(CharNode {
            is_char_device: metadata.file_type().is_char_device(),
            filesystem_device: metadata.dev(),
            inode: metadata.ino(),
            major: ((rdev >> 8) & 0xfff) | (rdev >> 32 & !0xfff),
            minor: (rdev & 0xff) | ((rdev >> 12) & !0xff),
        })
    }
}

/// Observed identity for this read-only binding; compare with a subsequent capture.
/// Inodes can be reused; this is not durable proof of a physical device.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Binding {
    pub device_node: PathBuf,
    pub node: CharNode,
    pub major: u64,
    pub minor: u64,
    pub event_path: PathBuf,
    pub event_filesystem_device: u64,
    pub event_inode: u64,
    pub input_filesystem_device: u64,
    pub input_inode: u64,
}

/// Binding failed closed due to an invalid path, missing/unreadable evidence, escape or drift.
#[derive(Debug)]
pub enum BindError {
    InvalidNode,
    MissingOrUnreadable(io::Error),
    OutsideAllowedRoot,
    Mismatch,
}

fn read_error(error: io::Error) -> BindError {
    BindError::MissingOrUnreadable(error)
}

fn confined(path: &Path, root: &Path, extra: Option<&Path>) -> Result<PathBuf, BindError> {
    let resolved = fs::canonicalize(path).map_err(read_error)?;
    if !resolved.starts_with(root) && !extra.is_some_and(|allowed| resolved.starts_with(allowed)) {
        return Err(BindError::OutsideAllowedRoot);
    }
    Ok(resolved)
}

/// Bind a captured, literal `/dev/input/eventN` to matching read-only sysfs evidence.
///
/// `sysfs_root` is normally `/sys`; `allowed_device_root` explicitly permits an
/// additional canonical device subtree (e.g. a fixture). No device stream is opened.
/// Pass the previous binding to refuse changed inode/identity evidence within a
/// caller-managed lifetime. This does not authenticate XInput, a session or a panel.
/// Concurrent sysfs/udev changes can still race these path-based reads; consumers
/// must not use this evidence alone as authorization for input or display writes.
pub fn bind_with_inspector(
    sysfs_root: &Path,
    allowed_device_root: Option<&Path>,
    device_node: &str,
    inspector: &impl NodeInspector,
    previous: Option<&Binding>,
) -> Result<Binding, BindError> {
    let suffix = device_node
        .strip_prefix("/dev/input/event")
        .ok_or(BindError::InvalidNode)?;
    if suffix.is_empty()
        || suffix.len() > 10
        || !suffix.bytes().all(|b| b.is_ascii_digit())
        || (suffix.len() > 1 && suffix.starts_with('0'))
        || suffix.parse::<u32>().is_err()
    {
        return Err(BindError::InvalidNode);
    }
    let root = fs::canonicalize(sysfs_root).map_err(read_error)?;
    let extra = allowed_device_root
        .map(fs::canonicalize)
        .transpose()
        .map_err(read_error)?;
    let node_path = Path::new(device_node);
    let node = inspector.inspect(node_path).map_err(read_error)?;
    if !node.is_char_device {
        return Err(BindError::Mismatch);
    }
    let event_link = root.join("class/input").join(format!("event{suffix}"));
    let event_path = confined(&event_link, &root, extra.as_deref())?;
    let input_path = confined(&event_link.join("device"), &root, extra.as_deref())?;
    let dev_path = confined(&event_link.join("dev"), &root, extra.as_deref())?;
    let name_path = confined(&event_link.join("device/name"), &root, extra.as_deref())?;
    let event = fs::metadata(&event_path).map_err(read_error)?;
    let input = fs::metadata(&input_path).map_err(read_error)?;
    if !event.is_dir()
        || !input.is_dir()
        || !dev_path.starts_with(&event_path)
        || !name_path.starts_with(&input_path)
    {
        return Err(BindError::Mismatch);
    }
    let dev = fs::read_to_string(&dev_path).map_err(read_error)?;
    let (major, minor) = dev
        .trim_end_matches('\n')
        .split_once(':')
        .ok_or(BindError::Mismatch)?;
    if major.parse::<u64>().ok() != Some(node.major)
        || minor.parse::<u64>().ok() != Some(node.minor)
        || fs::read_to_string(&name_path)
            .map_err(read_error)?
            .trim_end_matches('\n')
            != EXPECTED_NAME
    {
        return Err(BindError::Mismatch);
    }
    // Reject observable replacement during the individual path-based reads.
    if confined(&event_link, &root, extra.as_deref())? != event_path
        || confined(&event_link.join("device"), &root, extra.as_deref())? != input_path
        || confined(&event_link.join("dev"), &root, extra.as_deref())? != dev_path
        || confined(&event_link.join("device/name"), &root, extra.as_deref())? != name_path
        || fs::metadata(&event_path).map_err(read_error)?.ino() != event.ino()
        || fs::metadata(&input_path).map_err(read_error)?.ino() != input.ino()
        || inspector.inspect(node_path).map_err(read_error)? != node
    {
        return Err(BindError::Mismatch);
    }
    let binding = Binding {
        device_node: node_path.to_path_buf(),
        node,
        major: node.major,
        minor: node.minor,
        event_path,
        event_filesystem_device: event.dev(),
        event_inode: event.ino(),
        input_filesystem_device: input.dev(),
        input_inode: input.ino(),
    };
    if previous.is_some_and(|prior| prior != &binding) {
        return Err(BindError::Mismatch);
    }
    Ok(binding)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct Fixture {
        root: PathBuf,
        sys: PathBuf,
        devices: PathBuf,
    }

    impl Fixture {
        fn new() -> Self {
            let root = std::env::temp_dir().join(format!(
                "duo-sysfs-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let sys = root.join("sys");
            let devices = root.join("devices");
            std::fs::create_dir_all(sys.join("class/input")).unwrap();
            std::fs::create_dir_all(devices.join("input0/event42")).unwrap();
            std::fs::write(devices.join("input0/event42/dev"), "13:42\n").unwrap();
            std::fs::write(devices.join("input0/name"), "ELAN9009:00 04F3:2A5A\n").unwrap();
            symlink("..", devices.join("input0/event42/device")).unwrap();
            symlink(
                devices.join("input0/event42"),
                sys.join("class/input/event42"),
            )
            .unwrap();
            Self { root, sys, devices }
        }

        fn bind(
            &self,
            inspector: &FakeNode,
            previous: Option<&Binding>,
        ) -> Result<Binding, BindError> {
            bind_with_inspector(
                &self.sys,
                Some(&self.devices),
                "/dev/input/event42",
                inspector,
                previous,
            )
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            std::fs::remove_dir_all(&self.root).unwrap();
        }
    }

    #[derive(Clone, Copy)]
    struct FakeNode(CharNode);

    impl NodeInspector for FakeNode {
        fn inspect(&self, _: &Path) -> std::io::Result<CharNode> {
            Ok(self.0)
        }
    }

    fn node() -> FakeNode {
        FakeNode(CharNode {
            is_char_device: true,
            filesystem_device: 1,
            inode: 123,
            major: 13,
            minor: 42,
        })
    }

    #[test]
    fn binds_captured_node_and_preserves_lifetime_evidence() {
        let fixture = Fixture::new();
        let first = fixture.bind(&node(), None).unwrap();
        assert_eq!(first.device_node, Path::new("/dev/input/event42"));
        assert_eq!(first.major, 13);
        assert_eq!(first.minor, 42);
        assert_eq!(fixture.bind(&node(), Some(&first)).unwrap(), first);
        let changed = FakeNode(CharNode {
            inode: 124,
            ..node().0
        });
        assert!(fixture.bind(&changed, Some(&first)).is_err());
    }

    #[test]
    fn refuses_wrong_name_dev_number_non_character_and_missing_paths() {
        let fixture = Fixture::new();
        std::fs::write(fixture.devices.join("input0/name"), "other\n").unwrap();
        assert!(fixture.bind(&node(), None).is_err());
        std::fs::write(
            fixture.devices.join("input0/name"),
            "ELAN9009:00 04F3:2A5A\n",
        )
        .unwrap();
        std::fs::write(fixture.devices.join("input0/event42/dev"), "13:43\n").unwrap();
        assert!(fixture.bind(&node(), None).is_err());
        std::fs::write(fixture.devices.join("input0/event42/dev"), "13:42\n").unwrap();
        assert!(
            fixture
                .bind(
                    &FakeNode(CharNode {
                        is_char_device: false,
                        ..node().0
                    }),
                    None
                )
                .is_err()
        );
        std::fs::remove_file(fixture.devices.join("input0/name")).unwrap();
        assert!(fixture.bind(&node(), None).is_err());
    }

    #[test]
    fn refuses_escaped_symlinks_without_explicit_allowed_subtree() {
        let fixture = Fixture::new();
        assert!(
            bind_with_inspector(&fixture.sys, None, "/dev/input/event42", &node(), None).is_err()
        );
        let outside = fixture.root.join("outside");
        std::fs::create_dir_all(&outside).unwrap();
        std::fs::write(outside.join("name"), "ELAN9009:00 04F3:2A5A\n").unwrap();
        std::fs::remove_file(fixture.devices.join("input0/event42/device")).unwrap();
        symlink(&outside, fixture.devices.join("input0/event42/device")).unwrap();
        assert!(fixture.bind(&node(), None).is_err());
    }

    #[test]
    fn real_inspector_stats_character_node_without_opening_it() {
        let metadata = RealNodeInspector.inspect(Path::new("/dev/null")).unwrap();
        assert!(metadata.is_char_device);
        assert_eq!((metadata.major, metadata.minor), (1, 3));
        assert!(metadata.inode > 0);
        assert!(
            RealNodeInspector
                .inspect(Path::new("/dev/does-not-exist-duo-sysfs"))
                .is_err()
        );
    }

    #[test]
    fn refuses_missing_event_and_changed_sysfs_event_inode() {
        let fixture = Fixture::new();
        let first = fixture.bind(&node(), None).unwrap();
        let event = fixture.devices.join("input0/event42");
        let replaced = fixture.devices.join("input0/old-event42");
        std::fs::rename(&event, &replaced).unwrap();
        assert!(fixture.bind(&node(), None).is_err());
        std::fs::create_dir(&event).unwrap();
        std::fs::write(event.join("dev"), "13:42\n").unwrap();
        symlink("..", event.join("device")).unwrap();
        assert!(fixture.bind(&node(), Some(&first)).is_err());
    }

    #[test]
    fn refuses_noncanonical_or_non_event_nodes() {
        let fixture = Fixture::new();
        for path in [
            "/dev/input/event",
            "/dev/input/event42/../event42",
            "/dev/input/event42x",
            "/dev/input/event0042",
            "/dev/input/event42949672960",
        ] {
            assert!(
                bind_with_inspector(&fixture.sys, Some(&fixture.devices), path, &node(), None)
                    .is_err(),
                "{path}"
            );
        }
    }
}
