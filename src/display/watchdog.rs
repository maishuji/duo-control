use super::{DisplayOutput, DisplayRestorePoint, plan_display_disable, run_kscreen_program};
use std::ffi::OsString;
use std::io::{self, BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::Duration;

/// A detached process and its one-shot readiness handshake.
pub struct DetachedProcess {
    child: Child,
    readiness: Receiver<io::Result<String>>,
    cancel_on_drop: bool,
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

    /// Keep the worker alive if the parent operation returns an error.
    ///
    /// Call this immediately before an external display mutation begins. The
    /// mutation result may be uncertain, so the restore worker must remain
    /// available to inspect the layout and recover it if safe.
    pub fn preserve_on_drop(&mut self) {
        self.cancel_on_drop = false;
    }

    /// Wait for the detached worker to exit. Normally a caller should not need this.
    pub fn wait(mut self) -> io::Result<ExitStatus> {
        self.cancel_on_drop = false;
        self.child.wait()
    }
}

impl Drop for DetachedProcess {
    fn drop(&mut self) {
        if self.cancel_on_drop {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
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
        .arg("--wait")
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
    Ok(DetachedProcess {
        child,
        readiness,
        cancel_on_drop: true,
    })
}

/// Temporarily disable an output only after its detached restore worker is ready.
///
/// This experimental operation requires `experimental_display_write` to be
/// explicitly true. The caller must retain or allow the returned detached
/// worker to outlive the operation; it restores the output after `delay` unless
/// the output is already enabled. This function does not imply that a display
/// change has been tested on real hardware.
pub fn temporarily_disable_output(
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    watchdog_program: &Path,
    experimental_display_write: bool,
) -> io::Result<DetachedProcess> {
    if !experimental_display_write {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "experimental display writes require explicit opt-in",
        ));
    }
    temporarily_disable_output_using(
        Path::new("kscreen-doctor"),
        watchdog_program,
        restore_point,
        delay,
    )
}

fn temporarily_disable_output_using(
    kscreen_program: &Path,
    watchdog_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
) -> io::Result<DetachedProcess> {
    if delay < Duration::from_millis(1) || delay > Duration::from_secs(60) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "watchdog delay must be between 1 ms and 60 seconds",
        ));
    }
    validate_kscreen_token(&restore_point.name)?;
    validate_kscreen_token(&restore_point.mode_id)?;
    let outputs = super::inventory_displays_using(kscreen_program)?;
    let planned = plan_display_disable(&outputs, &restore_point.name).map_err(|error| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("unsafe display disable: {error:?}"),
        )
    })?;
    if planned != *restore_point {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "restore point does not match the current KScreen layout",
        ));
    }

    let delay_ms = u64::try_from(delay.as_millis())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "watchdog delay is too large"))?;
    let arguments = [
        OsString::from("--experimental-display-write"),
        OsString::from("--output"),
        OsString::from(&restore_point.name),
        OsString::from("--mode-id"),
        OsString::from(&restore_point.mode_id),
        OsString::from("--x"),
        OsString::from(restore_point.position.x.to_string()),
        OsString::from("--y"),
        OsString::from(restore_point.position.y.to_string()),
        OsString::from("--after-ms"),
        OsString::from(delay_ms.to_string()),
    ];
    let mut watchdog = spawn_detached_process(watchdog_program, &arguments)?;
    watchdog.wait_until_ready(Duration::from_secs(5))?;

    let current_outputs = super::inventory_displays_using(kscreen_program)?;
    let current_plan =
        plan_display_disable(&current_outputs, &restore_point.name).map_err(|error| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                format!("display changed before disable: {error:?}"),
            )
        })?;
    if current_plan != *restore_point {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "display layout changed after watchdog readiness; refusing disable",
        ));
    }

    watchdog.preserve_on_drop();
    let argument = OsString::from(format!("output.{}.disable", restore_point.name));
    let result = run_kscreen_program(kscreen_program, &[argument], Duration::from_secs(5))?;
    if !result.status.success() {
        return Err(io::Error::other(format!(
            "kscreen-doctor disable failed with {}: {}",
            result.status,
            String::from_utf8_lossy(&result.stderr).trim()
        )));
    }
    let disabled_outputs = super::inventory_displays_using(kscreen_program)?;
    let disabled = unique_output(&disabled_outputs, &restore_point.name)?;
    if !disabled.connected || disabled.enabled {
        return Err(io::Error::other(
            "KScreen disable did not leave the target output connected and disabled",
        ));
    }
    Ok(watchdog)
}

