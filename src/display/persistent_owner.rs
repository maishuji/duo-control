//! Fake-only single-owner lifecycle for an inert persistent-display recovery record.
//!
//! No storage, writer, process lock, or authenticated observations are provided here.

use super::DisplayOutput;
use super::persistent::{self, Observation, RecoverySuggestion, Refusal, RequestedState};

/// Owned snapshots supplied to a future owner; possession is not write authorization.
#[derive(Clone, Debug, PartialEq)]
pub struct RecoveryRecord {
    /// Caller-supplied layout before Off.
    pub baseline: Vec<DisplayOutput>,
    /// Caller-supplied session identity.
    pub session: String,
    /// Caller-supplied target identity.
    pub target_identity: String,
    /// Connector selected by the caller.
    pub target_name: String,
    /// A readback accepted as Off, if one was supplied and checked.
    pub confirmed_off: Option<Vec<DisplayOutput>>,
}

/// Inert request; a caller must not interpret it as permission to write.
#[derive(Clone, Debug, PartialEq)]
pub enum Intent {
    /// Request Off after the record has been prepared.
    Off,
    /// Request On with a checked restoration hint.
    On(RecoverySuggestion),
}

/// Reasons this fake lifecycle cannot proceed.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum OwnerError {
    /// Another request is awaiting a readback.
    Busy,
    /// An unresolved record must not be replaced by a new Off.
    RecordExists,
    /// No record is available to recover.
    NoRecord,
    /// A readback was not supplied; no success can be inferred.
    MissingReadback,
    /// A supplied readback does not match the expected On layout.
    OnNotConfirmed,
    /// The pure display preflight or recovery preview refused the evidence.
    Refused(Refusal),
}

/// One in-memory fake owner; this does not serialize independent processes.
#[derive(Default)]
pub struct Owner {
    record: Option<RecoveryRecord>,
    pending: Option<RequestedState>,
}

impl Owner {
    /// Create an owner from externally saved owned data; no filesystem is consulted.
    pub fn from_record(record: RecoveryRecord) -> Self {
        Self {
            record: Some(record),
            pending: None,
        }
    }

    /// Return the inert record for a caller-managed durability contract.
    pub fn record(&self) -> Option<&RecoveryRecord> {
        self.record.as_ref()
    }

    /// Prepare an owned record before returning an explicit Off intent.
    ///
    /// The caller must arrange durable storage before acting on the intent; this
    /// in-memory model neither stores the record nor authorizes any real write.
    pub fn begin_off(
        &mut self,
        baseline: Observation<'_>,
        fresh: Observation<'_>,
        target_name: &str,
    ) -> Result<Intent, OwnerError> {
        if self.pending.is_some() {
            return Err(OwnerError::Busy);
        }
        if self.record.is_some() {
            return Err(OwnerError::RecordExists);
        }
        let candidate = persistent::preflight(baseline, fresh, target_name, RequestedState::Off)
            .map_err(OwnerError::Refused)?;
        if candidate.already_observed {
            return Err(OwnerError::Refused(Refusal::WrongTransition));
        }
        self.record = Some(RecoveryRecord {
            baseline: baseline.outputs.to_vec(),
            session: baseline.session.to_owned(),
            target_identity: baseline.target_identity.to_owned(),
            target_name: target_name.to_owned(),
            confirmed_off: None,
        });
        self.pending = Some(RequestedState::Off);
        Ok(Intent::Off)
    }

    /// Check an Off readback; missing/uncertain evidence retains the record.
    /// A recovered owner may supply late evidence after an uncertain Off.
    pub fn finish_off(&mut self, readback: Option<Observation<'_>>) -> Result<(), OwnerError> {
        if self.pending == Some(RequestedState::On) {
            return Err(OwnerError::Busy);
        }
        let record = self.record.as_mut().ok_or(OwnerError::NoRecord)?;
        if record.confirmed_off.is_some() {
            return Err(OwnerError::RecordExists);
        }
        self.pending = None;
        let readback = readback.ok_or(OwnerError::MissingReadback)?;
        persistent::recovery_preview(
            record.baseline_observation(),
            readback,
            readback,
            &record.target_name,
            RequestedState::On,
        )
        .map_err(OwnerError::Refused)?;
        record.confirmed_off = Some(readback.outputs.to_vec());
        Ok(())
    }

