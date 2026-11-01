//! Inert, caller-supplied evidence for a two-property XInput trial.
//! Cloning this state models inspection after a fake restart, not durable recovery.
//! Labels, snapshots, and matching values do not authenticate a session, physical
//! device, writer, or ownership; callers must supply fresh, separate readbacks.

use super::*;

/// Evidence stage of one hypothetical two-setter trial.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CheckpointState {
    Prepared,
    FirstConfirmed,
    BothConfirmed,
    Uncertain,
}

/// Refusal reason for an inert checkpoint operation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CheckpointError {
    InvalidTransition,
    EvidenceMismatch,
    ChangedSnapshot,
    Unconfirmed,
}

/// A suggested value, never an instruction or authorization to write.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum ReturnSuggestion {
    First {
        property: TouchProperty,
        value: TouchMatrix,
    },
    Both(TouchProperties),
}

/// In-memory record of caller-asserted setter outcomes and separate readbacks.
#[derive(Debug, Clone)]
pub struct TouchCheckpoint {
    preview: TouchRoutePreview,
    first: TouchProperty,
    state: CheckpointState,
    first_pending: bool,
    second_pending: bool,
}

impl TouchCheckpoint {
    /// Prepare a record before any setter; neither this nor later methods do I/O.
    pub fn prepare(preview: TouchRoutePreview, first: TouchProperty) -> Self {
        Self {
            preview,
            first,
            state: CheckpointState::Prepared,
            first_pending: false,
            second_pending: false,
        }
    }

    /// Inspect the evidence stage; a clone does not authenticate or persist it.
    pub fn state(&self) -> CheckpointState {
        self.state
    }

    /// Mark the first attempt before calling its setter. A missing acknowledgement
    /// leaves the checkpoint uncertain, even if current values match the proposal.
    pub fn begin_first(&mut self) -> Result<(), CheckpointError> {
        if self.state != CheckpointState::Prepared {
            return Err(CheckpointError::InvalidTransition);
        }
        self.state = CheckpointState::Uncertain;
        self.first_pending = true;
        Ok(())
    }

    /// Acknowledge a successful first setter with a separate readback of both properties.
    pub fn acknowledge_first(
        &mut self,
        success: bool,
        readback: Option<TouchProperties>,
    ) -> Result<(), CheckpointError> {
        if !self.first_pending {
            return Err(CheckpointError::InvalidTransition);
        }
        self.first_pending = false;
        let expected = self.half_applied();
        if !success || readback != Some(expected) {
            self.state = CheckpointState::Uncertain;
            return Err(CheckpointError::EvidenceMismatch);
        }
        self.state = CheckpointState::FirstConfirmed;
        Ok(())
    }

    /// Mark the second attempt before calling its setter. Until separately
    /// acknowledged, even an identical current value cannot justify a return.
    pub fn begin_second(&mut self) -> Result<(), CheckpointError> {
        if self.state != CheckpointState::FirstConfirmed {
            return Err(CheckpointError::InvalidTransition);
        }
        self.state = CheckpointState::Uncertain;
        self.second_pending = true;
        Ok(())
    }

    /// Acknowledge a successful second setter only after a separate readback.
    pub fn acknowledge_second(
        &mut self,
        success: bool,
        readback: Option<TouchProperties>,
    ) -> Result<(), CheckpointError> {
        if !self.second_pending {
            return Err(CheckpointError::InvalidTransition);
        }
        self.second_pending = false;
        if !success || readback != Some(self.preview.proposed) {
            return Err(CheckpointError::EvidenceMismatch);
        }
        self.state = CheckpointState::BothConfirmed;
        Ok(())
    }

    fn half_applied(&self) -> TouchProperties {
        match self.first {
            TouchProperty::Calibration => TouchProperties {
                calibration: self.preview.proposed.calibration,
                transformation: self.preview.before.transformation,
            },
            TouchProperty::Transformation => TouchProperties {
                calibration: self.preview.before.calibration,
                transformation: self.preview.proposed.transformation,
            },
        }
    }