/// Run the independent restore worker after verifying the saved layout.
///
/// The worker writes `READY` only after a fresh KScreen query confirms that the
/// restore point is current and safe. After `delay`, it restores the output only
/// if it remains connected, disabled, and at the saved mode and position.
pub fn run_restore_watchdog(
    restore_point: &DisplayRestorePoint,
    delay: Duration,
) -> io::Result<()> {
    let stdout = io::stdout();
    run_restore_watchdog_using(
        Path::new("kscreen-doctor"),
        restore_point,
        delay,
        &mut stdout.lock(),
    )
}

fn run_restore_watchdog_using(
    kscreen_program: &Path,
    restore_point: &DisplayRestorePoint,
    delay: Duration,
    ready_writer: &mut impl Write,
) -> io::Result<()> {
    if delay.is_zero() || delay > Duration::from_secs(60) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "watchdog delay must be between 1 ms and 60 seconds",
        ));
    }
    validate_kscreen_token(&restore_point.name)?;
    validate_kscreen_token(&restore_point.mode_id)?;

    let initial_outputs = super::inventory_displays_using(kscreen_program)?;
    let planned = plan_display_disable(&initial_outputs, &restore_point.name).map_err(|error| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            format!("unsafe restore point: {error:?}"),
        )
    })?;
    if planned != *restore_point {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "restore point does not match the current KScreen layout",
        ));
    }

    ready_writer.write_all(b"READY\n")?;
    ready_writer.flush()?;
    wait_until_output_is_disabled(
        kscreen_program,
        &initial_outputs,
        restore_point,
        Duration::from_secs(10),
    )?;
    thread::sleep(delay);
    restore_output_if_disabled(kscreen_program, &initial_outputs, restore_point)
}

fn wait_until_output_is_disabled(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
    timeout: Duration,
) -> io::Result<()> {
    let deadline = std::time::Instant::now() + timeout;
    loop {
        let outputs = super::inventory_displays_using(kscreen_program)?;
        verify_other_outputs_unchanged(initial_outputs, &outputs, &restore_point.name)?;
        let output = unique_output(&outputs, &restore_point.name)?;
        if !output.connected {
            return Err(io::Error::new(
                io::ErrorKind::NotConnected,
                "saved display output disconnected before disable was observed",
            ));
        }
        if !output.enabled {
            validate_disabled_output_snapshot(output, restore_point)?;
            return Ok(());
        }
        if std::time::Instant::now() >= deadline {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "watchdog did not observe the target output being disabled",
            ));
        }
        thread::sleep(Duration::from_millis(50));
    }
}

fn restore_output_if_disabled(
    kscreen_program: &Path,
    initial_outputs: &[DisplayOutput],
    restore_point: &DisplayRestorePoint,
) -> io::Result<()> {
    let outputs = super::inventory_displays_using(kscreen_program)?;
    let output = unique_output(&outputs, &restore_point.name)?;
    if !output.connected {
        return Err(io::Error::new(
            io::ErrorKind::NotConnected,
            "saved display output is no longer connected",
        ));
    }
    if output.enabled {
        return Ok(());
    }
    verify_other_outputs_unchanged(initial_outputs, &outputs, &restore_point.name)?;
    validate_disabled_output_snapshot(output, restore_point)?;

    let output_prefix = format!("output.{}", restore_point.name);
    let arguments = [
        OsString::from(format!("{output_prefix}.mode.{}", restore_point.mode_id)),
        OsString::from(format!(
            "{output_prefix}.position.{},{}",
            restore_point.position.x, restore_point.position.y
        )),
        OsString::from(format!("{output_prefix}.enable")),
    ];
    let result = run_kscreen_program(kscreen_program, &arguments, Duration::from_secs(5))?;
    if !result.status.success() {
        return Err(io::Error::other(format!(
            "kscreen-doctor restore failed with {}: {}",
            result.status,
            String::from_utf8_lossy(&result.stderr).trim()
        )));
    }

    let restored_outputs = super::inventory_displays_using(kscreen_program)?;
    let restored = unique_output(&restored_outputs, &restore_point.name)?;
    if !restored.connected
        || !restored.enabled
        || restored.current_mode.as_ref().map(|mode| mode.id.as_str())
            != Some(restore_point.mode_id.as_str())
        || restored.position != restore_point.position
    {
        return Err(io::Error::other(
            "KScreen restore did not match the saved mode and position",
        ));
    }
    Ok(())
}

