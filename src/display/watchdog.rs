use std::ffi::OsString;
use std::io;
use std::path::Path;
use std::process::{Child, Command, Stdio};

/// Start a watchdog process in a new session so it can outlive its caller.
///
/// This function only detaches the process; it does not confirm that the worker
/// is ready or capable of restoring a display. A caller must complete a separate
/// readiness handshake before making any display change. It requires util-linux
/// `setsid` and returns an error if that program cannot be started.
pub fn spawn_detached_process(program: &Path, arguments: &[OsString]) -> io::Result<Child> {
    Command::new("setsid")
        .args(["--fork", "--wait"])
        .arg(program)
        .args(arguments)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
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
            let mut worker = spawn_detached_process(&worker, &[]).expect("spawn detached worker");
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
            "#!/bin/sh\nsleep 1\nprintf restored > \"$DUO_WATCHDOG_TEST_RESTORED\"\n",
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
}
