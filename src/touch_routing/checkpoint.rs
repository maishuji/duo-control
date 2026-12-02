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
    PartialReturn,
    Returned,
    Uncertain,
}

/// Refusal reason for an inert checkpoint operation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CheckpointError {
    InvalidTransition,
    EvidenceMismatch,
    MissingProvenance,
    ChangedProvenance,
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

/// Caller-supplied labels are comparison data, not session or device authentication.
#[derive(Debug, Clone, PartialEq, Eq)]
struct TouchProvenance {
    session: String,
    xinput_id: u32,
    device_node: String,
    lifetime: String,
}

impl TouchProvenance {
    fn capture(observation: TouchObservation<'_>) -> Result<Self, CheckpointError> {
        if observation.session.trim().is_empty()
            || observation.xinput_id == 0
            || observation.device_node.trim().is_empty()
            || observation.lifetime.trim().is_empty()
        {
            return Err(CheckpointError::MissingProvenance);
        }
        Ok(Self {
            session: observation.session.to_owned(),
            xinput_id: observation.xinput_id,
            device_node: observation.device_node.to_owned(),
            lifetime: observation.lifetime.to_owned(),
        })
    }
}

/// In-memory record of caller-asserted setter outcomes and separate readbacks.
#[derive(Debug, Clone)]
pub struct TouchCheckpoint {
    preview: TouchRoutePreview,
    provenance: TouchProvenance,
    first: TouchProperty,
    state: CheckpointState,
    first_pending: bool,
    second_pending: bool,
    first_only_return_pending: bool,
    return_pending: Option<TouchProperty>,
}

