/// A native keyboard brightness range, inclusive from zero to the device maximum.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BrightnessRange {
    max: u32,
}

/// A validated native brightness level.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BrightnessLevel(u32);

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
}

impl BrightnessLevel {
    /// Return the validated native level.
    pub fn value(self) -> u32 {
        self.0
    }
}
