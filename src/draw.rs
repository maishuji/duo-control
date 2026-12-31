//! Offline stroke model. No input device, mode switch, GUI writer or IME access.
pub mod simulation;

/// Selected pad axis bounds supplied by a future authenticated owner.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PadBounds {
    pub min_x: i32,
    pub max_x: i32,
    pub min_y: i32,
    pub max_y: i32,
}

/// A point within the pad, normalized for later rendering in an application window.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CanvasPoint {
    pub x: f64,
    pub y: f64,
}

/// One completed trace. No stroke is stored outside process memory.
#[derive(Debug, Clone, PartialEq)]
pub struct Stroke(pub Vec<CanvasPoint>);

/// Pure offline refusal reason, not a device or owner status.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CanvasError {
    InvalidBounds,
    OutsideBounds,
    ContactBusy,
    InvalidContact,
    WrongContact,
    NoActiveContact,
    CapacityReached,
}

/// An in-memory canvas with a single active contact and bounded trace storage.
#[derive(Debug)]
pub struct Canvas {
    bounds: PadBounds,
    completed: Vec<Stroke>,
    previous: Vec<Stroke>,
    active: Option<(i32, Stroke)>,
}

impl Canvas {
    /// Create an empty canvas only for valid, nonzero axis ranges.
    pub fn new(bounds: PadBounds) -> Result<Self, CanvasError> {
        if bounds.min_x >= bounds.max_x || bounds.min_y >= bounds.max_y {
            return Err(CanvasError::InvalidBounds);
        }
        Ok(Self {
            bounds,
            completed: Vec::new(),
            previous: Vec::new(),
            active: None,
        })
    }

    /// Return completed strokes; an interrupted or unfinished trace is excluded.
    pub fn completed(&self) -> &[Stroke] {
        &self.completed
    }

    /// Return the last character put aside. Only one is kept.
    pub fn previous(&self) -> &[Stroke] {
        &self.previous
    }

    /// Return the current unfinished trace for local display only.
    pub fn active(&self) -> Option<&Stroke> {
        self.active.as_ref().map(|(_, stroke)| stroke)
    }

    /// Start a trace for exactly one explicitly supplied contact identity.
    pub fn start(&mut self, contact: i32, x: i32, y: i32) -> Result<(), CanvasError> {
        if contact < 0 {
            return Err(CanvasError::InvalidContact);
        }
        let point = self.normalize(x, y)?;
        if self.active.is_some() {
            return Err(CanvasError::ContactBusy);
        }
        if self.completed.len() == 256 {
            return Err(CanvasError::CapacityReached);
        }
        self.active = Some((contact, Stroke(vec![point])));
        Ok(())
    }

    /// Append a normalized point only for the active contact.
    pub fn move_to(&mut self, contact: i32, x: i32, y: i32) -> Result<(), CanvasError> {
        let point = self.normalize(x, y)?;
        let (owner, stroke) = self.active.as_mut().ok_or(CanvasError::NoActiveContact)?;
        if *owner != contact {
            return Err(CanvasError::WrongContact);
        }
        if stroke.0.len() == 8192 {
            return Err(CanvasError::CapacityReached);
        }
        stroke.0.push(point);
        Ok(())
    }

    /// Complete a trace only when the same contact reports its end.
    pub fn end(&mut self, contact: i32) -> Result<(), CanvasError> {
        let (owner, _) = self.active.as_ref().ok_or(CanvasError::NoActiveContact)?;
        if *owner != contact {
            return Err(CanvasError::WrongContact);
        }
        if let Some((_, stroke)) = self.active.take() {
            self.completed.push(stroke);
        }
        Ok(())
    }

    /// Discard a potentially incomplete stroke on contact or session loss.
    pub fn interrupt(&mut self) {
        self.active = None;
    }

    /// Put the finished character aside and start an empty one.
    /// An empty canvas changes nothing, so the last character is not lost.
    pub fn next_character(&mut self) -> Result<bool, CanvasError> {
        if self.active.is_some() {
            return Err(CanvasError::ContactBusy);
        }
        if self.completed.is_empty() {
            return Ok(false);
        }
        self.previous = std::mem::take(&mut self.completed);
        Ok(true)
    }

    /// Remove the last completed stroke, not a live trace.
    /// On an empty canvas, bring back the character put aside.
    pub fn undo(&mut self) -> Result<bool, CanvasError> {
        if self.active.is_some() {
            return Err(CanvasError::ContactBusy);
        }
        if self.completed.is_empty() {
            self.completed = std::mem::take(&mut self.previous);
            return Ok(!self.completed.is_empty());
        }
        Ok(self.completed.pop().is_some())
    }

    /// Erase in-memory strokes and abandon any current trace.
    pub fn clear(&mut self) {
        self.active = None;
        self.completed.clear();
        self.previous.clear();
    }

