//! Pure inspection of caller-supplied transition evidence. No filesystem or replay authority.

use super::checkpoint::{CheckpointState, TouchCheckpoint};
use super::typed_record::PreparedRecord;
use super::{TouchMatrix, TouchObservation, TouchProperties, TouchRoutePreview, valid_matrix};

const MAGIC: &[u8] = b"TOUCH-STEP\0";
const VERSION: u8 = 1;
const HEADER_BYTES: usize = MAGIC.len() + 3;
/// Maximum number of transitions in either supported inert return branch.
pub const MAX_HISTORY_ENTRIES: usize = 8;
/// Fixed upper bound: header, completion byte and two nine-value f64 matrices.
pub const MAX_ENTRY_BYTES: usize = HEADER_BYTES + 1 + 18 * 8;

/// Caller-asserted completion and full readback; neither is authenticated or fresh.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Acknowledgement {
    pub completed: bool,
    pub readback: TouchProperties,
}

/// One proposed intent or caller-asserted acknowledgement; never an action.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Transition {
    BeginFirst,
    AcknowledgeFirst(Acknowledgement),
    BeginSecond,
    AcknowledgeSecond(Acknowledgement),
    BeginFirstOnlyReturn,
    AcknowledgeFirstOnlyReturn(Acknowledgement),
    BeginCalibrationReturn,
    AcknowledgeCalibrationReturn(Acknowledgement),
    BeginTransformationReturn,
    AcknowledgeTransformationReturn(Acknowledgement),
}

/// A bounded numbered entry in a caller-supplied history, not a filesystem entry.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TransitionRecord {
    pub sequence: u8,
    pub transition: Transition,
}

impl TransitionRecord {
    /// Encode canonical little-endian evidence. False completion is representable
    /// but is always rejected by history inspection as an acknowledgement.
    pub fn encode(self) -> Result<Vec<u8>, HistoryError> {
        if !(1..=MAX_HISTORY_ENTRIES as u8).contains(&self.sequence) {
            return Err(HistoryError::InvalidSequence);
        }
        let (tag, acknowledgement) = match self.transition {
            Transition::BeginFirst => (1, None),
            Transition::AcknowledgeFirst(ack) => (2, Some(ack)),
            Transition::BeginSecond => (3, None),
            Transition::AcknowledgeSecond(ack) => (4, Some(ack)),
            Transition::BeginFirstOnlyReturn => (5, None),
            Transition::AcknowledgeFirstOnlyReturn(ack) => (6, Some(ack)),
            Transition::BeginCalibrationReturn => (7, None),
            Transition::AcknowledgeCalibrationReturn(ack) => (8, Some(ack)),
            Transition::BeginTransformationReturn => (9, None),
            Transition::AcknowledgeTransformationReturn(ack) => (10, Some(ack)),
        };
        let mut bytes = Vec::with_capacity(MAX_ENTRY_BYTES);
        bytes.extend_from_slice(MAGIC);
        bytes.extend_from_slice(&[VERSION, self.sequence, tag]);
        if let Some(ack) = acknowledgement {
            bytes.push(u8::from(ack.completed));
            for matrix in [ack.readback.calibration, ack.readback.transformation] {
                if !valid_matrix(matrix) {
                    return Err(HistoryError::Malformed);
                }
                for value in matrix.0 {
                    bytes.extend_from_slice(&value.to_bits().to_le_bytes());
                }
            }
        }
        Ok(bytes)
    }

