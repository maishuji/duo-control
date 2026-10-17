//! Test-only model of a fixed-level transaction; it has no real sysfs/D-Bus backend.

use super::panel_backlight::PanelBacklightObservation;
use super::screenpad_trial::ScreenpadTrialHostObservation;
use std::io;
use std::path::Path;
use std::time::Duration;

const PRODUCT: &str = "ROG Zephyrus Duo 16 GX650RX_GX650RX";
const PANEL_PATH: &str = "/sys/devices/platform/asus-nb-wmi/backlight/asus_screenpad";
const MAIN_PATH: &str =
    "/sys/devices/pci0000:00/0000:00:08.1/0000:06:00.0/drm/card0/card0-eDP-1/amdgpu_bl0";
const BASELINE: u32 = 92;
const TRIAL_LEVEL: u32 = 160;
const PANEL_MAX: u32 = 235;
const MAIN_LEVEL: u32 = 12;
const MAIN_MAX: u32 = 255;
const TRIAL_DURATION: Duration = Duration::from_secs(3);

/// Operations required by the fixed trial. Production implementations must independently
/// authenticate every observed device and bound blocking operations before being added.
pub(crate) trait ScreenpadTrialBackend {
    fn observe(&mut self) -> io::Result<ScreenpadTrialHostObservation>;
    fn write_panel(&mut self, requested: u32) -> io::Result<()>;
    fn wait(&mut self, duration: Duration) -> io::Result<()>;
}

/// Whether the transaction's final requested and actual levels were confirmed.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct ScreenpadTrialReport {
    pub baseline: u32,
    pub trial_level: u32,
    pub duration: Duration,
    pub restored: bool,
    pub warning: Option<String>,
}

/// Recovery state is reported separately from the initiating failure.
#[derive(Debug, Eq, PartialEq)]
pub(crate) enum RecoveryState {
    NotNeeded,
    Restored,
    RestoredWithWarning(String),
    Uncertain(String),
}

/// A failed trial never hides whether restoration was verified.
#[derive(Debug, Eq, PartialEq)]
pub(crate) struct ScreenpadTrialFailure {
    pub operation: String,
    pub recovery: RecoveryState,
}

/// Run exactly one `92 -> 160 -> 92` trial through an injected backend.
///
/// This core does not spawn an independent worker, authenticate a caller, impose I/O
/// deadlines, install a service, or write hardware. Its observe-then-write checks are
/// non-atomic and cannot protect against process death or a competing writer racing after
/// observation. A future bounded privileged worker must own this entire call; the GUI
/// must never run it directly.
pub(crate) fn run_screenpad_trial(
    backend: &mut impl ScreenpadTrialBackend,
) -> Result<ScreenpadTrialReport, ScreenpadTrialFailure> {
    let before = backend.observe().map_err(|error| ScreenpadTrialFailure {
        operation: format!("initial observation failed: {error}"),
        recovery: RecoveryState::NotNeeded,
    })?;
    validate_baseline(&before).map_err(|error| ScreenpadTrialFailure {
        operation: format!("preflight refused: {error}"),
        recovery: RecoveryState::NotNeeded,
    })?;

    let mut failure = backend
        .write_panel(TRIAL_LEVEL)
        .err()
        .map(|error| format!("trial write failed: {error}"));

    if failure.is_none() {
        match backend.observe() {
            Ok(observation) => {
                if let Err(error) = validate_level(&observation, TRIAL_LEVEL) {
                    failure = Some(format!("trial readback refused: {error}"));
                }
            }
            Err(error) => failure = Some(format!("trial readback failed: {error}")),
        }
    }

    if failure.is_none()
        && let Err(error) = backend.wait(TRIAL_DURATION)
    {
        failure = Some(format!("trial wait failed: {error}"));
    }

    let recovery = restore_baseline(backend);
    if let Some(operation) = failure {
        return Err(ScreenpadTrialFailure {
            operation,
            recovery: recovery.unwrap_or_else(RecoveryState::Uncertain),
        });
    }
    match recovery {
        Ok(RecoveryState::Restored) => Ok(ScreenpadTrialReport {
            baseline: BASELINE,
            trial_level: TRIAL_LEVEL,
            duration: TRIAL_DURATION,
            restored: true,
            warning: None,
        }),
        Ok(RecoveryState::RestoredWithWarning(warning)) => Ok(ScreenpadTrialReport {
            baseline: BASELINE,
            trial_level: TRIAL_LEVEL,
            duration: TRIAL_DURATION,
            restored: true,
            warning: Some(warning),
        }),
        Ok(RecoveryState::NotNeeded) => Err(ScreenpadTrialFailure {
            operation: "trial completed without a restoration attempt".into(),
            recovery: RecoveryState::Uncertain("restoration was not attempted".into()),
        }),
        Ok(RecoveryState::Uncertain(reason)) => Err(ScreenpadTrialFailure {
            operation: "trial ended without confirmed restoration".into(),
            recovery: RecoveryState::Uncertain(reason),
        }),
        Err(reason) => Err(ScreenpadTrialFailure {
            operation: "trial ended but restoration could not be confirmed".into(),
            recovery: RecoveryState::Uncertain(reason),
        }),
    }
}