    fn normalize(&self, x: i32, y: i32) -> Result<CanvasPoint, CanvasError> {
        if x < self.bounds.min_x
            || x > self.bounds.max_x
            || y < self.bounds.min_y
            || y > self.bounds.max_y
        {
            return Err(CanvasError::OutsideBounds);
        }
        let width = i64::from(self.bounds.max_x) - i64::from(self.bounds.min_x);
        let height = i64::from(self.bounds.max_y) - i64::from(self.bounds.min_y);
        Ok(CanvasPoint {
            x: (i64::from(x) - i64::from(self.bounds.min_x)) as f64 / width as f64,
            y: (i64::from(y) - i64::from(self.bounds.min_y)) as f64 / height as f64,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn bounds() -> PadBounds {
        PadBounds {
            min_x: 100,
            max_x: 300,
            min_y: 200,
            max_y: 300,
        }
    }

    #[test]
    fn normalizes_corners_and_retains_only_completed_strokes() {
        let mut canvas = Canvas::new(bounds()).expect("valid bounds");
        canvas.start(0, 100, 200).expect("start");
        canvas.move_to(0, 200, 250).expect("move");
        canvas.move_to(0, 300, 300).expect("move");
        assert!(canvas.completed().is_empty());
        canvas.end(0).expect("end");
        assert_eq!(
            canvas.completed()[0].0,
            vec![
                CanvasPoint { x: 0.0, y: 0.0 },
                CanvasPoint { x: 0.5, y: 0.5 },
                CanvasPoint { x: 1.0, y: 1.0 },
            ]
        );
    }

    #[test]
    fn wrong_contact_out_of_bounds_and_interrupt_cannot_publish_stale_trace() {
        let mut canvas = Canvas::new(bounds()).expect("valid bounds");
        assert_eq!(canvas.start(-1, 200, 250), Err(CanvasError::InvalidContact));
        canvas.start(17, 200, 250).expect("start");
        assert_eq!(canvas.move_to(18, 300, 300), Err(CanvasError::WrongContact));
        assert_eq!(
            canvas.move_to(17, 301, 300),
            Err(CanvasError::OutsideBounds)
        );
        assert_eq!(canvas.end(18), Err(CanvasError::WrongContact));
        assert_eq!(canvas.start(20, 200, 250), Err(CanvasError::ContactBusy));
        assert_eq!(canvas.active().expect("still active").0.len(), 1);
        canvas.interrupt();
        assert!(canvas.completed().is_empty());
        assert_eq!(canvas.end(17), Err(CanvasError::NoActiveContact));
        canvas.start(20, 300, 300).expect("fresh contact");
        canvas.end(20).expect("end");
        assert_eq!(canvas.completed().len(), 1);
    }

    #[test]
    fn undo_and_clear_never_persist_or_accept_an_active_trace() {
        let mut canvas = Canvas::new(bounds()).expect("valid bounds");
        assert_eq!(canvas.undo(), Ok(false));
        canvas.start(1, 100, 200).expect("start");
        assert_eq!(canvas.undo(), Err(CanvasError::ContactBusy));
        canvas.end(1).expect("end");
        assert_eq!(canvas.undo(), Ok(true));
        canvas.start(2, 100, 200).expect("start");
        canvas.clear();
        assert!(canvas.active().is_none());
        assert!(canvas.completed().is_empty());
    }

    #[test]
    fn finished_trace_limit_is_bounded_and_undo_releases_capacity() {
        let mut canvas = Canvas::new(bounds()).expect("valid bounds");
        for id in 0..256 {
            canvas.start(id, 100, 200).expect("within stroke budget");
            canvas.end(id).expect("finish");
        }
        assert_eq!(
            canvas.start(256, 100, 200),
            Err(CanvasError::CapacityReached)
        );
        assert_eq!(canvas.completed().len(), 256);
        assert_eq!(canvas.undo(), Ok(true));
        canvas.start(256, 100, 200).expect("capacity released");
    }

    #[test]
    fn refuses_degenerate_geometry_and_bounded_stroke_storage() {
        assert_eq!(
            Canvas::new(PadBounds {
                max_x: 100,
                ..bounds()
            })
            .err(),
            Some(CanvasError::InvalidBounds)
        );
        let mut canvas = Canvas::new(bounds()).expect("valid bounds");
        canvas.start(0, 100, 200).expect("start");
        for _ in 1..8192 {
            canvas.move_to(0, 100, 200).expect("within budget");
        }
        assert_eq!(
            canvas.move_to(0, 100, 200),
            Err(CanvasError::CapacityReached)
        );
        assert_eq!(canvas.active().expect("retained").0.len(), 8192);
    }
}