    /// Use the saved record and fresh Off evidence to preview explicit On.
    pub fn begin_on(&mut self, current: Observation<'_>) -> Result<Intent, OwnerError> {
        if self.pending.is_some() {
            return Err(OwnerError::Busy);
        }
        let record = self.record.as_ref().ok_or(OwnerError::NoRecord)?;
        let confirmed = record
            .confirmed_off
            .as_ref()
            .ok_or(OwnerError::MissingReadback)?;
        let suggestion = persistent::recovery_preview(
            record.baseline_observation(),
            record.observation(confirmed),
            current,
            &record.target_name,
            RequestedState::On,
        )
        .map_err(OwnerError::Refused)?;
        self.pending = Some(RequestedState::On);
        Ok(Intent::On(suggestion))
    }

    /// Check an On readback before retiring the record; absence never means success.
    pub fn finish_on(&mut self, readback: Option<Observation<'_>>) -> Result<(), OwnerError> {
        if self.pending != Some(RequestedState::On) {
            return Err(OwnerError::Busy);
        }
        self.pending = None;
        let record = self.record.as_ref().ok_or(OwnerError::NoRecord)?;
        let readback = readback.ok_or(OwnerError::MissingReadback)?;
        if readback.session.is_empty() || readback.target_identity.is_empty() {
            return Err(OwnerError::Refused(Refusal::MissingIdentity));
        }
        if readback.session != record.session {
            return Err(OwnerError::Refused(Refusal::SessionChanged));
        }
        if readback.target_identity != record.target_identity {
            return Err(OwnerError::Refused(Refusal::TargetReplaced));
        }
        if readback.outputs != record.baseline {
            return Err(OwnerError::OnNotConfirmed);
        }
        self.record = None;
        Ok(())
    }
}

impl RecoveryRecord {
    fn observation<'a>(&'a self, outputs: &'a [DisplayOutput]) -> Observation<'a> {
        Observation {
            outputs,
            session: &self.session,
            target_identity: &self.target_identity,
            gui_available: false,
        }
    }

    fn baseline_observation(&self) -> Observation<'_> {
        self.observation(&self.baseline)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::display::{DisplayMode, DisplayPosition};

    fn output(name: &str, primary: bool) -> DisplayOutput {
        DisplayOutput {
            name: name.into(),
            connected: true,
            enabled: true,
            primary,
            priority: if primary { 1 } else { 2 },
            scale: 1.0,
            rotation: 1,
            replication_source: 0,
            follow_preferred_mode: false,
            current_mode: Some(DisplayMode {
                id: format!("mode-{name}"),
                width: 1920,
                height: 1080,
                refresh_rate_hz: 60.0,
            }),
            position: DisplayPosition { x: 0, y: 75 },
        }
    }

    fn layout() -> Vec<DisplayOutput> {
        vec![output("primary", true), output("lower", false)]
    }

    fn off_layout() -> Vec<DisplayOutput> {
        let mut outputs = layout();
        outputs[1].enabled = false;
        outputs[1].current_mode = None;
        outputs
    }