fn validate_identity(observation: &ScreenpadTrialHostObservation) -> io::Result<()> {
    if observation.product_name != PRODUCT
        || observation.panel_path != Path::new(PANEL_PATH)
        || observation.main_path != Path::new(MAIN_PATH)
        || observation.panel.kind != "raw"
        || observation.panel.max_brightness != PANEL_MAX
        || observation.main.max_brightness != MAIN_MAX
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "host, backlight identity, type or range changed",
        ));
    }
    Ok(())
}

fn validate_baseline(observation: &ScreenpadTrialHostObservation) -> io::Result<()> {
    validate_identity(observation)?;
    if observation.panel.brightness != BASELINE
        || observation.panel.actual_brightness != BASELINE
        || observation.main.brightness != MAIN_LEVEL
        || observation.main.actual_brightness != MAIN_LEVEL
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "fresh panel or main-display baseline differs from the reviewed trial",
        ));
    }
    Ok(())
}

fn validate_level(observation: &ScreenpadTrialHostObservation, expected: u32) -> io::Result<()> {
    validate_identity(observation)?;
    if observation.panel.brightness != expected
        || observation.panel.actual_brightness != expected
        || observation.main.brightness != MAIN_LEVEL
        || observation.main.actual_brightness != MAIN_LEVEL
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "requested/actual panel readback or main-display baseline changed",
        ));
    }
    Ok(())
}

fn restore_baseline(backend: &mut impl ScreenpadTrialBackend) -> Result<RecoveryState, String> {
    let before_restore = backend
        .observe()
        .map_err(|error| format!("cannot inspect panel before restore: {error}"))?;
    validate_identity(&before_restore)
        .map_err(|error| format!("refusing restore after identity drift: {error}"))?;

    match (
        before_restore.panel.brightness,
        before_restore.panel.actual_brightness,
    ) {
        (BASELINE, BASELINE) => {}
        (TRIAL_LEVEL, TRIAL_LEVEL) => {
            let write_error = backend.write_panel(BASELINE).err();
            let after_restore = backend
                .observe()
                .map_err(|error| format!("cannot verify restore: {error}"))?;
            validate_baseline(&after_restore)
                .map_err(|error| format!("restore readback is uncertain: {error}"))?;
            return Ok(match write_error {
                Some(error) => RecoveryState::RestoredWithWarning(format!(
                    "restore write reported an error, but baseline readback was confirmed: {error}"
                )),
                None => RecoveryState::Restored,
            });
        }
        (requested, actual) => {
            return Err(format!(
                "competing or unsettled panel state {requested}/{actual}; refusing to overwrite"
            ));
        }
    }

    validate_baseline(&before_restore)
        .map_err(|error| format!("baseline readback is uncertain: {error}"))?;
    Ok(RecoveryState::Restored)
}

#[cfg(test)]
mod tests {
    use super::*;

    const PANEL_PATH: &str = "/sys/devices/platform/asus-nb-wmi/backlight/asus_screenpad";
    const MAIN_PATH: &str =
        "/sys/devices/pci0000:00/0000:00:08.1/0000:06:00.0/drm/card0/card0-eDP-1/amdgpu_bl0";

