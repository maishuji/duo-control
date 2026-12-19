//! Generation tracking for the core inventory and independent service queries.
#[derive(Clone, Copy)]
pub(super) enum Surface {
    Keyboard,
    Touchpads,
    Display,
}

impl Surface {
    fn bit(self) -> u8 {
        match self {
            Self::Keyboard => 1,
            Self::Touchpads => 2,
            Self::Display => 4,
        }
    }
}

#[derive(Default)]
pub(super) struct FocusRefresh {
    active: bool,
    opened: bool,
}

impl FocusRefresh {
    pub(super) fn changed(&mut self, active: bool, ready: bool, pending_edits: usize) -> bool {
        let returning = active && !self.active && self.opened;
        self.active = active;
        self.opened |= active;
        returning && ready && pending_edits == 0
    }
}

#[derive(Default)]
pub(super) struct RefreshTracker {
    generation: u64,
    pending: u8,
    deferred: bool,
}

impl RefreshTracker {
    pub(super) fn request(&mut self, edits: usize, writing: bool) -> Option<u64> {
        if edits != 0 || writing {
            self.deferred = true;
            return None;
        }
        self.begin()
    }

    pub(super) fn ready_to_resume(&self, edits: usize, writing: bool) -> bool {
        self.deferred && edits == 0 && !writing && !self.busy()
    }

    pub(super) fn begin(&mut self) -> Option<u64> {
        if self.busy() {
            return None;
        }
        self.deferred = false;
        self.generation = self.generation.wrapping_add(1);
        self.pending = Surface::Keyboard.bit() | Surface::Touchpads.bit() | Surface::Display.bit();
        Some(self.generation)
    }

    pub(super) fn receive(&mut self, generation: u64, surface: Surface) -> bool {
        let bit = surface.bit();
        if generation != self.generation || self.pending & bit == 0 {
            return false;
        }
        self.pending &= !bit;
        true
    }

    pub(super) fn busy(&self) -> bool {
        self.pending != 0
    }
}

#[test]
fn refresh_waits_for_edits_and_write_completion_and_coalesces_requests() {
    let mut tracker = RefreshTracker::default();
    assert!(tracker.request(1, false).is_none());
    assert!(tracker.request(2, true).is_none());
    assert!(!tracker.ready_to_resume(1, false));
    assert!(!tracker.ready_to_resume(0, true));
    assert!(tracker.ready_to_resume(0, false));
    assert_eq!(tracker.request(0, false), Some(1));
    for surface in [Surface::Keyboard, Surface::Display, Surface::Touchpads] {
        assert!(tracker.receive(1, surface));
    }
    assert!(!tracker.ready_to_resume(0, false));
}

#[derive(Default)]
pub(super) struct ServiceRefreshTracker {
    generation: u64,
    pending: Option<u64>,
}

impl ServiceRefreshTracker {
    pub(super) fn begin(&mut self) -> Option<u64> {
        if self.pending.is_some() {
            return None;
        }
        self.generation = self.generation.wrapping_add(1);
        self.pending = Some(self.generation);
        self.pending
    }

    pub(super) fn receive(&mut self, generation: u64) -> bool {
        if self.pending != Some(generation) {
            return false;
        }
        self.pending = None;
        true
    }
}