    fn observation<'a>(outputs: &'a [DisplayOutput]) -> Observation<'a> {
        Observation {
            outputs,
            session: "session",
            target_identity: "target-1",
            gui_available: true,
        }
    }

    #[test]
    fn prepares_before_off_and_requires_readbacks_before_retiring_record() {
        let before = layout();
        let off = off_layout();
        let mut owner = Owner::default();
        assert_eq!(
            owner.begin_off(observation(&before), observation(&before), "lower"),
            Ok(Intent::Off)
        );
        let saved = owner.record().expect("record prepared before Off");
        assert_eq!(saved.baseline, before);
        assert_eq!(saved.confirmed_off, None);
        assert_eq!(
            owner.begin_off(observation(&before), observation(&before), "lower"),
            Err(OwnerError::Busy)
        );
        assert_eq!(owner.finish_off(Some(observation(&off))), Ok(()));
        assert_eq!(
            owner.begin_off(observation(&before), observation(&before), "lower"),
            Err(OwnerError::RecordExists)
        );
        assert!(matches!(
            owner.begin_on(observation(&off)),
            Ok(Intent::On(_))
        ));
        assert_eq!(owner.finish_on(None), Err(OwnerError::MissingReadback));
        assert!(owner.record().is_some());
        assert!(matches!(
            owner.begin_on(observation(&off)),
            Ok(Intent::On(_))
        ));
        assert_eq!(owner.finish_on(Some(observation(&before))), Ok(()));
        assert!(owner.record().is_none());
    }

    #[test]
    fn uncertain_off_and_gui_loss_keep_record_but_do_not_invent_confirmation() {
        let before = layout();
        let off = off_layout();
        let mut owner = Owner::default();
        assert_eq!(
            owner.begin_off(observation(&before), observation(&before), "lower"),
            Ok(Intent::Off)
        );
        assert_eq!(owner.finish_off(None), Err(OwnerError::MissingReadback));
        assert_eq!(
            owner.begin_on(observation(&off)),
            Err(OwnerError::MissingReadback)
        );
        let mut gone = observation(&off);
        gone.gui_available = false;
        assert_eq!(owner.finish_off(Some(gone)), Ok(()));
        assert!(matches!(owner.begin_on(gone), Ok(Intent::On(_))));
        assert_eq!(owner.finish_on(Some(gone)), Err(OwnerError::OnNotConfirmed));
        assert!(owner.record().is_some());
    }

    #[test]
    fn restarted_owner_uses_supplied_record_and_refuses_drift_or_replacement() {
        let before = layout();
        let off = off_layout();
        let mut original = Owner::default();
        assert_eq!(
            original.begin_off(observation(&before), observation(&before), "lower"),
            Ok(Intent::Off)
        );
        assert_eq!(original.finish_off(Some(observation(&off))), Ok(()));
        let saved = original.record().expect("saved record").clone();
        let mut recovered = Owner::from_record(saved);
        let mut replacement = observation(&off);
        replacement.target_identity = "target-2";
        assert_eq!(
            recovered.begin_on(replacement),
            Err(OwnerError::Refused(Refusal::TargetReplaced))
        );
        let mut drift = off.clone();
        drift[0].position.x = 1;
        assert_eq!(
            recovered.begin_on(observation(&drift)),
            Err(OwnerError::Refused(Refusal::LayoutChanged))
        );
        assert!(matches!(
            recovered.begin_on(observation(&off)),
            Ok(Intent::On(_))
        ));
        assert_eq!(recovered.begin_on(observation(&off)), Err(OwnerError::Busy));
        assert_eq!(
            recovered.finish_on(Some(observation(&off))),
            Err(OwnerError::OnNotConfirmed)
        );
        assert!(recovered.record().is_some());
    }

    #[test]
    fn uncertain_off_survives_restart_until_a_matching_late_readback() {
        let before = layout();
        let off = off_layout();
        let mut original = Owner::default();
        assert_eq!(
            original.begin_off(observation(&before), observation(&before), "lower"),
            Ok(Intent::Off)
        );
        assert_eq!(original.finish_off(None), Err(OwnerError::MissingReadback));
        let saved = original.record().expect("inert record").clone();
        let mut recovered = Owner::from_record(saved);
        assert_eq!(
            recovered.begin_on(observation(&off)),
            Err(OwnerError::MissingReadback)
        );
        assert_eq!(
            recovered.finish_off(Some(observation(&before))),
            Err(OwnerError::Refused(Refusal::WrongTransition))
        );
        assert_eq!(
            recovered.record().expect("retained record").confirmed_off,
            None
        );
        assert_eq!(recovered.finish_off(Some(observation(&off))), Ok(()));
        assert!(matches!(
            recovered.begin_on(observation(&off)),
            Ok(Intent::On(_))
        ));
        let mut wrong_session = observation(&before);
        wrong_session.session = "other";
        assert_eq!(
            recovered.finish_on(Some(wrong_session)),
            Err(OwnerError::Refused(Refusal::SessionChanged))
        );
        assert!(recovered.record().is_some());
    }

    #[test]
    fn refuses_preflight_drift_and_never_records_a_rejected_off() {
        let before = layout();
        let mut drift = before.clone();
        drift[0].position.x = 1;
        let mut owner = Owner::default();
        assert_eq!(
            owner.begin_off(observation(&before), observation(&drift), "lower"),
            Err(OwnerError::Refused(Refusal::LayoutChanged))
        );
        assert!(owner.record().is_none());
        let off = off_layout();
        assert_eq!(
            owner.begin_off(observation(&off), observation(&off), "lower"),
            Err(OwnerError::Refused(Refusal::MissingMode))
        );
        assert!(owner.record().is_none());
    }
}