    /// Decode exactly one bounded entry; reject unknown tags/versions or trailing bytes.
    pub fn decode(bytes: &[u8]) -> Result<Self, HistoryError> {
        if bytes.len() < HEADER_BYTES || bytes.len() > MAX_ENTRY_BYTES || !bytes.starts_with(MAGIC)
        {
            return Err(HistoryError::Malformed);
        }
        if bytes[MAGIC.len()] != VERSION {
            return Err(HistoryError::UnknownVersion);
        }
        let sequence = bytes[MAGIC.len() + 1];
        if !(1..=MAX_HISTORY_ENTRIES as u8).contains(&sequence) {
            return Err(HistoryError::InvalidSequence);
        }
        let tag = bytes[MAGIC.len() + 2];
        let payload = &bytes[HEADER_BYTES..];
        if matches!(tag, 1 | 3 | 5 | 7 | 9) && !payload.is_empty() {
            return Err(HistoryError::Malformed);
        }
        let transition = match tag {
            1 => Transition::BeginFirst,
            2 => Transition::AcknowledgeFirst(decode_ack(payload)?),
            3 => Transition::BeginSecond,
            4 => Transition::AcknowledgeSecond(decode_ack(payload)?),
            5 => Transition::BeginFirstOnlyReturn,
            6 => Transition::AcknowledgeFirstOnlyReturn(decode_ack(payload)?),
            7 => Transition::BeginCalibrationReturn,
            8 => Transition::AcknowledgeCalibrationReturn(decode_ack(payload)?),
            9 => Transition::BeginTransformationReturn,
            10 => Transition::AcknowledgeTransformationReturn(decode_ack(payload)?),
            _ => return Err(HistoryError::Malformed),
        };
        Ok(Self {
            sequence,
            transition,
        })
    }
}

fn decode_ack(payload: &[u8]) -> Result<Acknowledgement, HistoryError> {
    if payload.len() != MAX_ENTRY_BYTES - HEADER_BYTES {
        return Err(HistoryError::Malformed);
    }
    let completed = match payload[0] {
        0 => false,
        1 => true,
        _ => return Err(HistoryError::Malformed),
    };
    let mut values = [0.0; 18];
    for (value, chunk) in values.iter_mut().zip(payload[1..].chunks_exact(8)) {
        let bits = u64::from_le_bytes(chunk.try_into().map_err(|_| HistoryError::Malformed)?);
        *value = f64::from_bits(bits);
    }
    let readback = TouchProperties {
        calibration: TouchMatrix(std::array::from_fn(|i| values[i])),
        transformation: TouchMatrix(std::array::from_fn(|i| values[9 + i])),
    };
    if !valid_matrix(readback.calibration) || !valid_matrix(readback.transformation) {
        return Err(HistoryError::Malformed);
    }
    Ok(Acknowledgement {
        completed,
        readback,
    })
}

/// A refusal to interpret an entire caller-supplied transition history.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HistoryError {
    Malformed,
    UnknownVersion,
    InvalidSequence,
    InvalidTransition,
}

