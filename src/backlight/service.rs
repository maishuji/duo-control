use super::{BrightnessError, BrightnessLevel, BrightnessRange};

/// A device-specific read and authorized-write contract for native brightness levels.
///
/// A production implementation must enforce device identity, authorization, bounds,
/// and trigger policy at its own write boundary. This trait does not grant access.
pub trait BacklightBackend {
    /// Backend-specific read or write failure.
    type Error;

    /// Read the current native level as reported by the selected device.
    fn read_level(&mut self) -> Result<u32, Self::Error>;

    /// Request a validated native level; success alone does not prove visible change.
    fn write_level(&mut self, level: BrightnessLevel) -> Result<(), Self::Error>;
}

/// A failure to validate observed state or access the selected backend.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ServiceError<E> {
    /// The backend reported a level outside the device's range.
    InvalidLevel(BrightnessError),
    /// Reading or writing the selected backend failed.
    Backend(E),
}

/// A validated native brightness observation and the selected device's maximum.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BacklightStatus {
    /// The observed native level; this does not establish visible illumination.
    pub observed: BrightnessLevel,
    /// The device-reported native maximum.
    pub max: u32,
}

/// Applies the on/off contract to one selected backend and its reported range.
pub struct BacklightService<B> {
    range: BrightnessRange,
    backend: B,
}

impl<B: BacklightBackend> BacklightService<B> {
    /// Construct a service for a backend with a usable reported maximum.
    pub fn new(max: u32, backend: B) -> Result<Self, BrightnessError> {
        Ok(Self {
            range: BrightnessRange::new(max)?,
            backend,
        })
    }

    /// Read a validated native status without requesting a write.
    pub fn status(&mut self) -> Result<BacklightStatus, ServiceError<B::Error>> {
        let observed = self.backend.read_level().map_err(ServiceError::Backend)?;
        Ok(BacklightStatus {
            observed: self
                .range
                .validate(observed)
                .map_err(ServiceError::InvalidLevel)?,
            max: self.range.max(),
        })
    }

    /// Request on using the current observed level; does not confirm visible light.
    pub fn on(&mut self) -> Result<(), ServiceError<B::Error>> {
        let observed = self.backend.read_level().map_err(ServiceError::Backend)?;
        let target = self
            .range
            .target_for_on(observed)
            .map_err(ServiceError::InvalidLevel)?;
        if target.value() != observed {
            self.backend
                .write_level(target)
                .map_err(ServiceError::Backend)?;
        }
        Ok(())
    }

    /// Request off after validating the current observed level.
    pub fn off(&mut self) -> Result<(), ServiceError<B::Error>> {
        let observed = self.backend.read_level().map_err(ServiceError::Backend)?;
        self.range
            .validate(observed)
            .map_err(ServiceError::InvalidLevel)?;
        if observed != 0 {
            self.backend
                .write_level(self.range.target_for_off())
                .map_err(ServiceError::Backend)?;
        }
        Ok(())
    }

    /// Return the selected backend, for example to inspect a test fake.
    pub fn into_backend(self) -> B {
        self.backend
    }
}
