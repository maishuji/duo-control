//! Explicit KDE command entry point. Never initialize GTK for a shortcut.
use duo_control::display::screenpad_brightness::{
    MAX_LEVEL, MIN_LEVEL, Step, step_brightness, writer_pending,
};
use std::io::{self, BufRead, Write};
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio, exit};

const FLAG: &str = "--screenpad-brightness";
const WORKER: &str = "duo-control-internal-screenpad-step";
const USAGE: &str = "Usage: duo-control-alpha --screenpad-brightness <up|down>\nChange ScreenPad brightness by 10 native units on X11 (10–235).";

pub(super) fn dispatch() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    if !args.iter().any(|arg| {
        arg.as_encoded_bytes()
            .get(..FLAG.len())
            .is_some_and(|prefix| prefix.eq_ignore_ascii_case(FLAG.as_bytes()))
    }) {
        return;
    }
    let direction = match args.as_slice() {
        [flag, value] if flag == FLAG => value.to_str(),
        _ => None,
    };
    let step = match direction {
        Some("up") => Step::Up,
        Some("down") => Step::Down,
        Some("--help") => {
            println!("{USAGE}");
            exit(0);
        }
        _ => {
            eprintln!("{USAGE}");
            exit(2);
        }
    };
    // The marker selects the reporting channel, never a different write policy.
    if std::env::args_os().next().as_deref() == Some(std::ffi::OsStr::new(WORKER)) {
        let session = std::env::var("XDG_SESSION_TYPE").unwrap_or_default();
        let result = step_brightness(step, &session);
        report(&result, io::stdout().lock());
        while writer_pending() {
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        exit(i32::from(result.is_err()));
    }
    match run_worker(Command::new("/proc/self/exe").arg0(WORKER).args(args)) {
        Ok(level) => {
            println!("{level}");
            exit(0);
        }
        Err(error) => {
            eprintln!("ScreenPad brightness: {error}");
            exit(1);
        }
    }
}

// A lost reader must not panic the worker and release a still-needed lock.
fn report(result: &io::Result<u32>, mut output: impl Write) {
    let _ = match result {
        Ok(level) => writeln!(output, "OK {level}"),
        Err(error) => writeln!(output, "ERR {error}"),
    };
    let _ = output.flush();
}

fn run_worker(command: &mut Command) -> io::Result<u32> {
    let mut child = command
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .stdout(Stdio::piped())
        .spawn()?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("Missing worker pipe"))?;
    let mut line = String::new();
    io::BufReader::new(stdout).read_line(&mut line)?;
    // The one-shot launcher exits immediately on failure. A timed-out worker
    // retains its lock until sudo exits, independently of the launcher.
    if let Some(message) = line.strip_prefix("ERR ") {
        return Err(io::Error::other(message.trim_end().to_owned()));
    }
    if let Some(level) = line
        .trim_end()
        .strip_prefix("OK ")
        .and_then(|v| v.parse::<u32>().ok())
        && (MIN_LEVEL..=MAX_LEVEL).contains(&level)
        && child.wait()?.success()
    {
        return Ok(level);
    }
    Err(io::Error::other(
        "Worker stopped; brightness outcome unknown",
    ))
}

#[test]
fn launcher_only_accepts_a_verified_in_range_success() {
    let run = |response: &str| run_worker(Command::new("/bin/echo").arg(response));
    assert_eq!(run("OK 130").unwrap(), 130);
    for invalid in ["OK 0", "OK 236", "OK 90 91", "ERR timed out", ""] {
        assert!(run(invalid).is_err());
    }
}