/// Inspect the whole supplied sequence, never a filesystem or trusted checkpoint.
/// A valid pending-intent prefix is `Uncertain`; an invalid entry rejects the
/// whole input. Even a confirmed state grants no append, resume, write or return
/// authority and proves neither history completeness nor readback freshness.
pub fn inspect_history(
    prepared: &PreparedRecord,
    entries: &[&[u8]],
) -> Result<CheckpointState, HistoryError> {
    if entries.len() > MAX_HISTORY_ENTRIES {
        return Err(HistoryError::InvalidSequence);
    }
    prepared.encode().map_err(|_| HistoryError::Malformed)?;
    let preview = TouchRoutePreview {
        device_name: prepared.device_snapshot.name.clone(),
        output_name: prepared.output_name.clone(),
        device_snapshot: prepared.device_snapshot.clone(),
        output_snapshots: prepared.output_snapshots.clone(),
        before: prepared.before,
        proposed: prepared.proposed,
    };
    let baseline = TouchObservation {
        session: &prepared.session,
        xinput_id: prepared.xinput_id,
        device_node: &prepared.device_node,
        lifetime: &prepared.lifetime,
        device: &prepared.device_snapshot,
        outputs: &prepared.output_snapshots,
        properties: prepared.before,
    };
    let mut checkpoint = TouchCheckpoint::prepare(preview, prepared.first, baseline)
        .map_err(|_| HistoryError::Malformed)?;
    for (index, bytes) in entries.iter().enumerate() {
        let record = TransitionRecord::decode(bytes)?;
        if usize::from(record.sequence) != index + 1 {
            return Err(HistoryError::InvalidSequence);
        }
        let result = match record.transition {
            Transition::BeginFirst => checkpoint.begin_first(),
            Transition::AcknowledgeFirst(ack) => {
                checkpoint.acknowledge_first(ack.completed, Some(ack.readback))
            }
            Transition::BeginSecond => checkpoint.begin_second(),
            Transition::AcknowledgeSecond(ack) => {
                checkpoint.acknowledge_second(ack.completed, Some(ack.readback))
            }
            Transition::BeginFirstOnlyReturn => checkpoint.begin_first_only_return(),
            Transition::AcknowledgeFirstOnlyReturn(ack) => {
                checkpoint.acknowledge_first_only_return(ack.completed, Some(ack.readback))
            }
            Transition::BeginCalibrationReturn => checkpoint.begin_calibration_return(),
            Transition::AcknowledgeCalibrationReturn(ack) => {
                checkpoint.acknowledge_calibration_return(ack.completed, Some(ack.readback))
            }
            Transition::BeginTransformationReturn => checkpoint.begin_transformation_return(),
            Transition::AcknowledgeTransformationReturn(ack) => {
                checkpoint.acknowledge_transformation_return(ack.completed, Some(ack.readback))
            }
        };
        result.map_err(|_| HistoryError::InvalidTransition)?;
    }
    Ok(checkpoint.state())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::touch_routing::{
        TouchDevice, TouchMatrix, TouchOutput, TouchProperties, TouchProperty,
    };

    fn prepared(first: TouchProperty) -> PreparedRecord {
        let upper = TouchOutput {
            name: "eDP".into(),
            connected: true,
            enabled: true,
            x: 0,
            y: 0,
            width: 1920,
            height: 1080,
            scale: 1.0,
            rotation: 1,
        };
        let mut lower = upper.clone();
        lower.name = "DisplayPort-0".into();
        lower.y = 1080;
        let before = TouchProperties {
            calibration: TouchMatrix::IDENTITY,
            transformation: TouchMatrix::IDENTITY,
        };
        PreparedRecord {
            session: "caller-session".into(),
            xinput_id: 17,
            device_node: "/dev/input/event9".into(),
            lifetime: "caller-lifetime".into(),
            device_snapshot: TouchDevice {
                name: "ELAN".into(),
                vendor: 1,
                product: 2,
                physical: true,
                finger: true,
            },
            output_snapshots: [upper, lower],
            output_name: "eDP".into(),
            first,
            before,
            proposed: TouchProperties {
                calibration: TouchMatrix([0.5, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]),
                transformation: TouchMatrix([1.0, 0.0, 0.0, 0.0, 0.5, 0.5, 0.0, 0.0, 1.0]),
            },
        }
    }

    fn ack(readback: TouchProperties) -> Acknowledgement {
        Acknowledgement {
            completed: true,
            readback,
        }
    }

    fn branches(prepared: &PreparedRecord) -> [Vec<Transition>; 2] {
        let half = match prepared.first {
            TouchProperty::Calibration => TouchProperties {
                calibration: prepared.proposed.calibration,
                transformation: prepared.before.transformation,
            },
            TouchProperty::Transformation => TouchProperties {
                calibration: prepared.before.calibration,
                transformation: prepared.proposed.transformation,
            },
        };
        [
            vec![
                Transition::BeginFirst,
                Transition::AcknowledgeFirst(ack(half)),
                Transition::BeginSecond,
                Transition::AcknowledgeSecond(ack(prepared.proposed)),
                Transition::BeginCalibrationReturn,
                Transition::AcknowledgeCalibrationReturn(ack(TouchProperties {
                    calibration: prepared.before.calibration,
                    transformation: prepared.proposed.transformation,
                })),
                Transition::BeginTransformationReturn,
                Transition::AcknowledgeTransformationReturn(ack(prepared.before)),
            ],
            vec![
                Transition::BeginFirst,
                Transition::AcknowledgeFirst(ack(half)),
                Transition::BeginFirstOnlyReturn,
                Transition::AcknowledgeFirstOnlyReturn(ack(prepared.before)),
            ],
        ]
    }

    fn encode(events: &[Transition]) -> Vec<Vec<u8>> {
        events
            .iter()
            .enumerate()
            .map(|(index, transition)| {
                TransitionRecord {
                    sequence: (index + 1) as u8,
                    transition: *transition,
                }
                .encode()
                .unwrap()
            })
            .collect()
    }

    fn inspect(
        prepared: &PreparedRecord,
        entries: &[Vec<u8>],
    ) -> Result<CheckpointState, HistoryError> {
        inspect_history(
            prepared,
            &entries.iter().map(Vec::as_slice).collect::<Vec<_>>(),
        )
    }

    #[test]
    fn all_valid_prefixes_are_advisory_including_unresolved_intents() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let prepared = prepared(first);
            let [full, first_only] = branches(&prepared);
            for (events, expected) in [
                (
                    full,
                    vec![
                        CheckpointState::Prepared,
                        CheckpointState::Uncertain,
                        CheckpointState::FirstConfirmed,
                        CheckpointState::Uncertain,
                        CheckpointState::BothConfirmed,
                        CheckpointState::Uncertain,
                        CheckpointState::PartialReturn,
                        CheckpointState::Uncertain,
                        CheckpointState::Returned,
                    ],
                ),
                (
                    first_only,
                    vec![
                        CheckpointState::Prepared,
                        CheckpointState::Uncertain,
                        CheckpointState::FirstConfirmed,
                        CheckpointState::Uncertain,
                        CheckpointState::Returned,
                    ],
                ),
            ] {
                let entries = encode(&events);
                for (length, state) in expected.iter().enumerate() {
                    assert_eq!(inspect(&prepared, &entries[..length]), Ok(*state));
                }
            }
        }
    }

    #[test]
    fn every_failed_or_mismatched_acknowledgement_rejects_the_whole_history() {
        for first in [TouchProperty::Calibration, TouchProperty::Transformation] {
            let prepared = prepared(first);
            for branch in branches(&prepared) {
                for index in (1..branch.len()).step_by(2) {
                    for mutation in 0..3 {
                        let mut events = branch[..=index].to_vec();
                        let acknowledgement = match &mut events[index] {
                            Transition::AcknowledgeFirst(ack)
                            | Transition::AcknowledgeSecond(ack)
                            | Transition::AcknowledgeFirstOnlyReturn(ack)
                            | Transition::AcknowledgeCalibrationReturn(ack)
                            | Transition::AcknowledgeTransformationReturn(ack) => ack,
                            _ => panic!("expected acknowledgement"),
                        };
                        match mutation {
                            0 => acknowledgement.completed = false,
                            1 => acknowledgement.readback.calibration.0[0] = 0.75,
                            _ => acknowledgement.readback.transformation.0[0] = 0.75,
                        }
                        assert_eq!(
                            inspect(&prepared, &encode(&events)),
                            Err(HistoryError::InvalidTransition)
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn gaps_reordering_duplicates_extra_entries_and_wrong_branches_are_refused() {
        let prepared = prepared(TouchProperty::Transformation);
        let [full, mut first_only] = branches(&prepared);
        let entries = encode(&full);
        let mut gap = entries[..2].to_vec();
        gap[1][MAGIC.len() + 1] = 3;
        assert_eq!(inspect(&prepared, &gap), Err(HistoryError::InvalidSequence));
        gap.swap(0, 1);
        assert_eq!(inspect(&prepared, &gap), Err(HistoryError::InvalidSequence));
        let duplicate = vec![entries[0].clone(), entries[0].clone()];
        assert_eq!(
            inspect(&prepared, &duplicate),
            Err(HistoryError::InvalidSequence)
        );
        let mut extra = entries.clone();
        extra.push(entries[0].clone());
        assert_eq!(
            inspect(&prepared, &extra),
            Err(HistoryError::InvalidSequence)
        );
        for events in [
            vec![Transition::AcknowledgeFirst(ack(prepared.before))],
            vec![Transition::BeginFirst, Transition::BeginFirst],
            vec![full[0], full[1], Transition::BeginCalibrationReturn],
        ] {
            assert_eq!(
                inspect(&prepared, &encode(&events)),
                Err(HistoryError::InvalidTransition)
            );
        }
        first_only.push(Transition::BeginSecond);
        assert_eq!(
            inspect(&prepared, &encode(&first_only)),
            Err(HistoryError::InvalidTransition)
        );
    }

    #[test]
    fn wire_format_is_canonical_bounded_and_distinct_from_the_filesystem_marker() {
        let prepared = prepared(TouchProperty::Transformation);
        let [full, first_only] = branches(&prepared);
        for (events, tags) in [
            (full, vec![1, 2, 3, 4, 7, 8, 9, 10]),
            (first_only, vec![1, 2, 5, 6]),
        ] {
            for (index, transition) in events.iter().enumerate() {
                let record = TransitionRecord {
                    sequence: (index + 1) as u8,
                    transition: *transition,
                };
                let bytes = record.encode().unwrap();
                assert_eq!(bytes[MAGIC.len() + 2], tags[index]);
                assert_eq!(
                    bytes.len(),
                    if index % 2 == 0 {
                        HEADER_BYTES
                    } else {
                        MAX_ENTRY_BYTES
                    }
                );
                assert!(bytes.len() < 200);
                assert_eq!(TransitionRecord::decode(&bytes), Ok(record));
                for end in 0..bytes.len() {
                    assert!(
                        TransitionRecord::decode(&bytes[..end]).is_err(),
                        "truncation at {end}"
                    );
                }
                let mut extra = bytes;
                extra.push(0);
                assert!(TransitionRecord::decode(&extra).is_err());
            }
        }
        let begin = TransitionRecord {
            sequence: 1,
            transition: Transition::BeginFirst,
        }
        .encode()
        .unwrap();
        assert_eq!(begin, b"TOUCH-STEP\0\x01\x01\x01");
        assert_ne!(begin, b"TOUCH-J10-BEGIN-FIRST\0\x01");
        let acknowledgement = TransitionRecord {
            sequence: 2,
            transition: Transition::AcknowledgeFirst(ack(prepared.proposed)),
        }
        .encode()
        .unwrap();
        let mut golden_ack = b"TOUCH-STEP\0\x01\x02\x02\x01".to_vec();
        for value in [
            0.5_f64, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.5, 0.5, 0.0,
            0.0, 1.0,
        ] {
            golden_ack.extend_from_slice(&value.to_bits().to_le_bytes());
        }
        assert_eq!(acknowledgement, golden_ack);
    }

    #[test]
    fn malformed_wire_fields_and_directly_constructed_values_are_refused() {
        let prepared = prepared(TouchProperty::Transformation);
        let bytes = encode(&branches(&prepared)[0]);
        for (offset, value, error) in [
            (0, 0, HistoryError::Malformed),
            (MAGIC.len(), 2, HistoryError::UnknownVersion),
            (MAGIC.len() + 1, 0, HistoryError::InvalidSequence),
            (MAGIC.len() + 1, 9, HistoryError::InvalidSequence),
            (MAGIC.len() + 2, 255, HistoryError::Malformed),
            (HEADER_BYTES, 2, HistoryError::Malformed),
        ] {
            let mut corrupted = bytes[1].clone();
            corrupted[offset] = value;
            assert_eq!(TransitionRecord::decode(&corrupted), Err(error));
        }
        let mut bad_readback = ack(prepared.before);
        bad_readback.readback.calibration.0[0] = f64::NAN;
        assert_eq!(
            TransitionRecord {
                sequence: 2,
                transition: Transition::AcknowledgeFirst(bad_readback)
            }
            .encode(),
            Err(HistoryError::Malformed)
        );
        let mut corrupted = bytes[1].clone();
        corrupted[HEADER_BYTES + 1..HEADER_BYTES + 9]
            .copy_from_slice(&f64::NAN.to_bits().to_le_bytes());
        assert_eq!(
            TransitionRecord::decode(&corrupted),
            Err(HistoryError::Malformed)
        );
        assert_eq!(
            TransitionRecord {
                sequence: 0,
                transition: Transition::BeginFirst
            }
            .encode(),
            Err(HistoryError::InvalidSequence)
        );
        assert_eq!(
            TransitionRecord::decode(&[0; MAX_ENTRY_BYTES + 1]),
            Err(HistoryError::Malformed)
        );
        let mut invalid = prepared;
        invalid.output_snapshots[0].scale = 0.0;
        assert_eq!(inspect_history(&invalid, &[]), Err(HistoryError::Malformed));
    }

    #[test]
    fn empty_caller_history_reports_prepared_without_any_action() {
        assert_eq!(
            inspect_history(&prepared(TouchProperty::Transformation), &[]),
            Ok(CheckpointState::Prepared)
        );
    }
}