    /// Suggest only confirmed saved values if the supplied device, layout, and
    /// current properties still match this record exactly. Never writes.
    pub fn suggest_return(
        &self,
        device: &TouchDevice,
        outputs: &[TouchOutput],
        current: TouchProperties,
    ) -> Result<ReturnSuggestion, CheckpointError> {
        if !matches!(
            self.state,
            CheckpointState::FirstConfirmed | CheckpointState::BothConfirmed
        ) {
            return Err(CheckpointError::Unconfirmed);
        }
        if device != &self.preview.device_snapshot || outputs != self.preview.output_snapshots {
            return Err(CheckpointError::ChangedSnapshot);
        }
        match self.state {
            CheckpointState::FirstConfirmed if current == self.half_applied() => {
                let value = match self.first {
                    TouchProperty::Calibration => self.preview.before.calibration,
                    TouchProperty::Transformation => self.preview.before.transformation,
                };
                Ok(ReturnSuggestion::First {
                    property: self.first,
                    value,
                })
            }
            CheckpointState::BothConfirmed if current == self.preview.proposed => {
                Ok(ReturnSuggestion::Both(self.preview.before))
            }
            _ => Err(CheckpointError::EvidenceMismatch),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> (TouchRoutePreview, TouchDevice, [TouchOutput; 2]) {
        let device = TouchDevice {
            name: "touch".into(),
            vendor: 1,
            product: 2,
            physical: true,
            finger: true,
        };
        let output = |name: &str, y| TouchOutput {
            name: name.into(),
            connected: true,
            enabled: true,
            x: 0,
            y,
            width: 100,
            height: 100,
            scale: 1.0,
            rotation: 1,
        };
        let outputs = [output("eDP", 0), output("DisplayPort-0", 100)];
        let before = TouchProperties {
            calibration: TouchMatrix::IDENTITY,
            transformation: TouchMatrix::IDENTITY,
        };
        let proposed = TouchProperties {
            calibration: TouchMatrix([0.5, 0.0, 0.0, 0.0, 0.5, 0.0, 0.0, 0.0, 1.0]),
            transformation: TouchMatrix([1.0, 0.0, 0.0, 0.0, 1.0, 0.5, 0.0, 0.0, 1.0]),
        };
        (
            TouchRoutePreview {
                device_name: device.name.clone(),
                output_name: outputs[1].name.clone(),
                device_snapshot: device.clone(),
                output_snapshots: outputs.clone(),
                before,
                proposed,
            },
            device,
            outputs,
        )
    }

    fn half(preview: &TouchRoutePreview, first: TouchProperty) -> TouchProperties {
        match first {
            TouchProperty::Calibration => TouchProperties {
                calibration: preview.proposed.calibration,
                transformation: preview.before.transformation,
            },
            TouchProperty::Transformation => TouchProperties {
                calibration: preview.before.calibration,
                transformation: preview.proposed.transformation,
            },
        }
    }

    #[test]
    fn prepared_without_first_attempt_cannot_accept_readback_as_acknowledgement() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        assert_eq!(
            checkpoint.acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration))),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(checkpoint.state(), CheckpointState::Prepared);
        assert_eq!(
            checkpoint.suggest_return(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::Unconfirmed)
        );
    }

    #[test]
    fn clone_after_first_begins_without_acknowledgement_cannot_suggest_return() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        let restarted = checkpoint.clone();
        assert_eq!(restarted.state(), CheckpointState::Uncertain);
        assert_eq!(
            restarted.suggest_return(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            restarted.suggest_return(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            checkpoint.begin_first(),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(
            checkpoint.begin_second(),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
    }

    #[test]
    fn first_only_requires_success_and_exact_readback_with_untouched_second() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let (preview, device, outputs) = fixture();
            let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), first);
            assert_eq!(checkpoint.state(), CheckpointState::Prepared);
            assert_eq!(
                checkpoint.suggest_return(&device, &outputs, half(&preview, first)),
                Err(CheckpointError::Unconfirmed)
            );
            checkpoint.begin_first().unwrap();
            checkpoint
                .acknowledge_first(true, Some(half(&preview, first)))
                .unwrap();
            let saved = match first {
                TouchProperty::Calibration => preview.before.calibration,
                TouchProperty::Transformation => preview.before.transformation,
            };
            assert_eq!(checkpoint.state(), CheckpointState::FirstConfirmed);
            assert_eq!(
                checkpoint.suggest_return(&device, &outputs, half(&preview, first)),
                Ok(ReturnSuggestion::First {
                    property: first,
                    value: saved
                })
            );
            assert_eq!(
                checkpoint.suggest_return(&device, &outputs, preview.proposed),
                Err(CheckpointError::EvidenceMismatch)
            );
        }
    }

    #[test]
    fn second_timeout_after_applied_is_uncertain_even_when_current_matches_proposal() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        checkpoint.begin_second().unwrap();
        assert_eq!(
            checkpoint.acknowledge_second(false, Some(preview.proposed)),
            Err(CheckpointError::EvidenceMismatch)
        );
        assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
        assert_eq!(
            checkpoint.suggest_return(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
    }

    #[test]
    fn missing_second_acknowledgement_stays_uncertain_even_with_matching_values() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        checkpoint.begin_second().unwrap();
        let restarted = checkpoint.clone();
        assert_eq!(restarted.state(), CheckpointState::Uncertain);
        assert_eq!(
            restarted.suggest_return(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            restarted.suggest_return(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            checkpoint.begin_second(),
            Err(CheckpointError::InvalidTransition)
        );
        checkpoint
            .acknowledge_second(true, Some(preview.proposed))
            .unwrap();
        assert_eq!(
            checkpoint.acknowledge_second(true, Some(preview.proposed)),
            Err(CheckpointError::InvalidTransition)
        );
    }

    #[test]
    fn drift_in_device_layout_or_current_refuses_return() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        let mut different_device = device.clone();
        different_device.product += 1;
        assert_eq!(
            checkpoint.suggest_return(
                &different_device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::ChangedSnapshot)
        );
        let mut different_outputs = outputs.clone();
        different_outputs[1].y += 1;
        assert_eq!(
            checkpoint.suggest_return(
                &device,
                &different_outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::ChangedSnapshot)
        );
        assert_eq!(
            checkpoint.suggest_return(&device, &outputs, preview.before),
            Err(CheckpointError::EvidenceMismatch)
        );
    }

    #[test]
    fn clone_for_fake_restart_preserves_stage_but_adds_no_evidence() {
        let (preview, device, outputs) = fixture();
        let mut original = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        original.begin_first().unwrap();
        original
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        let restarted = original.clone();
        assert_eq!(restarted.state(), CheckpointState::FirstConfirmed);
        assert!(matches!(
            restarted.suggest_return(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Ok(ReturnSuggestion::First { .. })
        ));
        original.begin_second().unwrap();
        original
            .acknowledge_second(true, Some(preview.proposed))
            .unwrap();
        assert_eq!(restarted.state(), CheckpointState::FirstConfirmed);
    }

    #[test]
    fn competing_transition_cannot_promote_or_reconfirm_checkpoint() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
        assert_eq!(
            checkpoint.acknowledge_second(true, Some(preview.proposed)),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(checkpoint.state(), CheckpointState::Prepared);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        assert_eq!(
            checkpoint.acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration))),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(checkpoint.state(), CheckpointState::FirstConfirmed);
        assert_eq!(
            checkpoint.suggest_return(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Ok(ReturnSuggestion::First {
                property: TouchProperty::Calibration,
                value: preview.before.calibration
            })
        );
    }

    #[test]
    fn confirmed_two_property_return_needs_success_and_distinct_readback() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint =
            TouchCheckpoint::prepare(preview.clone(), TouchProperty::Transformation);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Transformation)))
            .unwrap();
        checkpoint.begin_second().unwrap();
        checkpoint
            .acknowledge_second(true, Some(preview.proposed))
            .unwrap();
        assert_eq!(checkpoint.state(), CheckpointState::BothConfirmed);
        assert_eq!(
            checkpoint.suggest_return(&device, &outputs, preview.proposed),
            Ok(ReturnSuggestion::Both(preview.before))
        );
        assert_eq!(
            checkpoint.suggest_return(&device, &outputs, preview.before),
            Err(CheckpointError::EvidenceMismatch)
        );
    }

    #[test]
    fn missing_or_inconsistent_evidence_never_confirms_a_setter() {
        let (preview, device, outputs) = fixture();
        for (success, evidence) in [
            (false, Some(half(&preview, TouchProperty::Calibration))),
            (true, None),
            (true, Some(preview.before)),
            (true, Some(preview.proposed)),
        ] {
            let mut checkpoint =
                TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
            checkpoint.begin_first().unwrap();
            assert_eq!(
                checkpoint.acknowledge_first(success, evidence),
                Err(CheckpointError::EvidenceMismatch)
            );
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.suggest_return(
                    &device,
                    &outputs,
                    half(&preview, TouchProperty::Calibration)
                ),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.begin_first(),
                Err(CheckpointError::InvalidTransition)
            );
        }
        for evidence in [None, Some(half(&preview, TouchProperty::Calibration))] {
            let mut checkpoint =
                TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration);
            checkpoint.begin_first().unwrap();
            checkpoint
                .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
                .unwrap();
            checkpoint.begin_second().unwrap();
            assert_eq!(
                checkpoint.acknowledge_second(true, evidence),
                Err(CheckpointError::EvidenceMismatch)
            );
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.suggest_return(&device, &outputs, preview.proposed),
                Err(CheckpointError::Unconfirmed)
            );
        }
    }
}
