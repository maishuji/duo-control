//! Assemble one contact at a time. Never combine axes from different lifetimes.
use super::{CanvasError, Event, PadBounds, Refusal};

#[derive(Default)]
pub(super) struct Frames {
    slot: u8,
    partial: bool,
    contact: Option<Contact>,
}

struct Contact {
    slot: u8,
    id: i32,
    x: Option<i32>,
    y: Option<i32>,
    published: Option<(i32, i32)>,
    lift: bool,
}

pub(super) struct Sample {
    pub id: i32,
    pub x: i32,
    pub y: i32,
    pub changed: bool,
    pub lift: bool,
}

impl Frames {
    pub(super) fn at(slot: u8) -> Self {
        Self {
            slot,
            ..Self::default()
        }
    }

    pub(super) fn busy(&self) -> bool {
        self.partial || self.contact.is_some()
    }

    pub(super) fn push(
        &mut self,
        event: Event,
        slots: u8,
        bounds: PadBounds,
    ) -> Result<Option<Sample>, Refusal> {
        match event {
            Event::Dropped => return Err(Refusal::LostStream),
            Event::Report => return self.report(),
            Event::Slot(slot) if slot < slots => self.slot = slot,
            Event::Tracking(id) if id >= 0 && self.contact.is_none() => {
                self.contact = Some(Contact {
                    slot: self.slot,
                    id,
                    x: None,
                    y: None,
                    published: None,
                    lift: false,
                });
            }
            Event::Slot(_) => return Err(Refusal::InvalidFrame),
            update => {
                let contact = self
                    .contact
                    .as_mut()
                    .filter(|c| c.slot == self.slot && !c.lift)
                    .ok_or(Refusal::InvalidFrame)?;
                match update {
                    Event::X(x) if (bounds.min_x..=bounds.max_x).contains(&x) => {
                        contact.x = Some(x)
                    }
                    Event::Y(y) if (bounds.min_y..=bounds.max_y).contains(&y) => {
                        contact.y = Some(y)
                    }
                    Event::X(_) | Event::Y(_) => {
                        return Err(Refusal::Ink(CanvasError::OutsideBounds));
                    }
                    Event::Tracking(-1) => contact.lift = true,
                    _ => return Err(Refusal::InvalidFrame),
                }
            }
        }
        self.partial = true;
        Ok(None)
    }

    fn report(&mut self) -> Result<Option<Sample>, Refusal> {
        self.partial = false;
        let Some(contact) = &mut self.contact else {
            return Ok(None);
        };
        let (Some(x), Some(y)) = (contact.x, contact.y) else {
            return Err(Refusal::InvalidFrame);
        };
        let sample = Sample {
            id: contact.id,
            x,
            y,
            changed: contact.published != Some((x, y)),
            lift: contact.lift,
        };
        contact.published = Some((x, y));
        if sample.lift {
            self.contact = None;
        }
        Ok(Some(sample))
    }
}
