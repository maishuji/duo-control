//! Read-only GX650RX host evidence. No input event stream or setter is opened.
//! Session labels and matching sysfs evidence are not authentication or write permission.

use std::io::{self, Read};
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use super::observe::ObservationSource;
use super::sysfs::{self, BindError, Binding, RealNodeInspector};
use crate::display::{self, DisplayOutput};

const XINPUT_TIMEOUT: Duration = Duration::from_secs(5);
const MAX_OUTPUT_BYTES: usize = 64 * 1024;

/// Read-only XInput, KScreen and sysfs adapter. The production helper is pinned
/// to Debian's `/usr/bin/xinput`; injection is for controlled fixtures, not a CLI option.
#[derive(Debug, Clone)]
pub struct HostObservationSource {
    xinput: PathBuf,
}

impl Default for HostObservationSource {
    fn default() -> Self {
        Self::new()
    }
}

impl HostObservationSource {
    /// Use the pinned host executable; no PATH search or runtime command setting.
    pub fn new() -> Self {
        Self::with_xinput_path(Path::new("/usr/bin/xinput"))
    }

    /// Supply an executable path for controlled tests or explicit embedding.
    /// Callers must trust this executable; it is never derived from XInput output.
    pub fn with_xinput_path(path: &Path) -> Self {
        Self {
            xinput: path.to_path_buf(),
        }
    }

    fn run_xinput(&self, arguments: &[&str]) -> io::Result<String> {
        let (mut stdout, stdout_writer) = UnixStream::pair()?;
        let (mut stderr, stderr_writer) = UnixStream::pair()?;
        stdout.set_nonblocking(true)?;
        stderr.set_nonblocking(true)?;
        let mut child = Command::new(&self.xinput)
            .args(arguments)
            .stdin(Stdio::null())
            .stdout(Stdio::from(OwnedFd::from(stdout_writer)))
            .stderr(Stdio::from(OwnedFd::from(stderr_writer)))
            .spawn()?;
        let result = collect_output(&mut child, &mut stdout, &mut stderr, XINPUT_TIMEOUT);
        if result.is_err() {
            let _ = child.kill();
            let _ = child.wait();
        }
        result
    }
}

impl ObservationSource for HostObservationSource {
    fn xinput_list_short(&self) -> io::Result<String> {
        self.run_xinput(&["--list", "--short"])
    }

    fn xinput_props(&self, id: u32) -> io::Result<String> {
        self.run_xinput(&["--list-props", &id.to_string()])
    }

    fn kscreen_outputs(&self) -> io::Result<Vec<DisplayOutput>> {
        display::inventory_displays()
    }

    fn bind_node(&self, node: &str, previous: Option<&Binding>) -> Result<Binding, BindError> {
        sysfs::bind_with_inspector(Path::new("/sys"), None, node, &RealNodeInspector, previous)
    }
}

fn drain(pipe: &mut UnixStream, bytes: &mut Vec<u8>) -> io::Result<bool> {
    let mut buffer = [0; 4096];
    loop {
        match pipe.read(&mut buffer) {
            Ok(0) => return Ok(true),
            Ok(count) => {
                if count > MAX_OUTPUT_BYTES.saturating_sub(bytes.len()) {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "xinput output exceeds limit",
                    ));
                }
                bytes.extend_from_slice(&buffer[..count]);
            }
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => return Ok(false),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error),
        }
    }
}

