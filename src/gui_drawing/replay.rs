//! Offline fixture transport, not a production IPC protocol.
use super::{ACTIVE, Event, Mode, Session, simulated_session};
use std::{collections::BTreeMap, process::Command};

type Paths = Vec<Vec<(i32, i32)>>;
type Frames = Vec<Vec<(u16, i32)>>;

pub(super) fn fixtures() -> BTreeMap<String, (Paths, Frames)> {
    let output = Command::new("python3")
        .args(["-B", "tests/drawing_replay.py"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .env("PYTHONPATH", env!("CARGO_MANIFEST_DIR"))
        .output()
        .expect("run the synthetic Python listener");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).expect("synthetic paths and owner reports")
}

pub(super) fn feed_report(session: &mut Session, frame: &[(u16, i32)]) -> Result<(), ()> {
    for &(code, value) in frame {
        let event = match code {
            47 => Event::Slot(value.try_into().map_err(|_| ())?),
            57 => Event::Tracking(value),
            53 => Event::X(value),
            54 => Event::Y(value),
            _ => return Err(()),
        };
        session.feed(event).map_err(|_| ())?;
    }
    session.feed(Event::Report).map_err(|_| ())
}

fn feed_reports(session: &mut Session, frames: &[Vec<(u16, i32)>]) {
    for frame in frames {
        feed_report(session, frame).expect("valid owner report");
    }
}

pub(super) fn replay(session: &mut Session, paths: &Paths, frames: &Frames) {
    assert_eq!(
        frames.len(),
        paths.iter().map(|s| s.len() + 1).sum::<usize>()
    );
    feed_reports(session, frames);
    check_paths(session, paths);
}

pub(super) fn check_paths(session: &Session, paths: &Paths) {
    let canvas = session.canvas();
    assert!(canvas.active().is_none());
    assert_eq!(canvas.completed().len(), paths.len());
    for (stroke, path) in canvas.completed().iter().zip(paths) {
        assert_eq!(stroke.0.len(), path.len());
        for (point, &(x, y)) in stroke.0.iter().zip(path) {
            assert_eq!(point.x, f64::from(x) / 1500.);
            assert_eq!(point.y, f64::from(y) / 1000.);
        }
    }
}

#[test]
fn selected_listener_preserves_all_handwriting_points() {
    let fixtures = fixtures();
    for (name, count) in [("十", 2), ("口", 3), ("が", 5), ("永", 5), ("學", 16)] {
        let (paths, frames) = &fixtures[name];
        assert_eq!(paths.len(), count);
        let mut session = simulated_session();
        session.enter(Mode::Draw, ACTIVE).expect("synthetic entry");
        replay(&mut session, paths, frames);
    }
}

#[test]
fn lost_client_does_not_finish_the_last_stroke() {
    let fixtures = fixtures();
    let (_, frames) = &fixtures["十"];
    let mut session = simulated_session();
    session.enter(Mode::Draw, ACTIVE).expect("synthetic entry");
    let (release, before_release) = frames.split_last().expect("final release");
    feed_reports(&mut session, before_release);
    assert!(session.canvas().active().is_some());
    assert_eq!(session.canvas().completed().len(), 1);
    let completed = session.canvas().completed().to_vec();
    session.interrupt();
    assert_eq!(session.mode(), Mode::Recovering);
    assert!(session.canvas().active().is_none());
    assert_eq!(release, &[(57, -1)]);
    assert_eq!(
        session.feed(Event::Tracking(-1)),
        Err(super::Refusal::RecoveryRequired)
    );
    assert_eq!(session.canvas().completed(), completed);
}
