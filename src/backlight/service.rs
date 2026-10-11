use super::{BrightnessError, BrightnessLevel, BrightnessRange};

/// A requested native level and the value observed after the backend write.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WriteOutcome {
    /// The native level requested from the backend.
    pub requested: u32,
    /// The native level read back after the write.
    pub observed: u32,
}

/// A device-specific read and authorized-write contract for native brightness levels.
///
/// A production implementation must enforce device identity, authorization, bounds,
/// and trigger policy at its own write boundary. This trait does not grant access.
pub trait BacklightBackend {
    /// Backend-specific read or write failure.
    type Error;

    /// Read the current native level as reported by the selected device.
    fn read_level(&mut self) -> Result<u32, Self::Error>;

    /// Request a validated native level and return its post-write readback.
    fn write_level(&mut self, level: BrightnessLevel) -> Result<WriteOutcome, Self::Error>;
}

/// A failure to validate observed state or access the selected backend.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ServiceError<E> {
    /// The backend reported a level outside the device's range.
    InvalidLevel(BrightnessError),
    /// Reading or writing the selected backend failed.
    Backend(E),
    /// The backend did not report the requested value as observed after writing.
    VerificationMismatch {
        /// The level the service requested.
        expected: u32,
        /// The level the backend says it requested.
        requested: u32,
        /// The level the backend read back.
        observed: u32,
    },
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

    /// Request an exact native brightness level and return its verified readback.
    pub fn set(&mut self, value: u32) -> Result<WriteOutcome, ServiceError<B::Error>> {
        let target = self
            .range
            .validate(value)
            .map_err(ServiceError::InvalidLevel)?;
        self.write_target(target)
    }

    /// Request on and return the verified requested and observed native levels.
    pub fn on(&mut self) -> Result<WriteOutcome, ServiceError<B::Error>> {
        let observed = self.backend.read_level().map_err(ServiceError::Backend)?;
        let target = self
            .range
            .target_for_on(observed)
            .map_err(ServiceError::InvalidLevel)?;
        if target.value() == observed {
            return Ok(WriteOutcome {
                requested: target.value(),
                observed,
            });
        }
        self.write_target(target)
    }

    /// Request off and return the verified requested and observed native levels.
    pub fn off(&mut self) -> Result<WriteOutcome, ServiceError<B::Error>> {
        let observed = self.backend.read_level().map_err(ServiceError::Backend)?;
        self.range
            .validate(observed)
            .map_err(ServiceError::InvalidLevel)?;
        let target = self.range.target_for_off();
        if observed == 0 {
            return Ok(WriteOutcome {
                requested: target.value(),
                observed,
            });
        }
        self.write_target(target)
    }

    fn write_target(
        &mut self,
        target: BrightnessLevel,
    ) -> Result<WriteOutcome, ServiceError<B::Error>> {
        let outcome = self
            .backend
            .write_level(target)
            .map_err(ServiceError::Backend)?;
        if outcome.requested != target.value() || outcome.observed != target.value() {
            return Err(ServiceError::VerificationMismatch {
                expected: target.value(),
                requested: outcome.requested,
                observed: outcome.observed,
            });
        }
        Ok(outcome)
    }

    /// Return the selected backend, for example to inspect a test fake.
    pub fn into_backend(self) -> B {
        self.backend
    }
}
