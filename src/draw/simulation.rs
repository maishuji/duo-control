//! Offline DRAW contract. No device input, operating-system events or driver control.
use super::{Canvas, CanvasError, PadBounds};

mod frames;
use frames::{Frames, Sample};

/// Mutually exclusive simulated states. Recovery is never a user-selectable mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Pointer,
    Numeric,
    Draw,
    Recovering,
}

/// Synthetic subset of Linux Type-B events. Tracking(-1) means lift.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Event {
    Slot(u8),
    Tracking(i32),
    X(i32),
    Y(i32),
    Report,
    Dropped,
}

/// What prevented an operation. Input faults also put the session in recovery.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    Busy,
    NotExclusive,
    RecoveryRequired,
    NotDrawing,
    InvalidFrame,
    LostStream,
    Ink(CanvasError),
}

/// Simulated owner observations, not authorization or evidence of hardware state.
#[derive(Clone, Copy, Default)]
pub struct Snapshot {
    pub all_up: bool,
    pub keys_released: bool,
    /// No pending gesture or incomplete frame at the owner.
    pub idle: bool,
    /// The owner confirms that normal pointer and numeric processing is suppressed.
    pub suppressed: bool,
    /// Selected Type-B slot, even when no finger is down.
    pub slot: u8,
}

/// Coordinates the simulated mode, frame decoder and bounded stroke storage.
pub struct Session {
    canvas: Canvas,
    mode: Mode,
    frames: Frames,
    slots: u8,
}

impl Session {
    /// Start in Pointer with synthetic geometry and a nonzero slot count.
    pub fn new(bounds: PadBounds, slots: u8) -> Result<Self, Refusal> {
        if slots == 0 {
            return Err(Refusal::InvalidFrame);
        }
        Ok(Self {
            canvas: Canvas::new(bounds).map_err(Refusal::Ink)?,
            mode: Mode::Pointer,
            frames: Frames::default(),
            slots,
        })
    }

    /// Current simulated state, including unresolved recovery.
    pub fn mode(&self) -> Mode {
        self.mode
    }

    /// Read-only rendering view. The frame decoder owns the active stroke.
    pub fn canvas(&self) -> &Canvas {
        &self.canvas
    }

    /// Change mode only at a clean boundary. Use `interrupt` for immediate exit.
    pub fn enter(&mut self, mode: Mode, snapshot: Snapshot) -> Result<(), Refusal> {
        if self.mode == Mode::Recovering || mode == Mode::Recovering {
            return Err(Refusal::RecoveryRequired);
        }
        if self.frames.busy() {
            return Err(Refusal::Busy);
        }
        self.transition(mode, snapshot)
    }

    fn transition(&mut self, mode: Mode, snapshot: Snapshot) -> Result<(), Refusal> {
        if snapshot.slot >= self.slots {
            return Err(Refusal::InvalidFrame);
        }
        if !snapshot.all_up || !snapshot.keys_released || !snapshot.idle {
            return Err(Refusal::Busy);
        }
        if snapshot.suppressed != (mode == Mode::Draw) {
            return Err(Refusal::NotExclusive);
        }
        self.frames = Frames::at(snapshot.slot);
        self.mode = mode;
        Ok(())
    }

    /// Consume one synthetic event. Only reports can publish or complete ink.
    pub fn feed(&mut self, event: Event) -> Result<(), Refusal> {
        match self.mode {
            Mode::Recovering => return Err(Refusal::RecoveryRequired),
            Mode::Pointer | Mode::Numeric => return Err(Refusal::NotDrawing),
            Mode::Draw => {}
        }
        let result = self
            .frames
            .push(event, self.slots, self.canvas.bounds)
            .and_then(|sample| {
                if let Some(Sample {
                    id,
                    x,
                    y,
                    changed,
                    lift,
                }) = sample
                {
                    if self.canvas.active().is_none() {
                        self.canvas.start(id, x, y).map_err(Refusal::Ink)?;
                    } else if changed {
                        self.canvas.move_to(id, x, y).map_err(Refusal::Ink)?;
                    }
                    if lift {
                        self.canvas.end(id).map_err(Refusal::Ink)?;
                    }
                }
                Ok(())
            });
        if result.is_err() {
            self.interrupt();
        }
        result
    }

    /// Cancel incomplete ink immediately on Escape, focus loss or disconnection.
    pub fn interrupt(&mut self) {
        if self.mode == Mode::Draw {
            self.canvas.interrupt();
            self.frames = Frames::default();
            self.mode = Mode::Recovering;
        }
    }

    /// Simulate a fresh owner acknowledgement after stream drainage and pointer restoration.
    pub fn restore(&mut self, snapshot: Snapshot, drained: bool) -> Result<(), Refusal> {
        if self.mode != Mode::Recovering || !drained {
            return Err(Refusal::RecoveryRequired);
        }
        self.transition(Mode::Pointer, snapshot)
    }

    /// Start another character between contacts without leaving Draw.
    pub fn next_character(&mut self) -> Result<bool, Refusal> {
        if self.mode != Mode::Draw {
            return Err(Refusal::NotDrawing);
        }
        if self.frames.busy() {
            return Err(Refusal::Busy);
        }
        self.canvas.next_character().map_err(Refusal::Ink)
    }

    /// Undo one completed stroke, or restore the previous character, between contacts.
    pub fn undo(&mut self) -> Result<bool, Refusal> {
        if self.frames.busy() {
            return Err(Refusal::Busy);
        }
        self.canvas.undo().map_err(Refusal::Ink)
    }

    /// Clear completed ink after the caller has confirmed the action.
    pub fn clear_confirmed(&mut self) -> Result<(), Refusal> {
        if self.frames.busy() {
            return Err(Refusal::Busy);
        }
        self.canvas.clear();
        Ok(())
    }
}

#[cfg(test)]
mod tests;
