use super::{Event::*, *};

const BOUNDS: PadBounds = PadBounds {
    min_x: 0,
    max_x: 100,
    min_y: 0,
    max_y: 50,
};
const READY: Snapshot = Snapshot {
    all_up: true,
    keys_released: true,
    idle: true,
    suppressed: true,
    slot: 0,
};
const POINTER: Snapshot = Snapshot {
    suppressed: false,
    ..READY
};

fn drawing() -> Session {
    let mut pad = Session::new(BOUNDS, 2).unwrap();
    pad.enter(Mode::Draw, READY).unwrap();
    pad
}
fn replay(pad: &mut Session, events: &[Event]) -> Result<(), Refusal> {
    events.iter().try_for_each(|e| pad.feed(*e))
}

#[test]
fn entry_requires_clean_exclusive_snapshot_and_does_not_change_numeric_on_failure() {
    let mut pad = Session::new(BOUNDS, 2).unwrap();
    assert_eq!(pad.mode(), Mode::Pointer);
    assert_eq!(pad.feed(Tracking(1)), Err(Refusal::NotDrawing));
    pad.enter(Mode::Numeric, POINTER).unwrap();
    for invalid in [
        Snapshot::default(),
        Snapshot {
            all_up: false,
            ..READY
        },
        Snapshot {
            keys_released: false,
            ..READY
        },
        Snapshot {
            idle: false,
            ..READY
        },
        Snapshot { slot: 2, ..READY },
        POINTER,
    ] {
        assert!(pad.enter(Mode::Draw, invalid).is_err());
        assert_eq!(pad.mode(), Mode::Numeric);
    }
    pad.enter(Mode::Draw, READY).unwrap();
    pad.feed(Slot(1)).unwrap();
    assert_eq!(pad.enter(Mode::Pointer, POINTER), Err(Refusal::Busy));
    replay(&mut pad, &[Tracking(7), X(1), Y(2), Report]).unwrap();
    assert_eq!(pad.enter(Mode::Numeric, POINTER), Err(Refusal::Busy));
    replay(&mut pad, &[Tracking(-1), Report]).unwrap();
    pad.enter(Mode::Numeric, POINTER).unwrap();
}

#[test]
fn coherent_frames_keep_unchanged_axes_and_separate_strokes_and_dots() {
    let mut pad = drawing();
    replay(&mut pad, &[Slot(1), Tracking(3), Y(25), X(0)]).unwrap();
    assert!(pad.canvas().active().is_none());
    replay(
        &mut pad,
        &[
            Report,
            X(50),
            Y(20),
            Y(25),
            Report,
            Report,
            X(100),
            Report,
            Tracking(-1),
            Report,
        ],
    )
    .unwrap();
    replay(
        &mut pad,
        &[
            Tracking(4),
            X(50),
            Y(0),
            Report,
            Y(50),
            Report,
            Tracking(-1),
            Report,
        ],
    )
    .unwrap();
    replay(
        &mut pad,
        &[Tracking(5), X(10), Y(5), Report, Tracking(-1), Report],
    )
    .unwrap();
    let strokes = pad.canvas().completed();
    assert_eq!(strokes.len(), 3);
    let points = |i: usize| strokes[i].0.iter().map(|p| (p.x, p.y)).collect::<Vec<_>>();
    assert_eq!(points(0), [(0., 0.5), (0.5, 0.5), (1., 0.5)]);
    assert_eq!(points(1), [(0.5, 0.), (0.5, 1.)]);
    assert_eq!(points(2), [(0.1, 0.1)]);
}

#[test]
fn faults_discard_only_unfinished_ink_and_require_fresh_recovery() {
    for fault in [
        &[Dropped][..],
        &[Slot(2)],
        &[Slot(1), Tracking(5)],
        &[Tracking(9)],
        &[X(101), Report],
        &[Slot(1), Tracking(-1)],
        &[Tracking(-1), Tracking(4)],
    ] {
        let mut pad = drawing();
        replay(
            &mut pad,
            &[
                Tracking(2),
                X(0),
                Y(0),
                Report,
                Tracking(-1),
                Report,
                Tracking(3),
                X(20),
                Y(30),
                Report,
            ],
        )
        .unwrap();
        assert!(replay(&mut pad, fault).is_err(), "{fault:?}");
        assert_eq!(pad.mode(), Mode::Recovering);
        assert_eq!(pad.canvas().completed().len(), 1);
        assert!(pad.canvas().active().is_none());
        assert_eq!(pad.feed(Report), Err(Refusal::RecoveryRequired));
        assert!(pad.enter(Mode::Draw, READY).is_err());
        assert!(pad.restore(POINTER, false).is_err());
        assert!(pad.restore(READY, true).is_err());
        assert!(
            pad.restore(
                Snapshot {
                    all_up: false,
                    ..POINTER
                },
                true
            )
            .is_err()
        );
        assert_eq!(pad.mode(), Mode::Recovering);
        pad.restore(POINTER, true).unwrap();
        assert_eq!(pad.mode(), Mode::Pointer);
        assert!(pad.feed(Tracking(1)).is_err());
    }
}

