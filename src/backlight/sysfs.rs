use super::BrightnessError;
use super::service::BacklightStatus;
use std::fs;
use std::io;
use std::path::Path;

/// Failure to read or validate attributes of one explicitly selected LED directory.
#[derive(Debug)]
pub enum LedReadError {
    /// An attribute could not be read.
    Io {
        attribute: &'static str,
        source: io::Error,
    },
    /// An attribute was not a native unsigned integer.
    InvalidNumber(&'static str),
    /// The reported maximum was unusable.
    InvalidRange(BrightnessError),
    /// The reported level exceeded the maximum.
    InvalidLevel(BrightnessError),
}

fn read_number(directory: &Path, attribute: &'static str) -> Result<u32, LedReadError> {
    let contents = fs::read_to_string(directory.join(attribute))
        .map_err(|source| LedReadError::Io { attribute, source })?;
    contents
        .trim()
        .parse()
        .map_err(|_| LedReadError::InvalidNumber(attribute))
}

/// Read native brightness from an explicit LED directory without writing to it.
///
/// The caller must separately establish device identity and handle trigger ownership;
/// this read alone cannot confirm visible illumination or authorize a write.
pub fn read_led(directory: &Path) -> Result<BacklightStatus, LedReadError> {
    let max = read_number(directory, "max_brightness")?;
    let range = super::BrightnessRange::new(max).map_err(LedReadError::InvalidRange)?;
    let observed = read_number(directory, "brightness")?;
    Ok(BacklightStatus {
        observed: range
            .validate(observed)
            .map_err(LedReadError::InvalidLevel)?,
        max: range.max(),
    })
}