impl TouchCheckpoint {
    /// Prepare only from a complete caller-supplied baseline matching the preview.
    /// Equality does not authenticate a session/device or authorize any setter.
    pub fn prepare(
        preview: TouchRoutePreview,
        first: TouchProperty,
        baseline: TouchObservation<'_>,
    ) -> Result<Self, CheckpointError> {
        let provenance = TouchProvenance::capture(baseline)?;
        if baseline.device != &preview.device_snapshot
            || baseline.outputs != preview.output_snapshots
        {
            return Err(CheckpointError::ChangedSnapshot);
        }
        if baseline.properties != preview.before {
            return Err(CheckpointError::EvidenceMismatch);
        }
        Ok(Self {
            preview,
            provenance,
            first,
            state: CheckpointState::Prepared,
            first_pending: false,
            second_pending: false,
            first_only_return_pending: false,
            return_pending: None,
        })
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

    /// Record the first-only return attempt before any external setter.
    /// An unacknowledged attempt remains uncertain; this performs no I/O.
    pub fn begin_first_only_return(&mut self) -> Result<(), CheckpointError> {
        if self.state != CheckpointState::FirstConfirmed {
            return Err(CheckpointError::InvalidTransition);
        }
        self.state = CheckpointState::Uncertain;
        self.first_only_return_pending = true;
        Ok(())
    }

    /// Confirm a first-only return only with explicit success and a separate,
    /// caller-supplied full-property readback equal to the saved baseline.
    /// Equality is not authentication or setter authorization; no I/O is performed.
    pub fn acknowledge_first_only_return(
        &mut self,
        success: bool,
        readback: Option<TouchProperties>,
    ) -> Result<(), CheckpointError> {
        if !self.first_only_return_pending {
            return Err(CheckpointError::InvalidTransition);
        }
        self.first_only_return_pending = false;
        if !success || readback != Some(self.preview.before) {
            return Err(CheckpointError::EvidenceMismatch);
        }
        self.state = CheckpointState::Returned;
        Ok(())
    }

    /// Record the calibration return attempt before any external setter.
    /// A missing acknowledgement leaves the checkpoint uncertain.
    pub fn begin_calibration_return(&mut self) -> Result<(), CheckpointError> {
        if self.state != CheckpointState::BothConfirmed {
            return Err(CheckpointError::InvalidTransition);
        }
        self.state = CheckpointState::Uncertain;
        self.return_pending = Some(TouchProperty::Calibration);
        Ok(())
    }

    /// Confirm calibration's return only with explicit success and a separate,
    /// caller-supplied full-property readback. No read is performed here.
    pub fn acknowledge_calibration_return(
        &mut self,
        success: bool,
        readback: Option<TouchProperties>,
    ) -> Result<(), CheckpointError> {
        if self.return_pending != Some(TouchProperty::Calibration) {
            return Err(CheckpointError::InvalidTransition);
        }
        self.return_pending = None;
        if !success || readback != Some(self.partial_return_properties()) {
            return Err(CheckpointError::EvidenceMismatch);
        }
        self.state = CheckpointState::PartialReturn;
        Ok(())
    }

    /// Record the remaining transformation return attempt before any external setter.
    /// A missing acknowledgement leaves the checkpoint uncertain.
    pub fn begin_transformation_return(&mut self) -> Result<(), CheckpointError> {
        if self.state != CheckpointState::PartialReturn {
            return Err(CheckpointError::InvalidTransition);
        }
        self.state = CheckpointState::Uncertain;
        self.return_pending = Some(TouchProperty::Transformation);
        Ok(())
    }

    /// Confirm the final return only with explicit success and a separate,
    /// caller-supplied full-property readback. No read is performed here.
    pub fn acknowledge_transformation_return(
        &mut self,
        success: bool,
        readback: Option<TouchProperties>,
    ) -> Result<(), CheckpointError> {
        if self.return_pending != Some(TouchProperty::Transformation) {
            return Err(CheckpointError::InvalidTransition);
        }
        self.return_pending = None;
        if !success || readback != Some(self.preview.before) {
            return Err(CheckpointError::EvidenceMismatch);
        }
        self.state = CheckpointState::Returned;
        Ok(())
    }

    fn partial_return_properties(&self) -> TouchProperties {
        TouchProperties {
            calibration: self.preview.before.calibration,
            transformation: self.preview.proposed.transformation,
        }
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

    /// Suggest only confirmed saved values if fresh, caller-supplied evidence
    /// matches the stored provenance and expected state. Equality is not
    /// authentication or write authorization; this method never reads or writes.
    pub fn suggest_return(
        &self,
        fresh: TouchObservation<'_>,
    ) -> Result<ReturnSuggestion, CheckpointError> {
        if !matches!(
            self.state,
            CheckpointState::FirstConfirmed
                | CheckpointState::BothConfirmed
                | CheckpointState::PartialReturn
        ) {
            return Err(CheckpointError::Unconfirmed);
        }
        let provenance = TouchProvenance::capture(fresh)?;
        if provenance != self.provenance {
            return Err(CheckpointError::ChangedProvenance);
        }
        let device = fresh.device;
        let outputs = fresh.outputs;
        let current = fresh.properties;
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
            CheckpointState::PartialReturn if current == self.partial_return_properties() => {
                Ok(ReturnSuggestion::First {
                    property: TouchProperty::Transformation,
                    value: self.preview.before.transformation,
                })
            }
            _ => Err(CheckpointError::EvidenceMismatch),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn observation<'a>(
        device: &'a TouchDevice,
        outputs: &'a [TouchOutput],
        properties: TouchProperties,
    ) -> TouchObservation<'a> {
        TouchObservation {
            session: "x11-session-a",
            xinput_id: 17,
            device_node: "/dev/input/event8",
            lifetime: "physical-kobject-a",
            device,
            outputs,
            properties,
        }
    }

    fn prepare_for_test(preview: TouchRoutePreview, first: TouchProperty) -> TouchCheckpoint {
        TouchCheckpoint::prepare(
            preview.clone(),
            first,
            observation(
                &preview.device_snapshot,
                &preview.output_snapshots,
                preview.before,
            ),
        )
        .unwrap()
    }

    trait SuggestForTest {
        fn suggest_for_test(
            &self,
            device: &TouchDevice,
            outputs: &[TouchOutput],
            properties: TouchProperties,
        ) -> Result<ReturnSuggestion, CheckpointError>;
    }

    impl SuggestForTest for TouchCheckpoint {
        fn suggest_for_test(
            &self,
            device: &TouchDevice,
            outputs: &[TouchOutput],
            properties: TouchProperties,
        ) -> Result<ReturnSuggestion, CheckpointError> {
            self.suggest_return(observation(device, outputs, properties))
        }
    }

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

    fn both_confirmed(preview: &TouchRoutePreview) -> TouchCheckpoint {
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(preview, TouchProperty::Calibration)))
            .unwrap();
        checkpoint.begin_second().unwrap();
        checkpoint
            .acknowledge_second(true, Some(preview.proposed))
            .unwrap();
        checkpoint
    }

    fn calibration_returned(preview: &TouchRoutePreview) -> TouchProperties {
        TouchProperties {
            calibration: preview.before.calibration,
            transformation: preview.proposed.transformation,
        }
    }

    #[test]
    fn preparation_rejects_missing_or_ambiguous_provenance() {
        let (preview, device, outputs) = fixture();
        let baseline = observation(&device, &outputs, preview.before);
        for invalid in [
            TouchObservation {
                session: "",
                ..baseline
            },
            TouchObservation {
                session: " \t ",
                ..baseline
            },
            TouchObservation {
                device_node: " \t ",
                ..baseline
            },
            TouchObservation {
                lifetime: " \t ",
                ..baseline
            },
            TouchObservation {
                xinput_id: 0,
                ..baseline
            },
            TouchObservation {
                device_node: "",
                ..baseline
            },
            TouchObservation {
                lifetime: "",
                ..baseline
            },
        ] {
            assert!(matches!(
                TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration, invalid),
                Err(CheckpointError::MissingProvenance)
            ));
        }
    }

    #[test]
    fn preparation_refuses_mismatched_device_layout_or_saved_matrices() {
        let (preview, device, outputs) = fixture();
        let baseline = observation(&device, &outputs, preview.before);
        let mut different_device = device.clone();
        different_device.product += 1;
        let mut reordered = outputs.clone();
        reordered.swap(0, 1);
        let mut extra = outputs.to_vec();
        extra.push(outputs[0].clone());
        let mut drifted = preview.before;
        drifted.transformation.0[5] += 0.1;
        for invalid in [
            TouchObservation {
                device: &different_device,
                ..baseline
            },
            TouchObservation {
                outputs: &reordered,
                ..baseline
            },
            TouchObservation {
                outputs: &extra,
                ..baseline
            },
        ] {
            assert!(matches!(
                TouchCheckpoint::prepare(preview.clone(), TouchProperty::Calibration, invalid),
                Err(CheckpointError::ChangedSnapshot)
            ));
        }
        assert!(matches!(
            TouchCheckpoint::prepare(
                preview,
                TouchProperty::Calibration,
                TouchObservation {
                    properties: drifted,
                    ..baseline
                },
            ),
            Err(CheckpointError::EvidenceMismatch)
        ));
    }

    #[test]
    fn fresh_observation_refuses_changed_or_missing_provenance_even_with_reused_id() {
        let (preview, device, outputs) = fixture();
        let checkpoint = both_confirmed(&preview);
        let fresh = observation(&device, &outputs, preview.proposed);
        assert_eq!(
            checkpoint.suggest_return(fresh),
            Ok(ReturnSuggestion::Both(preview.before))
        );
        for changed in [
            TouchObservation {
                session: "other-session",
                ..fresh
            },
            TouchObservation {
                xinput_id: 18,
                ..fresh
            },
            TouchObservation {
                device_node: "/dev/input/event9",
                ..fresh
            },
            TouchObservation {
                lifetime: "replacement",
                ..fresh
            },
        ] {
            assert_eq!(
                checkpoint.suggest_return(changed),
                Err(CheckpointError::ChangedProvenance)
            );
        }
        for missing in [
            TouchObservation {
                session: "",
                ..fresh
            },
            TouchObservation {
                xinput_id: 0,
                ..fresh
            },
            TouchObservation {
                device_node: "",
                ..fresh
            },
            TouchObservation {
                lifetime: "",
                ..fresh
            },
        ] {
            assert_eq!(
                checkpoint.suggest_return(missing),
                Err(CheckpointError::MissingProvenance)
            );
        }
    }

    #[test]
    fn fresh_observation_requires_exact_full_layout_device_and_state_matrices() {
        let (preview, device, outputs) = fixture();
        let checkpoint = both_confirmed(&preview);
        let fresh = observation(&device, &outputs, preview.proposed);
        let mut different_device = device.clone();
        different_device.product += 1;
        let mut reordered = outputs.clone();
        reordered.swap(0, 1);
        let mut extra = outputs.to_vec();
        extra.push(outputs[0].clone());
        for changed in [
            TouchObservation {
                device: &different_device,
                ..fresh
            },
            TouchObservation {
                outputs: &reordered,
                ..fresh
            },
            TouchObservation {
                outputs: &extra,
                ..fresh
            },
        ] {
            assert_eq!(
                checkpoint.suggest_return(changed),
                Err(CheckpointError::ChangedSnapshot)
            );
        }
        let mut drifted = preview.proposed;
        drifted.calibration.0[5] += 0.1;
        assert_eq!(
            checkpoint.suggest_return(TouchObservation {
                properties: drifted,
                ..fresh
            }),
            Err(CheckpointError::EvidenceMismatch)
        );
    }

    #[test]
    fn prepared_without_first_attempt_cannot_accept_readback_as_acknowledgement() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        assert_eq!(
            checkpoint.acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration))),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(checkpoint.state(), CheckpointState::Prepared);
        assert_eq!(
            checkpoint.suggest_for_test(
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
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        let restarted = checkpoint.clone();
        assert_eq!(restarted.state(), CheckpointState::Uncertain);
        assert_eq!(
            restarted.suggest_for_test(
                &device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            restarted.suggest_for_test(&device, &outputs, preview.proposed),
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
            let mut checkpoint = prepare_for_test(preview.clone(), first);
            assert_eq!(checkpoint.state(), CheckpointState::Prepared);
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, half(&preview, first)),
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
                checkpoint.suggest_for_test(&device, &outputs, half(&preview, first)),
                Ok(ReturnSuggestion::First {
                    property: first,
                    value: saved
                })
            );
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
                Err(CheckpointError::EvidenceMismatch)
            );
        }
    }

    #[test]
    fn first_only_return_for_either_property_requires_separate_full_readback() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let (preview, device, outputs) = fixture();
            let mut checkpoint = prepare_for_test(preview.clone(), first);
            assert_eq!(
                checkpoint.begin_first_only_return(),
                Err(CheckpointError::InvalidTransition)
            );
            checkpoint.begin_first().unwrap();
            checkpoint
                .acknowledge_first(true, Some(half(&preview, first)))
                .unwrap();
            assert_eq!(
                checkpoint.acknowledge_first_only_return(true, Some(preview.before)),
                Err(CheckpointError::InvalidTransition)
            );
            assert!(
                matches!(checkpoint.suggest_for_test(&device, &outputs, half(&preview, first)), Ok(ReturnSuggestion::First { property, .. }) if property == first)
            );
            checkpoint.begin_first_only_return().unwrap();
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.begin_first_only_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint.begin_second(),
                Err(CheckpointError::InvalidTransition)
            );
            let pending_clone = checkpoint.clone();
            assert_eq!(pending_clone.state(), CheckpointState::Uncertain);
            for current in [half(&preview, first), preview.before] {
                assert_eq!(
                    pending_clone.suggest_for_test(&device, &outputs, current),
                    Err(CheckpointError::Unconfirmed)
                );
            }
            checkpoint
                .acknowledge_first_only_return(true, Some(preview.before))
                .unwrap();
            assert_eq!(checkpoint.state(), CheckpointState::Returned);
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, preview.before),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.begin_first_only_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint.acknowledge_first_only_return(true, Some(preview.before)),
                Err(CheckpointError::InvalidTransition)
            );
        }
    }

    #[test]
    fn first_only_return_missing_failed_or_wrong_readback_never_allows_blind_retry() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let (preview, device, outputs) = fixture();
            for (success, readback) in [
                (false, Some(preview.before)),
                (true, None),
                (true, Some(half(&preview, first))),
                (true, Some(preview.proposed)),
            ] {
                let mut checkpoint = prepare_for_test(preview.clone(), first);
                checkpoint.begin_first().unwrap();
                checkpoint
                    .acknowledge_first(true, Some(half(&preview, first)))
                    .unwrap();
                checkpoint.begin_first_only_return().unwrap();
                assert_eq!(
                    checkpoint.acknowledge_first_only_return(success, readback),
                    Err(CheckpointError::EvidenceMismatch)
                );
                assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
                for current in [half(&preview, first), preview.before] {
                    assert_eq!(
                        checkpoint.suggest_for_test(&device, &outputs, current),
                        Err(CheckpointError::Unconfirmed)
                    );
                }
                assert_eq!(
                    checkpoint.begin_first_only_return(),
                    Err(CheckpointError::InvalidTransition)
                );
                assert_eq!(
                    checkpoint.acknowledge_first_only_return(true, Some(preview.before)),
                    Err(CheckpointError::InvalidTransition)
                );
                assert_eq!(
                    checkpoint.begin_second(),
                    Err(CheckpointError::InvalidTransition)
                );
            }
        }
    }

    #[test]
    fn second_timeout_after_applied_is_uncertain_even_when_current_matches_proposal() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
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
            checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
    }

    #[test]
    fn missing_second_acknowledgement_stays_uncertain_even_with_matching_values() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        checkpoint.begin_second().unwrap();
        let restarted = checkpoint.clone();
        assert_eq!(restarted.state(), CheckpointState::Uncertain);
        assert_eq!(
            restarted.suggest_for_test(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            restarted.suggest_for_test(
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
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        checkpoint.begin_first().unwrap();
        checkpoint
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        let mut different_device = device.clone();
        different_device.product += 1;
        assert_eq!(
            checkpoint.suggest_for_test(
                &different_device,
                &outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::ChangedSnapshot)
        );
        let mut different_outputs = outputs.clone();
        different_outputs[1].y += 1;
        assert_eq!(
            checkpoint.suggest_for_test(
                &device,
                &different_outputs,
                half(&preview, TouchProperty::Calibration)
            ),
            Err(CheckpointError::ChangedSnapshot)
        );
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, preview.before),
            Err(CheckpointError::EvidenceMismatch)
        );
    }

    #[test]
    fn clone_for_fake_restart_preserves_stage_but_adds_no_evidence() {
        let (preview, device, outputs) = fixture();
        let mut original = prepare_for_test(preview.clone(), TouchProperty::Calibration);
        original.begin_first().unwrap();
        original
            .acknowledge_first(true, Some(half(&preview, TouchProperty::Calibration)))
            .unwrap();
        let restarted = original.clone();
        assert_eq!(restarted.state(), CheckpointState::FirstConfirmed);
        assert!(matches!(
            restarted.suggest_for_test(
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
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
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
            checkpoint.suggest_for_test(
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
        let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Transformation);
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
            checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
            Ok(ReturnSuggestion::Both(preview.before))
        );
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, preview.before),
            Err(CheckpointError::EvidenceMismatch)
        );
    }

    #[test]
    fn two_confirmed_return_steps_require_full_readbacks_in_order() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = both_confirmed(&preview);
        assert_eq!(
            checkpoint.acknowledge_calibration_return(true, Some(calibration_returned(&preview))),
            Err(CheckpointError::InvalidTransition)
        );
        checkpoint.begin_calibration_return().unwrap();
        assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
            Err(CheckpointError::Unconfirmed)
        );
        checkpoint
            .acknowledge_calibration_return(true, Some(calibration_returned(&preview)))
            .unwrap();
        assert_eq!(checkpoint.state(), CheckpointState::PartialReturn);
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, calibration_returned(&preview)),
            Ok(ReturnSuggestion::First {
                property: TouchProperty::Transformation,
                value: preview.before.transformation
            })
        );
        checkpoint.begin_transformation_return().unwrap();
        assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, preview.before),
            Err(CheckpointError::Unconfirmed)
        );
        checkpoint
            .acknowledge_transformation_return(true, Some(preview.before))
            .unwrap();
        assert_eq!(checkpoint.state(), CheckpointState::Returned);
        assert_eq!(
            checkpoint.suggest_for_test(&device, &outputs, preview.before),
            Err(CheckpointError::Unconfirmed)
        );
        assert_eq!(
            checkpoint.begin_calibration_return(),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(
            checkpoint.begin_transformation_return(),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(
            checkpoint.acknowledge_transformation_return(true, Some(preview.before)),
            Err(CheckpointError::InvalidTransition)
        );
    }

    #[test]
    fn partial_return_clone_needs_exact_fresh_evidence_to_suggest_continuation() {
        let (preview, device, outputs) = fixture();
        let mut checkpoint = both_confirmed(&preview);
        checkpoint.begin_calibration_return().unwrap();
        checkpoint
            .acknowledge_calibration_return(true, Some(calibration_returned(&preview)))
            .unwrap();
        let restarted = checkpoint.clone();
        let partial = calibration_returned(&preview);
        assert_eq!(
            restarted.suggest_for_test(&device, &outputs, partial),
            Ok(ReturnSuggestion::First {
                property: TouchProperty::Transformation,
                value: preview.before.transformation
            })
        );
        let mut changed_device = device.clone();
        changed_device.product += 1;
        assert_eq!(
            restarted.suggest_for_test(&changed_device, &outputs, partial),
            Err(CheckpointError::ChangedSnapshot)
        );
        let mut changed_outputs = outputs.clone();
        changed_outputs[0].y += 1;
        assert_eq!(
            restarted.suggest_for_test(&device, &changed_outputs, partial),
            Err(CheckpointError::ChangedSnapshot)
        );
        let mut drifted = partial;
        drifted.transformation.0[5] += 0.1;
        for current in [preview.before, preview.proposed, drifted] {
            assert_eq!(
                restarted.suggest_for_test(&device, &outputs, current),
                Err(CheckpointError::EvidenceMismatch)
            );
        }
        assert_eq!(
            checkpoint.begin_calibration_return(),
            Err(CheckpointError::InvalidTransition)
        );
        assert_eq!(
            checkpoint.acknowledge_calibration_return(true, Some(partial)),
            Err(CheckpointError::InvalidTransition)
        );
    }

    #[test]
    fn missing_or_failed_calibration_return_evidence_blocks_all_retries() {
        let (preview, device, outputs) = fixture();
        for (success, readback) in [
            (false, Some(calibration_returned(&preview))),
            (true, None),
            (true, Some(preview.before)),
            (true, Some(preview.proposed)),
        ] {
            let mut checkpoint = both_confirmed(&preview);
            checkpoint.begin_calibration_return().unwrap();
            let interrupted = checkpoint.clone();
            assert_eq!(interrupted.state(), CheckpointState::Uncertain);
            assert_eq!(
                interrupted.suggest_for_test(&device, &outputs, calibration_returned(&preview)),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.begin_calibration_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint.acknowledge_calibration_return(success, readback),
                Err(CheckpointError::EvidenceMismatch)
            );
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, calibration_returned(&preview)),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.begin_calibration_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint.begin_transformation_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint
                    .acknowledge_calibration_return(true, Some(calibration_returned(&preview))),
                Err(CheckpointError::InvalidTransition)
            );
        }
    }

    #[test]
    fn missing_or_failed_transformation_return_evidence_blocks_all_retries() {
        let (preview, device, outputs) = fixture();
        for (success, readback) in [
            (false, Some(preview.before)),
            (true, None),
            (true, Some(calibration_returned(&preview))),
            (true, Some(preview.proposed)),
        ] {
            let mut checkpoint = both_confirmed(&preview);
            assert_eq!(
                checkpoint.begin_transformation_return(),
                Err(CheckpointError::InvalidTransition)
            );
            checkpoint.begin_calibration_return().unwrap();
            checkpoint
                .acknowledge_calibration_return(true, Some(calibration_returned(&preview)))
                .unwrap();
            assert_eq!(
                checkpoint.acknowledge_transformation_return(true, Some(preview.before)),
                Err(CheckpointError::InvalidTransition)
            );
            checkpoint.begin_transformation_return().unwrap();
            let interrupted = checkpoint.clone();
            assert_eq!(interrupted.state(), CheckpointState::Uncertain);
            assert_eq!(
                interrupted.suggest_for_test(&device, &outputs, preview.before),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.acknowledge_transformation_return(success, readback),
                Err(CheckpointError::EvidenceMismatch)
            );
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, calibration_returned(&preview)),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.suggest_for_test(&device, &outputs, preview.before),
                Err(CheckpointError::Unconfirmed)
            );
            assert_eq!(
                checkpoint.begin_transformation_return(),
                Err(CheckpointError::InvalidTransition)
            );
            assert_eq!(
                checkpoint.acknowledge_transformation_return(true, Some(preview.before)),
                Err(CheckpointError::InvalidTransition)
            );
        }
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
            let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
            checkpoint.begin_first().unwrap();
            assert_eq!(
                checkpoint.acknowledge_first(success, evidence),
                Err(CheckpointError::EvidenceMismatch)
            );
            assert_eq!(checkpoint.state(), CheckpointState::Uncertain);
            assert_eq!(
                checkpoint.suggest_for_test(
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
            let mut checkpoint = prepare_for_test(preview.clone(), TouchProperty::Calibration);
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
                checkpoint.suggest_for_test(&device, &outputs, preview.proposed),
                Err(CheckpointError::Unconfirmed)
            );
        }
    }
}