#[test]
fn exit_never_needs_pointer_or_finishes_partial_ink() {
    for events in [
        &[][..],
        &[Tracking(1), X(10)],
        &[Tracking(1), X(10), Y(20), Report],
    ] {
        let mut pad = drawing();
        replay(&mut pad, events).unwrap();
        pad.interrupt();
        pad.interrupt();
        assert_eq!(pad.mode(), Mode::Recovering);
        assert!(pad.canvas().active().is_none());
        assert!(pad.canvas().completed().is_empty());
        pad.restore(POINTER, true).unwrap();
        assert_eq!(pad.mode(), Mode::Pointer);
    }
}

#[test]
fn slot_reuse_cannot_borrow_previous_coordinates() {
    let mut pad = drawing();
    replay(
        &mut pad,
        &[Tracking(2), X(1), Y(2), Report, Tracking(-1), Report],
    )
    .unwrap();
    assert_eq!(
        replay(&mut pad, &[Tracking(2), X(5), Report]),
        Err(Refusal::InvalidFrame)
    );
    assert_eq!(pad.canvas().completed().len(), 1);
}

#[test]
fn editing_waits_for_a_complete_lift_and_keeps_the_last_position() {
    let mut pad = drawing();
    replay(
        &mut pad,
        &[Tracking(1), X(0), Y(0), Report, X(100), Tracking(-1)],
    )
    .unwrap();
    assert_eq!(pad.undo(), Err(Refusal::Busy));
    assert_eq!(pad.clear_confirmed(), Err(Refusal::Busy));
    pad.feed(Report).unwrap();
    assert_eq!(pad.canvas().completed()[0].0.len(), 2);
    replay(&mut pad, &[Tracking(2), X(1), Y(1), Tracking(-1), Report]).unwrap();
    assert_eq!(pad.undo(), Ok(true));
    assert_eq!(pad.canvas().completed().len(), 1);
    pad.clear_confirmed().unwrap();
    assert_eq!(pad.undo(), Ok(false));
}

#[test]
fn a_later_coordinate_cannot_mask_an_invalid_sample() {
    for updates in [[X(101), X(50)], [Y(-1), Y(20)]] {
        let mut pad = drawing();
        replay(
            &mut pad,
            &[
                Tracking(1),
                X(0),
                Y(0),
                Report,
                Tracking(-1),
                Report,
                Tracking(2),
                X(10),
                Y(20),
                Report,
            ],
        )
        .unwrap();
        assert_eq!(
            replay(&mut pad, &updates),
            Err(Refusal::Ink(CanvasError::OutsideBounds))
        );
        assert_eq!(pad.mode(), Mode::Recovering);
        assert!(pad.canvas().active().is_none());
        assert_eq!(pad.canvas().completed().len(), 1);
    }
}

#[test]
fn next_character_keeps_drawing_and_undo_brings_the_last_one_back() {
    let dot = |x| [Tracking(1), X(x), Y(5), Report, Tracking(-1), Report];
    let mut pad = Session::new(BOUNDS, 2).unwrap();
    assert_eq!(pad.next_character(), Err(Refusal::NotDrawing));
    pad.enter(Mode::Draw, READY).unwrap();
    assert_eq!(pad.next_character(), Ok(false));
    replay(&mut pad, &dot(10)).unwrap();
    let first = pad.canvas().completed().to_vec();
    replay(&mut pad, &dot(20)[..4]).unwrap();
    assert_eq!(pad.next_character(), Err(Refusal::Busy));
    assert_eq!(pad.mode(), Mode::Draw);
    replay(&mut pad, &dot(20)[4..]).unwrap();
    assert_eq!(pad.undo(), Ok(true));
    assert_eq!(pad.next_character(), Ok(true));
    // No new entry or contact is needed, and an empty canvas keeps the last one.
    assert_eq!(pad.next_character(), Ok(false));
    assert_eq!(pad.mode(), Mode::Draw);
    assert!(pad.canvas().completed().is_empty());
    assert_eq!(pad.canvas().previous(), first);
    replay(&mut pad, &dot(30)).unwrap();
    assert_eq!(pad.canvas().completed().len(), 1);
    assert_eq!(pad.undo(), Ok(true));
    assert!(pad.canvas().completed().is_empty());
    assert_eq!(pad.undo(), Ok(true));
    assert_eq!(pad.canvas().completed(), first);
    assert!(pad.canvas().previous().is_empty());
    pad.next_character().unwrap();
    pad.clear_confirmed().unwrap();
    assert_eq!(pad.undo(), Ok(false));
}
