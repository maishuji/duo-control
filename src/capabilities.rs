//! Read-only desktop capability vocabulary; no writer is selected by this module.

pub mod observations;

/// A hardware surface with an independent discovery and authorization boundary.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Surface {
    /// Built-in keyboard brightness.
    KeyboardBrightness,
    /// Lower display layout in the desktop session.
    DisplayLayout,
    /// Physical brightness of the lower panel, where one exists.
    ScreenpadBrightness,
    /// Touchpad NumberPad behavior, not ordinary touchpad presence.
    NumberPad,
}

impl Surface {
    const ALL: [Self; 4] = [
        Self::KeyboardBrightness,
        Self::DisplayLayout,
        Self::ScreenpadBrightness,
        Self::NumberPad,
    ];
}

/// Unauthenticated, read-only host and session metadata, not write authorization.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HostEvidence {
    /// Observed DMI manufacturer, if available.
    pub manufacturer: String,
    /// Observed DMI product name, if available.
    pub product: String,
    /// Observed DMI board name, if available.
    pub board: String,
    /// Observed session description, if available.
    pub session: String,
}

/// A candidate's identifier and read-only evidence; neither proves physical identity.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Candidate {
    /// Device or connector identifier as observed, not a stable cross-host ID.
    pub identity: String,
    /// Human-readable observation and its limits.
    pub evidence: String,
}

/// A single read-only discovery result, including failures.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Inventory {
    /// All candidates; none is silently selected when more than one exists.
    Candidates(Vec<Candidate>),
    /// Discovery failed, for example because of missing service or permission.
    Failed(String),
}

/// Why an observation or action is not available.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Reason {
    /// No discovery result was supplied for this surface.
    NotInvestigated,
    /// The observed host is not the recorded exact product.
    ModelUnverified,
    /// No candidate was found.
    Missing,
    /// More than one candidate was found.
    Ambiguous,
    /// Candidate metadata exists, but its association with this surface is unverified.
    IdentityUnverified,
    /// Discovery failed with the given reason.
    InventoryFailed(String),
    /// This read-only contract never selects or authorizes a writer.
    NotValidated,
}

/// Separate observation and write-action availability.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Availability {
    /// Read-only observation is available; never implies a write is safe.
    Available,
    /// Operation is unavailable for the specified reason.
    Unavailable(Reason),
}

/// A snapshot for one surface. Refresh before relying on its evidence.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SurfaceCapability {
    /// The surface described by this snapshot.
    pub surface: Surface,
    /// Candidate evidence retained even when identity is ambiguous or unknown.
    pub candidates: Vec<Candidate>,
    /// Availability of read-only observation.
    pub observation: Availability,
    /// Write availability; always unavailable in this read-only foundation.
    pub action: Availability,
}

/// Read-only capability snapshot covering every surface on one observed host.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CapabilityReport {
    /// Host metadata captured with the inventory, not verified write identity.
    pub host: HostEvidence,
    surfaces: [SurfaceCapability; 4],
}

impl CapabilityReport {
    /// Summarize supplied fake or read-only inventories without selecting any writer.
    ///
    /// Duplicate surface results are treated as ambiguous rather than silently overwritten.
    pub fn new(
        host: HostEvidence,
        inventories: impl IntoIterator<Item = (Surface, Inventory)>,
    ) -> Self {
        let mut surfaces = Surface::ALL.map(|surface| SurfaceCapability {
            surface,
            candidates: Vec::new(),
            observation: Availability::Unavailable(Reason::NotInvestigated),
            action: Availability::Unavailable(Reason::NotValidated),
        });
        for (surface, inventory) in inventories {
            let entry = &mut surfaces[surface.index()];
            if entry.observation != Availability::Unavailable(Reason::NotInvestigated) {
                entry.observation = Availability::Unavailable(Reason::Ambiguous);
                continue;
            }
            match inventory {
                Inventory::Failed(error) => {
                    entry.observation = Availability::Unavailable(Reason::InventoryFailed(error));
                }
                Inventory::Candidates(candidates) => {
                    entry.observation = if candidates.is_empty() {
                        Availability::Unavailable(Reason::Missing)
                    } else if candidates.len() > 1 {
                        Availability::Unavailable(Reason::Ambiguous)
                    } else if host.manufacturer != "ASUSTeK COMPUTER INC."
                        || host.product != "ROG Zephyrus Duo 16 GX650RX_GX650RX"
                        || host.board != "GX650RX"
                    {
                        Availability::Unavailable(Reason::ModelUnverified)
                    } else if surface != Surface::KeyboardBrightness {
                        // An output, touchpad or backlight name alone cannot identify the
                        // physical lower display, NumberPad or ScreenPad on this host.
                        Availability::Unavailable(Reason::IdentityUnverified)
                    } else {
                        Availability::Available
                    };
                    entry.candidates = candidates;
                }
            }
        }
        Self { host, surfaces }
    }

    /// Return the snapshot for a specific surface.
    pub fn get(&self, surface: Surface) -> &SurfaceCapability {
        &self.surfaces[surface.index()]
    }

    /// Return all four surfaces in a stable order.
    pub fn surfaces(&self) -> &[SurfaceCapability; 4] {
        &self.surfaces
    }
}

impl Surface {
    fn index(self) -> usize {
        match self {
            Self::KeyboardBrightness => 0,
            Self::DisplayLayout => 1,
            Self::ScreenpadBrightness => 2,
            Self::NumberPad => 3,
        }
    }
}
