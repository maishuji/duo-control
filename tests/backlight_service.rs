use duo_control::backlight::service::{
    BacklightBackend, BacklightService, ServiceError, WriteOutcome,
};
use duo_control::backlight::{BrightnessError, BrightnessLevel};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FakeError {
    ReadFailed,
    WriteDenied,
}

struct FakeBackend {
    observed: u32,
    writes: Vec<u32>,
    fail_read: bool,
    fail_write: bool,
    reported_observed: Option<u32>,
}

impl FakeBackend {
    fn at(observed: u32) -> Self {
        Self {
            observed,
            writes: Vec::new(),
            fail_read: false,
            fail_write: false,
            reported_observed: None,
        }
    }
}

impl BacklightBackend for FakeBackend {
    type Error = FakeError;

    fn read_level(&mut self) -> Result<u32, Self::Error> {
        if self.fail_read {
            Err(FakeError::ReadFailed)
        } else {
            Ok(self.observed)
        }
    }

    fn write_level(&mut self, level: BrightnessLevel) -> Result<WriteOutcome, Self::Error> {
        if self.fail_write {
            return Err(FakeError::WriteDenied);
        }
        self.writes.push(level.value());
        self.observed = level.value();
        Ok(WriteOutcome {
            requested: level.value(),
            observed: self.reported_observed.unwrap_or(self.observed),
        })
    }
}

#[test]
fn set_writes_the_requested_native_level_and_returns_observed_state() {
    let mut service = BacklightService::new(3, FakeBackend::at(1)).expect("usable range");
    let outcome = service.set(2).expect("write requested level");
    assert_eq!(outcome.requested, 2);
    assert_eq!(outcome.observed, 2);
    assert_eq!(service.into_backend().writes, [2]);
}

#[test]
fn set_rejects_out_of_range_levels_without_writing() {
    let mut service = BacklightService::new(3, FakeBackend::at(1)).expect("usable range");
    assert_eq!(
        service.set(4),
        Err(ServiceError::InvalidLevel(BrightnessError::OutOfRange {
            requested: 4,
            max: 3,
        }))
    );
    assert!(service.into_backend().writes.is_empty());
}

#[test]
fn on_from_off_writes_device_maximum_only_once() {
    let mut service = BacklightService::new(3, FakeBackend::at(0)).expect("usable range");
    let outcome = service.on().expect("write succeeds");
    assert_eq!(outcome.requested, 3);
    assert_eq!(outcome.observed, 3);
    let unchanged = service.on().expect("repeated on needs no write");
    assert_eq!(unchanged.requested, 3);
    assert_eq!(unchanged.observed, 3);

    let backend = service.into_backend();
    assert_eq!(backend.writes, [3]);
    assert_eq!(backend.observed, 3);
}

#[test]
fn on_preserves_a_nonzero_observed_level_without_writing() {
    let mut service = BacklightService::new(3, FakeBackend::at(2)).expect("usable range");
    service.on().expect("already lit");

    let backend = service.into_backend();
    assert!(backend.writes.is_empty());
    assert_eq!(backend.observed, 2);
}

#[test]
fn off_writes_zero_only_when_needed() {
    let mut service = BacklightService::new(1, FakeBackend::at(1)).expect("usable range");
    service.off().expect("write succeeds");
    service.off().expect("repeated off needs no write");

    let backend = service.into_backend();
    assert_eq!(backend.writes, [0]);
    assert_eq!(backend.observed, 0);
}

#[test]
fn invalid_observed_level_prevents_on_and_off_writes() {
    let mut on = BacklightService::new(3, FakeBackend::at(4)).expect("usable range");
    let mut off = BacklightService::new(3, FakeBackend::at(4)).expect("usable range");
    let expected = ServiceError::InvalidLevel(BrightnessError::OutOfRange {
        requested: 4,
        max: 3,
    });

    assert_eq!(on.on(), Err(expected));
    assert_eq!(off.off(), Err(expected));
    assert!(on.into_backend().writes.is_empty());
    assert!(off.into_backend().writes.is_empty());
}

#[test]
fn read_failure_propagates_without_a_write() {
    let mut backend = FakeBackend::at(0);
    backend.fail_read = true;
    let mut service = BacklightService::new(3, backend).expect("usable range");

    assert_eq!(
        service.on(),
        Err(ServiceError::Backend(FakeError::ReadFailed))
    );
    assert!(service.into_backend().writes.is_empty());
}

#[test]
fn service_rejects_a_backend_write_outcome_that_disagrees_with_the_target() {
    let mut backend = FakeBackend::at(0);
    backend.reported_observed = Some(2);
    let mut service = BacklightService::new(3, backend).expect("usable range");

    assert_eq!(
        service.on(),
        Err(ServiceError::VerificationMismatch {
            expected: 3,
            requested: 3,
            observed: 2,
        })
    );
    assert_eq!(service.into_backend().writes, [3]);
}

#[test]
fn write_denial_propagates_without_fallback_or_state_change() {
    let mut backend = FakeBackend::at(0);
    backend.fail_write = true;
    let mut service = BacklightService::new(3, backend).expect("usable range");

    assert_eq!(
        service.on(),
        Err(ServiceError::Backend(FakeError::WriteDenied))
    );
    let backend = service.into_backend();
    assert!(backend.writes.is_empty());
    assert_eq!(backend.observed, 0);
}

#[test]
fn status_reports_observed_level_and_native_maximum_without_writing() {
    for observed in [0, 2, 3] {
        let mut service =
            BacklightService::new(3, FakeBackend::at(observed)).expect("usable range");
        let status = service.status().expect("read succeeds");
        assert_eq!(status.observed.value(), observed);
        assert_eq!(status.max, 3);
        assert!(service.into_backend().writes.is_empty());
    }
}

#[test]
fn status_rejects_out_of_range_observation_without_writing() {
    let mut service = BacklightService::new(3, FakeBackend::at(4)).expect("usable range");
    assert_eq!(
        service.status(),
        Err(ServiceError::InvalidLevel(BrightnessError::OutOfRange {
            requested: 4,
            max: 3,
        }))
    );
    assert!(service.into_backend().writes.is_empty());
}

#[test]
fn status_propagates_read_failure_without_writing() {
    let mut backend = FakeBackend::at(1);
    backend.fail_read = true;
    let mut service = BacklightService::new(3, backend).expect("usable range");
    assert_eq!(
        service.status(),
        Err(ServiceError::Backend(FakeError::ReadFailed))
    );
    assert!(service.into_backend().writes.is_empty());
}

#[test]
fn unusable_device_range_is_rejected_before_service_creation() {
    assert!(matches!(
        BacklightService::new(0, FakeBackend::at(0)),
        Err(BrightnessError::UnsupportedRange)
    ));
}