    fn observation(
        panel_requested: u32,
        panel_actual: u32,
        main: u32,
    ) -> ScreenpadTrialHostObservation {
        ScreenpadTrialHostObservation {
            product_name: "ROG Zephyrus Duo 16 GX650RX_GX650RX".into(),
            panel_path: PANEL_PATH.into(),
            main_path: MAIN_PATH.into(),
            panel: PanelBacklightObservation {
                brightness: panel_requested,
                actual_brightness: panel_actual,
                max_brightness: 235,
                kind: "raw".into(),
            },
            main: PanelBacklightObservation {
                brightness: main,
                actual_brightness: main,
                max_brightness: 255,
                kind: "raw".into(),
            },
        }
    }

    struct FakeBackend {
        state: ScreenpadTrialHostObservation,
        observation_calls: usize,
        fail_observation_at: Option<usize>,
        writes: Vec<u32>,
        waits: Vec<Duration>,
        competing_value_after_wait: Option<u32>,
        actual_value_after_wait: Option<u32>,
        main_value_after_wait: Option<u32>,
        fail_wait: bool,
        fail_write_after_apply: Option<u32>,
        fail_write_before_apply: Option<u32>,
    }

    impl FakeBackend {
        fn new() -> Self {
            Self {
                state: observation(BASELINE, BASELINE, MAIN_LEVEL),
                observation_calls: 0,
                fail_observation_at: None,
                writes: Vec::new(),
                waits: Vec::new(),
                competing_value_after_wait: None,
                actual_value_after_wait: None,
                main_value_after_wait: None,
                fail_wait: false,
                fail_write_after_apply: None,
                fail_write_before_apply: None,
            }
        }
    }