fn collect_output(
    child: &mut Child,
    stdout: &mut UnixStream,
    stderr: &mut UnixStream,
    timeout: Duration,
) -> io::Result<String> {
    let deadline = Instant::now() + timeout;
    let mut out = Vec::new();
    let mut err = Vec::new();
    let mut status = None;
    let mut out_done = false;
    let mut err_done = false;
    loop {
        if Instant::now() >= deadline {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "xinput exceeded command timeout",
            ));
        }
        if !out_done {
            out_done = drain(stdout, &mut out)?;
        }
        if !err_done {
            err_done = drain(stderr, &mut err)?;
        }
        if status.is_none() {
            status = child.try_wait()?;
        }
        if out_done
            && err_done
            && let Some(status) = status
        {
            if !status.success() {
                return Err(io::Error::other(format!(
                    "xinput failed with {status}: {}",
                    String::from_utf8_lossy(&err).trim()
                )));
            }
            return String::from_utf8(out)
                .map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error));
        }
        thread::sleep(Duration::from_millis(5));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);
    static EXECUTABLE_FIXTURE: Mutex<()> = Mutex::new(());

    struct Fixture {
        dir: PathBuf,
        executable: PathBuf,
    }

    impl Fixture {
        fn new(body: &str) -> Self {
            let dir = std::env::temp_dir().join(format!(
                "duo-xinput-host-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir(&dir).unwrap();
            let executable = dir.join("xinput");
            fs::write(&executable, format!("#!/bin/sh\n{body}\n")).unwrap();
            fs::set_permissions(&executable, fs::Permissions::from_mode(0o700)).unwrap();
            Self { dir, executable }
        }

        fn source(&self) -> HostObservationSource {
            HostObservationSource::with_xinput_path(&self.executable)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.dir).unwrap();
        }
    }

    /// Opt-in evidence capture; inherited session labels remain untrusted.
    #[test]
    #[ignore = "read-only GX650RX/X11 session check; never authenticates the caller"]
    fn reads_unverified_snapshot_on_current_x11_session() {
        use super::super::observe::{SessionContext, observe_touch_route};

        let session_type = std::env::var("XDG_SESSION_TYPE").expect("XDG_SESSION_TYPE");
        let session_id = std::env::var("XDG_SESSION_ID").expect("XDG_SESSION_ID");
        let display = std::env::var("DISPLAY").expect("DISPLAY");
        let context = SessionContext {
            session_type: &session_type,
            session_id: &session_id,
            display: &display,
        };
        let source = HostObservationSource::new();
        let first = observe_touch_route(&source, context, None).expect("first read-only capture");
        let second = observe_touch_route(&source, context, Some(&first))
            .expect("unchanged second read-only capture");
        assert_eq!(first, second);
    }

    #[test]
    fn allows_only_listing_and_numeric_property_arguments() {
        let _guard = EXECUTABLE_FIXTURE.lock().unwrap();
        let fixture = Fixture::new(
            "printf '%s\\n' \"$*\" >> \"$0.log\"\ncase \"$*\" in\n  '--list --short') printf 'devices\\n' ;;\n  '--list-props 4294967295') printf 'properties\\n' ;;\n  *) exit 99 ;;\nesac",
        );
        let source = fixture.source();
        assert_eq!(source.xinput_list_short().unwrap(), "devices\n");
        assert_eq!(source.xinput_props(u32::MAX).unwrap(), "properties\n");
        assert_eq!(
            fs::read_to_string(fixture.dir.join("xinput.log")).unwrap(),
            "--list --short\n--list-props 4294967295\n"
        );
    }

    #[test]
    fn propagates_failure_without_running_a_setter() {
        let _guard = EXECUTABLE_FIXTURE.lock().unwrap();
        let fixture = Fixture::new(
            "case \"$*\" in\n  '--list --short') echo 'unavailable' >&2; exit 7 ;;\n  *) echo setter > \"$0.setter\"; exit 99 ;;\nesac",
        );
        let error = fixture.source().xinput_list_short().unwrap_err();
        assert!(error.to_string().contains("unavailable"));
        assert!(!fixture.dir.join("xinput.setter").exists());
    }

    #[test]
    fn times_out_and_reaps_a_hanging_executable() {
        let _guard = EXECUTABLE_FIXTURE.lock().unwrap();
        let fixture = Fixture::new("exec /bin/sleep 10");
        let start = Instant::now();
        let error = fixture.source().xinput_props(22).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        assert!(start.elapsed() < Duration::from_secs(8));
    }

    #[test]
    fn rejects_oversized_stdout_and_stderr_without_pipe_deadlock() {
        let _guard = EXECUTABLE_FIXTURE.lock().unwrap();
        for stream in ["", " >&2"] {
            let fixture = Fixture::new(&format!("printf '%*s'{stream} 65537 ''"));
            let error = fixture.source().xinput_list_short().unwrap_err();
            assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        }
    }
}
