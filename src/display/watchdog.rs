use std::ffi::OsString;
use std::io::{self, BufRead, BufReader};
use std::path::Path;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::Duration;

/// A detached process and its one-shot readiness handshake.
pub struct DetachedProcess {
    child: Child,
    readiness: Receiver<io::Result<String>>,
}

impl DetachedProcess {
    /// Wait for the worker to write the exact line `READY` within `timeout`.
    pub fn wait_until_ready(&self, timeout: Duration) -> io::Result<()> {
        let line = match self.readiness.recv_timeout(timeout) {
            Ok(result) => result?,
            Err(RecvTimeoutError::Timeout) => {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "detached worker did not become ready in time",
                ));
            }
            Err(RecvTimeoutError::Disconnected) => {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "detached worker exited before the readiness handshake",
                ));
            }
        };
        if line.trim_end() != "READY" {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "detached worker returned an invalid readiness message",
            ));
        }
        Ok(())
    }

    /// Wait for the detached worker to exit. Normally a caller should not need this.
    pub fn wait(mut self) -> io::Result<ExitStatus> {
        self.child.wait()
    }
}

/// Start a worker in a new session so it can outlive its caller.
///
/// The caller must wait for the worker's readiness handshake and verify that it
/// can restore the requested state before making any display change. This
/// requires util-linux `setsid` and returns an error if that program cannot be
/// started.
pub fn spawn_detached_process(
    program: &Path,
    arguments: &[OsString],
) -> io::Result<DetachedProcess> {
    let mut child = Command::new("setsid")
        .args(["--fork", "--wait"])
        .arg(program)
        .args(arguments)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("detached worker stdout pipe was not available"))?;
    let (readiness_sender, readiness) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let mut line = String::new();
        let result = BufReader::new(stdout)
            .read_line(&mut line)
            .and_then(|count| {
                if count == 0 {
                    Err(io::Error::new(
                        io::ErrorKind::UnexpectedEof,
                        "detached worker exited before the readiness handshake",
                    ))
                } else {
                    Ok(line)
                }
            });
        let _ = readiness_sender.send(result);
    });
    Ok(DetachedProcess { child, readiness })
}

#[cfg(test)]
mod tests {
    use super::spawn_detached_process;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::process::Command;
    use std::thread;
    use std::time::{Duration, Instant};

    fn wait_for_file(path: &std::path::Path, timeout: Duration) -> bool {
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if path.exists() {
                return true;
            }
            thread::sleep(Duration::from_millis(25));
        }
        path.exists()
    }

    #[test]
    fn detached_worker_survives_parent_termination() {
        if std::env::var_os("DUO_WATCHDOG_TEST_PARENT").is_some() {
            let worker = std::env::var_os("DUO_WATCHDOG_TEST_WORKER")
                .expect("worker path is supplied by the outer test");
            let ready = std::env::var_os("DUO_WATCHDOG_TEST_READY")
                .expect("ready path is supplied by the outer test");
            let worker = std::path::PathBuf::from(worker);
            let worker = spawn_detached_process(&worker, &[]).expect("spawn detached worker");
            worker
                .wait_until_ready(Duration::from_secs(5))
                .expect("worker readiness handshake");
            fs::write(ready, b"ready").expect("write ready marker");
            let _ = worker.wait();
            return;
        }

        static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "duo-control-watchdog-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        fs::create_dir_all(&root).expect("create test directory");
        let worker = root.join("fake-watchdog");
        let ready = root.join("ready");
        let restored = root.join("restored");
        fs::write(
            &worker,
            "#!/bin/sh\nprintf 'READY\\n'\nsleep 1\nprintf restored > \"$DUO_WATCHDOG_TEST_RESTORED\"\n",
        )
        .expect("write fake watchdog");
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let mut parent = Command::new(std::env::current_exe().expect("test executable path"))
            .args([
                "--exact",
                "display::watchdog::tests::detached_worker_survives_parent_termination",
            ])
            .env("DUO_WATCHDOG_TEST_PARENT", "1")
            .env("DUO_WATCHDOG_TEST_WORKER", &worker)
            .env("DUO_WATCHDOG_TEST_READY", &ready)
            .env("DUO_WATCHDOG_TEST_RESTORED", &restored)
            .spawn()
            .expect("start parent helper process");

        if !wait_for_file(&ready, Duration::from_secs(5)) {
            let _ = parent.kill();
            let _ = parent.wait();
            let _ = fs::remove_dir_all(&root);
            panic!("parent helper did not start the detached worker");
        }
        parent.kill().expect("terminate parent helper process");
        let _ = parent.wait();
        let restored_in_time = wait_for_file(&restored, Duration::from_secs(5));
        let contents = fs::read(&restored).ok();
        fs::remove_dir_all(root).expect("remove test directory");
        assert!(restored_in_time, "detached worker did not finish in time");
        assert_eq!(contents.as_deref(), Some(b"restored".as_slice()));
    }

    #[test]
    fn refuses_worker_that_exits_before_readiness() {
        let root = std::env::temp_dir().join(format!(
            "duo-control-watchdog-no-ready-{}",
            std::process::id()
        ));
        fs::create_dir_all(&root).expect("create test directory");
        let worker_path = root.join("fake-watchdog");
        fs::write(&worker_path, "#!/bin/sh\nexit 0\n").expect("write fake watchdog");
        fs::set_permissions(&worker_path, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let worker = spawn_detached_process(&worker_path, &[]).expect("spawn detached worker");
        let error = worker
            .wait_until_ready(Duration::from_secs(5))
            .expect_err("worker without readiness signal must be rejected");
        let _ = worker.wait();

        assert_eq!(error.kind(), std::io::ErrorKind::UnexpectedEof);
        fs::remove_dir_all(root).expect("remove test directory");
    }
}