    impl ScreenpadTrialBackend for FakeBackend {
        fn observe(&mut self) -> io::Result<ScreenpadTrialHostObservation> {
            self.observation_calls += 1;
            if self.fail_observation_at == Some(self.observation_calls) {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "injected observation failure",
                ));
            }
            Ok(ScreenpadTrialHostObservation {
                product_name: self.state.product_name.clone(),
                panel_path: self.state.panel_path.clone(),
                main_path: self.state.main_path.clone(),
                panel: self.state.panel.clone(),
                main: self.state.main.clone(),
            })
        }

        fn write_panel(&mut self, requested: u32) -> io::Result<()> {
            self.writes.push(requested);
            if self.fail_write_before_apply == Some(requested) {
                self.fail_write_before_apply = None;
                return Err(io::Error::other("injected write error before applying"));
            }
            self.state.panel.brightness = requested;
            self.state.panel.actual_brightness = requested;
            if self.fail_write_after_apply == Some(requested) {
                self.fail_write_after_apply = None;
                return Err(io::Error::other("injected write error after applying"));
            }
            Ok(())
        }

        fn wait(&mut self, duration: Duration) -> io::Result<()> {
            self.waits.push(duration);
            if let Some(value) = self.competing_value_after_wait.take() {
                self.state.panel.brightness = value;
                self.state.panel.actual_brightness = value;
            }
            if let Some(value) = self.actual_value_after_wait.take() {
                self.state.panel.actual_brightness = value;
            }
            if let Some(value) = self.main_value_after_wait.take() {
                self.state.main.brightness = value;
                self.state.main.actual_brightness = value;
            }
            if self.fail_wait {
                return Err(io::Error::other("injected wait failure"));
            }
            Ok(())
        }
    }

    #[test]
    fn successful_transaction_owns_both_writes_and_the_timed_restore() {
        let mut backend = FakeBackend::new();
        assert_eq!(
            run_screenpad_trial(&mut backend),
            Ok(ScreenpadTrialReport {
                baseline: 92,
                trial_level: 160,
                duration: Duration::from_secs(3),
                restored: true,
                warning: None,
            })
        );
        assert_eq!(backend.writes, [160, 92]);
        assert_eq!(backend.waits, [Duration::from_secs(3)]);
        assert_eq!(backend.state.panel.brightness, 92);
        assert_eq!(backend.state.panel.actual_brightness, 92);
    }

    #[test]
    fn refuses_stale_baseline_without_mutation() {
        let mut backend = FakeBackend::new();
        backend.state.panel.brightness = 90;
        let error = run_screenpad_trial(&mut backend).expect_err("stale baseline refused");
        assert_eq!(error.recovery, RecoveryState::NotNeeded);
        assert!(backend.writes.is_empty());
        assert!(backend.waits.is_empty());
    }

    #[test]
    fn failed_trial_readback_still_runs_recovery() {
        let mut backend = FakeBackend::new();
        backend.fail_observation_at = Some(2);
        let error = run_screenpad_trial(&mut backend).expect_err("readback error reported");
        assert!(error.operation.contains("trial readback failed"));
        assert_eq!(error.recovery, RecoveryState::Restored);
        assert_eq!(backend.writes, [160, 92]);
        assert!(backend.waits.is_empty());
    }

    #[test]
    fn refuses_identity_drift_before_any_mutation() {
        let mut backend = FakeBackend::new();
        backend.state.panel_path = "/sys/class/backlight/amdgpu_bl0".into();
        let error = run_screenpad_trial(&mut backend).expect_err("wrong device refused");
        assert_eq!(error.recovery, RecoveryState::NotNeeded);
        assert!(backend.writes.is_empty());
    }

    #[test]
    fn failed_trial_write_that_applied_is_still_restored() {
        let mut backend = FakeBackend::new();
        backend.fail_write_after_apply = Some(160);
        let error = run_screenpad_trial(&mut backend).expect_err("write error reported");
        assert!(error.operation.contains("trial write failed"));
        assert_eq!(error.recovery, RecoveryState::Restored);
        assert_eq!(backend.writes, [160, 92]);
        assert!(backend.waits.is_empty());
    }

    #[test]
    fn wait_failure_still_restores_the_panel() {
        let mut backend = FakeBackend::new();
        backend.fail_wait = true;
        let error = run_screenpad_trial(&mut backend).expect_err("wait failure reported");
        assert!(error.operation.contains("trial wait failed"));
        assert_eq!(error.recovery, RecoveryState::Restored);
        assert_eq!(backend.writes, [160, 92]);
    }

    #[test]
    fn refuses_to_restore_while_actual_level_is_unsettled() {
        let mut backend = FakeBackend::new();
        backend.actual_value_after_wait = Some(140);
        let error = run_screenpad_trial(&mut backend).expect_err("unsettled actual value");
        assert!(matches!(error.recovery, RecoveryState::Uncertain(_)));
        assert_eq!(backend.writes, [160]);
        assert_eq!(backend.state.panel.brightness, 160);
        assert_eq!(backend.state.panel.actual_brightness, 140);
    }

    #[test]
    fn main_display_drift_during_trial_is_reported_after_panel_restore() {
        let mut backend = FakeBackend::new();
        backend.main_value_after_wait = Some(11);
        let error = run_screenpad_trial(&mut backend).expect_err("main display drift reported");
        assert!(matches!(error.recovery, RecoveryState::Uncertain(_)));
        assert_eq!(backend.writes, [160, 92]);
        assert_eq!(backend.state.panel.brightness, 92);
        assert_eq!(backend.state.main.brightness, 11);
    }

    #[test]
    fn refuses_to_overwrite_a_competing_level_during_the_trial() {
        let mut backend = FakeBackend::new();
        backend.competing_value_after_wait = Some(140);
        let error = run_screenpad_trial(&mut backend).expect_err("competing write reported");
        assert!(matches!(error.recovery, RecoveryState::Uncertain(_)));
        assert_eq!(backend.writes, [160]);
        assert_eq!(backend.state.panel.brightness, 140);
    }

    #[test]
    fn detects_main_display_drift_and_still_restores_panel() {
        let mut backend = FakeBackend::new();
        backend.state.main.brightness = 11;
        let error = run_screenpad_trial(&mut backend).expect_err("main baseline drift");
        assert!(error.operation.contains("preflight refused"));
        assert!(backend.writes.is_empty());
    }

    #[test]
    fn reports_a_restore_write_error_when_readback_confirms_recovery() {
        let mut backend = FakeBackend::new();
        backend.fail_write_after_apply = Some(92);
        let report = run_screenpad_trial(&mut backend).expect("readback confirms restoration");
        assert!(report.restored);
        assert!(
            report
                .warning
                .expect("warning retained")
                .contains("baseline readback was confirmed")
        );
        assert_eq!(backend.state.panel.brightness, 92);
    }

    #[test]
    fn reports_uncertain_recovery_if_restore_write_does_not_apply() {
        let mut backend = FakeBackend::new();
        backend.fail_write_before_apply = Some(92);
        let error = run_screenpad_trial(&mut backend).expect_err("restore was not applied");
        assert!(matches!(error.recovery, RecoveryState::Uncertain(_)));
        assert_eq!(backend.state.panel.brightness, 160);
    }
}