fn validate_disabled_output_snapshot(
    output: &DisplayOutput,
    restore_point: &DisplayRestorePoint,
) -> io::Result<()> {
    // KScreen clears the selected mode and resets the position for this disabled output.
    let mode_matches = output
        .current_mode
        .as_ref()
        .map(|mode| mode.id == restore_point.mode_id)
        .unwrap_or(true);
    let position_matches = output.position == restore_point.position
        || output.position == (super::DisplayPosition { x: 0, y: 0 });
    if mode_matches && position_matches {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "disabled output changed mode or position; refusing stale restore",
        ))
    }
}

fn verify_other_outputs_unchanged(
    initial_outputs: &[DisplayOutput],
    current_outputs: &[DisplayOutput],
    target_name: &str,
) -> io::Result<()> {
    let initial_others = initial_outputs
        .iter()
        .filter(|output| output.name != target_name)
        .collect::<Vec<_>>();
    let current_others = current_outputs
        .iter()
        .filter(|output| output.name != target_name)
        .collect::<Vec<_>>();
    if initial_others.len() != current_others.len() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "display inventory changed while the target was disabled",
        ));
    }
    for initial in initial_others {
        if unique_output(current_outputs, &initial.name)? != initial {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "another display changed while the target was disabled",
            ));
        }
    }
    Ok(())
}

fn unique_output<'a>(outputs: &'a [DisplayOutput], name: &str) -> io::Result<&'a DisplayOutput> {
    let mut matches = outputs.iter().filter(|output| output.name == name);
    let output = matches.next().ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::NotFound,
            "saved display output was not found",
        )
    })?;
    if matches.next().is_some() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "saved display output name is ambiguous",
        ));
    }
    Ok(output)
}

