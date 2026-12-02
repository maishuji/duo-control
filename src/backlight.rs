#[cfg(feature = "experimental-writes")]
pub mod asusd;
#[cfg(feature = "experimental-writes")]
pub mod service;
pub mod sysfs;

/// A native keyboard brightness range, inclusive from zero to the device maximum.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BrightnessRange {
    max: u32,
}

/// A validated native brightness level.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BrightnessLevel(u32);

/// A validated native brightness observation and the selected device's maximum.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BacklightStatus {
    /// The observed native level; this does not establish visible illumination.
    pub observed: BrightnessLevel,
    /// The device-reported native maximum.
    pub max: u32,
}

/// An invalid keyboard brightness capability or requested level.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BrightnessError {
    /// The device reports no usable nonzero brightness level.
    UnsupportedRange,
    /// The requested native level exceeds the reported maximum.
    OutOfRange { requested: u32, max: u32 },
}

impl BrightnessRange {
    /// Create a range from a device-reported maximum.
    pub fn new(max: u32) -> Result<Self, BrightnessError> {
        if max == 0 {
            return Err(BrightnessError::UnsupportedRange);
        }
        Ok(Self { max })
    }

    /// Return the device-reported native maximum.
    pub fn max(self) -> u32 {
        self.max
    }

    /// Validate a native brightness level for this range.
    pub fn validate(self, requested: u32) -> Result<BrightnessLevel, BrightnessError> {
        if requested > self.max {
            return Err(BrightnessError::OutOfRange {
                requested,
                max: self.max,
            });
        }
        Ok(BrightnessLevel(requested))
    }

    /// Keep a nonzero observed level, or use the device maximum when off.
    ///
    /// This only calculates a target; it does not access hardware.
    pub fn target_for_on(self, observed: u32) -> Result<BrightnessLevel, BrightnessError> {
        let current = self.validate(observed)?;
        if observed == 0 {
            Ok(BrightnessLevel(self.max))
        } else {
            Ok(current)
        }
    }

    /// Calculate the off target without accessing hardware.
    pub fn target_for_off(self) -> BrightnessLevel {
        BrightnessLevel(0)
    }
}

impl BrightnessLevel {
    /// Return the validated native level.
    pub fn value(self) -> u32 {
        self.0
    }
}