fn validate_kscreen_token(token: &str) -> io::Result<()> {
    if !token.is_empty()
        && token
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
    {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "connector and mode IDs must contain only ASCII letters, digits, underscore, and hyphen",
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::{
        run_restore_watchdog_using, spawn_detached_process, temporarily_disable_output_using,
        wait_until_output_is_disabled,
    };
    use crate::display::{DisplayPosition, DisplayRestorePoint};
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::path::Path;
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
    fn detached_process_owns_worker_pid_and_drop_terminates_worker() {
        let root = test_root("owned-worker-drop");
        fs::create_dir_all(&root).expect("create test directory");
        let worker_path = root.join("fake-watchdog");
        let pid_path = root.join("worker-pid");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        fs::write(
            &worker_path,
            format!(
                "#!/bin/sh\nprintf '%s\\n' \"$$\" > {}\nprintf 'READY\\n'\nexec sleep 30\n",
                quote(&pid_path)
            ),
        )
        .expect("write fake watchdog");
        fs::set_permissions(&worker_path, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let worker = spawn_detached_process(&worker_path, &[]).expect("spawn detached worker");
        let owned_pid = worker.child.id();
        worker
            .wait_until_ready(Duration::from_secs(5))
            .expect("worker readiness handshake");
        let reported_pid = fs::read_to_string(&pid_path)
            .expect("read worker PID")
            .trim()
            .parse::<u32>()
            .expect("parse worker PID");
        let process_path = std::path::PathBuf::from(format!("/proc/{owned_pid}"));

        drop(worker);

        assert_eq!(reported_pid, owned_pid);
        assert!(
            !process_path.exists(),
            "dropping DetachedProcess must terminate the owned worker"
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    fn test_root(label: &str) -> std::path::PathBuf {
        static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let timestamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        std::env::temp_dir().join(format!(
            "duo-control-watchdog-{label}-{}-{timestamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ))
    }

    const ENABLED_LAYOUT: &str = r#"{"outputs":[{"name":"eDP","connected":true,"enabled":true,"priority":1,"currentModeId":"90","modes":[{"id":"90","size":{"width":3840,"height":2400},"refreshRate":120.0}],"pos":{"x":0,"y":0}},{"name":"DisplayPort-0","connected":true,"enabled":true,"priority":2,"currentModeId":"103","modes":[{"id":"103","size":{"width":3840,"height":1100},"refreshRate":60.0}],"pos":{"x":0,"y":2400}}]}"#;
    const DISABLED_LAYOUT: &str = r#"{"outputs":[{"name":"eDP","connected":true,"enabled":true,"priority":1,"currentModeId":"90","modes":[{"id":"90","size":{"width":3840,"height":2400},"refreshRate":120.0}],"pos":{"x":0,"y":0}},{"name":"DisplayPort-0","connected":true,"enabled":false,"priority":0,"currentModeId":"","modes":[],"pos":{"x":0,"y":0}}]}"#;

    fn fake_kscreen_helper(root: &std::path::Path, restore: &str) -> std::path::PathBuf {
        let state = root.join("state.json");
        let preflight = root.join("preflight.json");

        let count = root.join("query-count");
        let helper = root.join("kscreen-doctor");
        fs::write(&preflight, ENABLED_LAYOUT).expect("write preflight layout");

        fs::write(&state, ENABLED_LAYOUT).expect("write initial state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  if [ ! -f {count} ]; then\n    printf 1 > {count}\n    cat {preflight}\n  else\n    cat {state}\n  fi\n  exit 0\nfi\n{restore}\n",
            count = quote(&count),
            preflight = quote(&preflight),
            state = quote(&state),
            restore = restore.replace("{state}", &quote(&state)),
        );
        fs::write(&helper, script).expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");

        helper
    }

    #[test]
    fn waits_for_a_ready_restore_worker_before_disabling_the_output() {
        let root = test_root("parent-orchestration");
        fs::create_dir_all(&root).expect("create test directory");
        let kscreen = root.join("kscreen-doctor");
        let worker = root.join("fake-watchdog");

        let state = root.join("state.json");
        let disabled_layout = root.join("disabled-layout.json");
        let ready = root.join("worker-ready");
        let disabled = root.join("disable-called");

        fs::write(&state, ENABLED_LAYOUT).expect("write initial state");
        fs::write(&disabled_layout, DISABLED_LAYOUT).expect("write disabled state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let helper_script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then cat {state}; exit 0; fi\nif [ -f {ready} ]; then cp {disabled_layout} {state}; printf disabled > {disabled}; exit 0; fi\necho watchdog was not ready >&2\nexit 64\n",
            state = quote(&state),
            disabled_layout = quote(&disabled_layout),
            ready = quote(&ready),
            disabled = quote(&disabled),
        );
        fs::write(&kscreen, helper_script).expect("write fake KScreen helper");
        fs::set_permissions(&kscreen, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        let worker_script = format!(
            "#!/bin/sh\nprintf ready > {}\nprintf 'READY\\n'\nsleep 0.1\n",
            quote(&ready)
        );
        fs::write(&worker, worker_script).expect("write fake watchdog worker");
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };

        let worker_process = temporarily_disable_output_using(
            &kscreen,
            &worker,
            &restore_point,
            Duration::from_secs(1),
        )
        .expect("parent should disable only after worker readiness");
        let _ = worker_process.wait().expect("wait for fake worker");

        assert_eq!(
            fs::read(&disabled).expect("read disable marker"),
            b"disabled"
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn cancels_worker_when_post_readiness_inventory_mismatches_before_disable() {
        let root = test_root("pre-disable-mismatch-cancellation");
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let changed = root.join("changed.json");
        let first_query = root.join("first-query");
        let disable_called = root.join("disable-called");
        let survived = root.join("worker-survived");
        let helper = root.join("kscreen-doctor");
        let worker = root.join("fake-watchdog");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));

        fs::write(&state, ENABLED_LAYOUT).expect("write initial layout");
        fs::write(&changed, ENABLED_LAYOUT.replace("\"y\":2400", "\"y\":2401"))
            .expect("write changed layout");
        fs::write(
            &helper,
            format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  if [ ! -f {first_query} ]; then\n    touch {first_query}\n    cat {state}\n  else\n    cat {changed}\n  fi\n  exit 0\nfi\nprintf disable-called > {disable_called}\nexit 0\n",
                first_query = quote(&first_query),
                state = quote(&state),
                changed = quote(&changed),
                disable_called = quote(&disable_called),
            ),
        )
        .expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        fs::write(
            &worker,
            format!(
                "#!/bin/sh\nprintf 'READY\\n'\nsleep 1\nprintf survived > {}\n",
                quote(&survived)
            ),
        )
        .expect("write fake watchdog worker");
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let error = match temporarily_disable_output_using(
            &helper,
            &worker,
            &restore_point,
            Duration::from_secs(1),
        ) {
            Ok(worker_process) => {
                drop(worker_process);
                panic!("a changed layout after readiness must refuse disable")
            }
            Err(error) => error,
        };

        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
        assert!(
            error
                .to_string()
                .contains("display layout changed after watchdog readiness")
        );
        assert!(!disable_called.exists(), "disable must not be attempted");
        assert!(
            !wait_for_file(&survived, Duration::from_secs(2)),
            "pre-disable failure must cancel the restore worker"
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn preserves_worker_after_disable_failure_and_restores_fake_state() {
        let root = test_root("disable-failure-preserves-worker");
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let enabled = root.join("enabled.json");
        let disabled = root.join("disabled.json");
        let disable_attempted = root.join("disable-attempted");
        let restored = root.join("restored");
        let helper = root.join("kscreen-doctor");
        let worker = root.join("fake-watchdog");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));

        fs::write(&enabled, ENABLED_LAYOUT).expect("write enabled layout");
        fs::write(&state, ENABLED_LAYOUT).expect("write initial state");
        fs::write(&disabled, DISABLED_LAYOUT).expect("write disabled layout");
        fs::write(
            &helper,
            format!(
                "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  cat {state}\n  exit 0\nfi\nif [ \"$1\" = output.DisplayPort-0.disable ]; then\n  cp {disabled} {state}\n  printf attempted > {disable_attempted}\n  exit 7\nfi\necho unexpected KScreen arguments >&2\nexit 64\n",
                state = quote(&state),
                disabled = quote(&disabled),
                disable_attempted = quote(&disable_attempted),
            ),
        )
        .expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        fs::write(
            &worker,
            format!(
                "#!/bin/sh\nprintf 'READY\\n'\nwhile [ ! -f {} ]; do sleep 0.01; done\ncp {} {}\nprintf restored > {}\n",
                quote(&disable_attempted),
                quote(&enabled),
                quote(&state),
                quote(&restored),
            ),
        )
        .expect("write fake watchdog worker");
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let error = match temporarily_disable_output_using(
            &helper,
            &worker,
            &restore_point,
            Duration::from_secs(1),
        ) {
            Ok(worker_process) => {
                drop(worker_process);
                panic!("a failed disable command must be reported")
            }
            Err(error) => error,
        };

        assert!(error.to_string().contains("kscreen-doctor disable failed"));
        assert!(wait_for_file(&disable_attempted, Duration::from_secs(2)));
        assert!(
            wait_for_file(&restored, Duration::from_secs(5)),
            "worker must remain alive after an uncertain disable failure"
        );
        assert_eq!(
            fs::read(&state).expect("read restored fake state"),
            ENABLED_LAYOUT.as_bytes()
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn parent_termination_after_disable_does_not_cancel_fake_restore() {
        if std::env::var_os("DUO_WATCHDOG_ORCHESTRATION_PARENT").is_some() {
            let get_path = |variable: &str| {
                std::env::var_os(variable)
                    .map(std::path::PathBuf::from)
                    .expect("test path is supplied by the outer process")
            };

            let helper = get_path("DUO_WATCHDOG_ORCHESTRATION_KSCREEN");
            let worker = get_path("DUO_WATCHDOG_ORCHESTRATION_WORKER");
            let parent_ready = get_path("DUO_WATCHDOG_ORCHESTRATION_READY");
            let restore_point = DisplayRestorePoint {
                name: "DisplayPort-0".to_owned(),
                mode_id: "103".to_owned(),
                position: DisplayPosition { x: 0, y: 2400 },
            };
            let worker_process = temporarily_disable_output_using(
                &helper,
                &worker,
                &restore_point,
                Duration::from_secs(2),
            )
            .expect("parent should start the fake timed operation");
            fs::write(parent_ready, b"disabled")
                .expect("write parent readiness after fake disable");
            let _ = worker_process.wait().expect("wait for fake restore worker");

            return;
        }

        let root = test_root("parent-termination");
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let enabled = root.join("enabled.json");
        let disabled = root.join("disabled.json");
        let ready = root.join("worker-ready");
        let parent_ready = root.join("parent-ready");
        let restored = root.join("restored");
        let helper = root.join("kscreen-doctor");
        let worker = root.join("fake-watchdog");
        fs::write(&enabled, ENABLED_LAYOUT).expect("write enabled layout");
        fs::write(&disabled, DISABLED_LAYOUT).expect("write disabled layout");
        fs::write(&state, ENABLED_LAYOUT).expect("write initial state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let helper_script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then cat {}; exit 0; fi\nif [ -f {} ]; then cp {} {}; exit 0; fi\necho watchdog was not ready >&2\nexit 64\n",
            quote(&state),
            quote(&ready),
            quote(&disabled),
            quote(&state),
        );
        fs::write(&helper, helper_script).expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        let worker_script = format!(
            "#!/bin/sh\nprintf ready > {}\nprintf 'READY\\n'\nsleep 1\ncp {} {}\nprintf restored > {}\n",
            quote(&ready),
            quote(&enabled),
            quote(&state),
            quote(&restored),
        );
        fs::write(&worker, worker_script).expect("write fake watchdog worker");
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o755))
            .expect("make fake watchdog executable");

        let mut parent = Command::new(std::env::current_exe().expect("test executable path"))
            .args([
                "--exact",
                "display::watchdog::tests::parent_termination_after_disable_does_not_cancel_fake_restore",
            ])
            .env("DUO_WATCHDOG_ORCHESTRATION_PARENT", "1")

            .env("DUO_WATCHDOG_ORCHESTRATION_KSCREEN", &helper)
            .env("DUO_WATCHDOG_ORCHESTRATION_WORKER", &worker)
            .env("DUO_WATCHDOG_ORCHESTRATION_READY", &parent_ready)
            .spawn()
            .expect("start orchestration parent process");
        if !wait_for_file(&parent_ready, Duration::from_secs(5)) {
            let _ = parent.kill();
            let _ = parent.wait();
            let _ = fs::remove_dir_all(&root);
            panic!("parent did not complete the fake disable operation");
        }
        parent.kill().expect("terminate orchestration parent");
        let _ = parent.wait();
        let restore_finished = wait_for_file(&restored, Duration::from_secs(5));
        let final_state = fs::read(&state).ok();
        fs::remove_dir_all(&root).expect("remove test directory");
        assert!(restore_finished, "detached restore worker did not survive");
        assert_eq!(final_state.as_deref(), Some(ENABLED_LAYOUT.as_bytes()));
    }

    #[test]
    fn explicit_opt_in_is_required_before_starting_any_display_helper() {
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let error = match super::temporarily_disable_output(
            &restore_point,
            Duration::from_secs(1),
            Path::new("missing-watchdog"),
            false,
        ) {
            Ok(_) => panic!("operation without explicit opt-in must be rejected"),
            Err(error) => error,
        };

        assert_eq!(error.kind(), std::io::ErrorKind::PermissionDenied);
    }

    #[test]
    fn refuses_stale_restore_and_does_not_write_to_kscreen() {
        let root = test_root("stale");
        fs::create_dir_all(&root).expect("create test directory");
        let stale = DISABLED_LAYOUT.replace("\"x\":0,\"y\":0", "\"x\":1,\"y\":0");
        let helper = fake_kscreen_helper(&root, "echo unexpected restore >&2\nexit 64");
        fs::write(root.join("state.json"), &stale).expect("install stale layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("stale position must be refused");

        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
        assert_eq!(ready, b"READY\n");
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn refuses_to_restore_when_another_output_changes() {
        let root = test_root("changed-non-target");
        fs::create_dir_all(&root).expect("create test directory");
        let changed_layout = DISABLED_LAYOUT.replacen("\"y\":0", "\"y\":1", 1);
        let helper = fake_kscreen_helper(&root, "printf restored > {state}.restore\nexit 0");
        fs::write(root.join("state.json"), changed_layout).expect("install changed layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("a changed non-target output must refuse restoration");

        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
        assert!(error.to_string().contains("another display changed"));
        assert_eq!(ready, b"READY\n");
        assert!(!root.join("state.json.restore").exists());
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn refuses_to_continue_when_target_disconnects_before_disable() {
        let root = test_root("disconnected-target");
        fs::create_dir_all(&root).expect("create test directory");
        let disconnected_layout = DISABLED_LAYOUT.replacen(
            "\"connected\":true,\"enabled\":false",
            "\"connected\":false,\"enabled\":false",
            1,
        );
        let helper = fake_kscreen_helper(&root, "printf restored > {state}.restore\nexit 0");
        fs::write(root.join("state.json"), disconnected_layout)
            .expect("install disconnected layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("a disconnected target must stop the watchdog");

        assert_eq!(error.kind(), std::io::ErrorKind::NotConnected);
        assert!(
            error
                .to_string()
                .contains("disconnected before disable was observed")
        );
        assert_eq!(ready, b"READY\n");
        assert!(!root.join("state.json.restore").exists());
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn times_out_when_target_never_becomes_disabled() {
        let root = test_root("disable-timeout");
        fs::create_dir_all(&root).expect("create test directory");
        let helper = fake_kscreen_helper(&root, "printf restored > {state}.restore\nexit 0");
        let initial_outputs = super::super::inventory_displays_using(&helper)
            .expect("read initial fake display layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };

        let error = wait_until_output_is_disabled(
            &helper,
            &initial_outputs,
            &restore_point,
            Duration::from_millis(60),
        )
        .expect_err("an always-enabled target must time out");

        assert_eq!(error.kind(), std::io::ErrorKind::TimedOut);
        assert!(
            error
                .to_string()
                .contains("did not observe the target output being disabled")
        );
        assert!(!root.join("state.json.restore").exists());
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn refuses_an_initial_restore_point_that_does_not_match_layout() {
        let root = test_root("initial-restore-point-mismatch");
        fs::create_dir_all(&root).expect("create test directory");
        let helper = fake_kscreen_helper(&root, "printf restored > {state}.restore\nexit 0");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "999".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("an initial restore-point mismatch must be refused");

        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
        assert!(
            error
                .to_string()
                .contains("restore point does not match the current KScreen layout")
        );
        assert!(ready.is_empty());
        assert!(!root.join("state.json.restore").exists());
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn does_not_write_when_the_output_was_already_restored() {
        let root = test_root("already-restored");
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let enabled = root.join("enabled.json");
        let disabled = root.join("disabled.json");
        let first_query = root.join("first-query");
        let second_query = root.join("second-query");
        let helper = root.join("kscreen-doctor");
        fs::write(&enabled, ENABLED_LAYOUT).expect("write enabled layout");
        fs::write(&disabled, DISABLED_LAYOUT).expect("write disabled layout");
        fs::write(&state, DISABLED_LAYOUT).expect("write initial state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  if [ ! -f {first_query} ]; then touch {first_query}; cat {enabled}; exit 0; fi\n  if [ ! -f {second_query} ]; then touch {second_query}; cat {state}; cp {enabled} {state}; exit 0; fi\n  cat {state}; exit 0\nfi\necho unexpected restore command >&2\nexit 64\n",
            first_query = quote(&first_query),
            second_query = quote(&second_query),
            enabled = quote(&enabled),
            state = quote(&state),
        );
        fs::write(&helper, script).expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect("already-restored output is a safe no-op");

        assert_eq!(ready, b"READY\n");
        assert_eq!(
            fs::read(&state).expect("read re-enabled state"),
            ENABLED_LAYOUT.as_bytes()
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn reports_a_failed_restore_command() {
        let root = test_root("restore-command-failure");
        fs::create_dir_all(&root).expect("create test directory");
        let helper = fake_kscreen_helper(&root, "printf failed > {state}.log\nexit 7");
        fs::write(root.join("state.json"), DISABLED_LAYOUT).expect("install disabled layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("failed KScreen restore command must be reported");

        assert_eq!(error.kind(), std::io::ErrorKind::Other);
        assert_eq!(
            fs::read(root.join("state.json.log")).expect("read failure marker"),
            b"failed"
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn reports_a_successful_command_that_did_not_restore_the_output() {
        let root = test_root("restore-readback-mismatch");
        fs::create_dir_all(&root).expect("create test directory");
        let helper = fake_kscreen_helper(&root, "exit 0");
        fs::write(root.join("state.json"), DISABLED_LAYOUT).expect("install disabled layout");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        let error = run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(1),
            &mut ready,
        )
        .expect_err("readback mismatch must be reported");

        assert_eq!(error.kind(), std::io::ErrorKind::Other);
        assert!(error.to_string().contains("did not match"));
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn starts_the_restore_delay_only_after_the_output_is_disabled() {
        let root = test_root("waits-for-disable");
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let enabled = root.join("enabled.json");
        let ready = root.join("watchdog-ready");
        let restored = root.join("restored");
        let helper = root.join("kscreen-doctor");
        fs::write(&state, ENABLED_LAYOUT).expect("write initial state");
        fs::write(&enabled, ENABLED_LAYOUT).expect("write restore state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then cat {state}; exit 0; fi\nif [ \"$1\" = output.DisplayPort-0.mode.103 ] && [ \"$2\" = output.DisplayPort-0.position.0,2400 ] && [ \"$3\" = output.DisplayPort-0.enable ]; then cp {enabled} {state}; printf restored > {restored}; exit 0; fi\necho unexpected KScreen arguments >&2\nexit 64\n",
            state = quote(&state),
            enabled = quote(&enabled),
            restored = quote(&restored),
        );
        fs::write(&helper, script).expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");
        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let helper_for_worker = helper.clone();
        let (finished_sender, finished) = std::sync::mpsc::channel();
        let worker = thread::spawn(move || {
            let mut ready_writer = fs::File::create(ready).expect("create readiness output");
            let result = run_restore_watchdog_using(
                &helper_for_worker,
                &restore_point,
                Duration::from_millis(100),
                &mut ready_writer,
            );
            let _ = finished_sender.send(result);
        });

        assert!(wait_for_file(
            &root.join("watchdog-ready"),
            Duration::from_secs(2)
        ));
        thread::sleep(Duration::from_millis(150));
        assert!(
            !restored.exists(),
            "watchdog must not finish its countdown before disable"
        );
        fs::write(&state, DISABLED_LAYOUT).expect("simulate parent disabling the output");
        finished
            .recv_timeout(Duration::from_secs(5))
            .expect("watchdog should finish after the disable and delay")
            .expect("watchdog restores the disabled output");
        worker.join().expect("watchdog thread exits");

        assert!(restored.exists(), "watchdog should restore after the delay");
        assert_eq!(
            fs::read(&state).expect("read restored layout"),
            ENABLED_LAYOUT.as_bytes()
        );
        fs::remove_dir_all(root).expect("remove test directory");
    }

    #[test]
    fn restores_only_a_disabled_output_that_still_matches_its_snapshot() {
        const ENABLED: &str = r#"{"outputs":[{"name":"eDP","connected":true,"enabled":true,"priority":1,"currentModeId":"90","modes":[{"id":"90","size":{"width":3840,"height":2400},"refreshRate":120.0}],"pos":{"x":0,"y":0}},{"name":"DisplayPort-0","connected":true,"enabled":true,"priority":2,"currentModeId":"103","modes":[{"id":"103","size":{"width":3840,"height":1100},"refreshRate":60.0}],"pos":{"x":0,"y":2400}}]}"#;
        const DISABLED: &str = r#"{"outputs":[{"name":"eDP","connected":true,"enabled":true,"priority":1,"currentModeId":"90","modes":[{"id":"90","size":{"width":3840,"height":2400},"refreshRate":120.0}],"pos":{"x":0,"y":0}},{"name":"DisplayPort-0","connected":true,"enabled":false,"priority":0,"currentModeId":"103","modes":[{"id":"103","size":{"width":3840,"height":1100},"refreshRate":60.0}],"pos":{"x":0,"y":2400}}]}"#;
        static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "duo-control-watchdog-restore-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        fs::create_dir_all(&root).expect("create test directory");
        let state = root.join("state.json");
        let disabled = root.join("disabled.json");
        let restored = root.join("restored.json");
        let count = root.join("query-count");
        let log = root.join("restore.log");
        let helper = root.join("kscreen-doctor");
        fs::write(&state, ENABLED).expect("write initial state");
        fs::write(&disabled, DISABLED).expect("write disabled state");
        fs::write(&restored, ENABLED).expect("write restore state");
        let quote =
            |path: &std::path::Path| format!("'{}'", path.to_string_lossy().replace('\'', "'\\''"));
        let script = format!(
            "#!/bin/sh\nif [ \"$1\" = --json ]; then\n  if [ ! -f {count} ]; then\n    printf 1 > {count}\n    cat {state}\n    cp {disabled} {state}\n  else\n    cat {state}\n  fi\n  exit 0\nfi\nif [ \"$#\" -eq 3 ] && [ \"$1\" = output.DisplayPort-0.mode.103 ] && [ \"$2\" = output.DisplayPort-0.position.0,2400 ] && [ \"$3\" = output.DisplayPort-0.enable ]; then\n  cp {restored} {state}\n  printf restored > {log}\n  exit 0\nfi\necho unexpected KScreen arguments >&2\nexit 64\n",
            count = quote(&count),
            state = quote(&state),
            disabled = quote(&disabled),
            restored = quote(&restored),
            log = quote(&log),
        );
        fs::write(&helper, script).expect("write fake KScreen helper");
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755))
            .expect("make fake KScreen helper executable");

        let restore_point = DisplayRestorePoint {
            name: "DisplayPort-0".to_owned(),
            mode_id: "103".to_owned(),
            position: DisplayPosition { x: 0, y: 2400 },
        };
        let mut ready = Vec::new();
        run_restore_watchdog_using(
            &helper,
            &restore_point,
            Duration::from_millis(2),
            &mut ready,
        )
        .expect("fake watchdog restores the disabled output");

        assert_eq!(ready, b"READY\n");
        assert_eq!(fs::read(&log).expect("read restore log"), b"restored");
        assert_eq!(
            fs::read(&state).expect("read final display state"),
            ENABLED.as_bytes()
        );
        fs::remove_dir_all(root).expect("remove test directory");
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
