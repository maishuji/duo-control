//! Versioned prepared-only evidence for a hypothetical touch trial.
//! This is not an authenticated session/device identity or recovery instruction.

use super::checkpoint::TouchCheckpoint;
use super::journal_owner::LockedJournal;
use super::{
    TouchMatrix, TouchObservation, TouchProperties, TouchProperty, TouchRoutePreview, valid_matrix,
};
use std::io;

const MAGIC: &[u8] = b"TOUCH-TYPED\0";
const VERSION: u8 = 1;
const PREPARED: u8 = 1;
const MAX_LABEL: usize = 256;

/// Caller-supplied, prepared-only evidence. It cannot represent a setter attempt
/// or confirmation, and carries no authority to replay saved property values.
#[derive(Debug, Clone, PartialEq)]
pub struct PreparedRecord {
    pub session: String,
    pub xinput_id: u32,
    pub device_node: String,
    pub lifetime: String,
    pub first: TouchProperty,
    pub before: TouchProperties,
    pub proposed: TouchProperties,
}

/// A refusal to interpret typed evidence, including missing or ambiguous bytes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RecordError {
    Malformed,
    UnknownVersion,
}

impl PreparedRecord {
    /// Capture a validated in-memory prepared trial from caller-supplied data.
    /// The record is deliberately incomplete: it does not persist device/output
    /// snapshots, authenticate labels, or support post-preparation transitions.
    pub fn capture(
        preview: TouchRoutePreview,
        first: TouchProperty,
        baseline: TouchObservation<'_>,
    ) -> Result<Self, RecordError> {
        TouchCheckpoint::prepare(preview.clone(), first, baseline)
            .map_err(|_| RecordError::Malformed)?;
        let record = Self {
            session: baseline.session.to_owned(),
            xinput_id: baseline.xinput_id,
            device_node: baseline.device_node.to_owned(),
            lifetime: baseline.lifetime.to_owned(),
            first,
            before: preview.before,
            proposed: preview.proposed,
        };
        record.encode()?;
        Ok(record)
    }

    /// Encode one bounded, versioned prepared payload; reject invalid fields.
    pub fn encode(&self) -> Result<Vec<u8>, RecordError> {
        if self.xinput_id == 0 {
            return Err(RecordError::Malformed);
        }
        let mut bytes = Vec::with_capacity(3 * MAX_LABEL + 320);
        bytes.extend_from_slice(MAGIC);
        bytes.extend_from_slice(&[
            VERSION,
            PREPARED,
            match self.first {
                TouchProperty::Calibration => 1,
                TouchProperty::Transformation => 2,
            },
        ]);
        bytes.extend_from_slice(&self.xinput_id.to_le_bytes());
        push_label(&mut bytes, &self.session)?;
        push_label(&mut bytes, &self.device_node)?;
        push_label(&mut bytes, &self.lifetime)?;
        for properties in [self.before, self.proposed] {
            for matrix in [properties.calibration, properties.transformation] {
                if !valid_matrix(matrix) {
                    return Err(RecordError::Malformed);
                }
                for value in matrix.0 {
                    bytes.extend_from_slice(&value.to_bits().to_le_bytes());
                }
            }
        }
        Ok(bytes)
    }

    /// Parse exactly one prepared payload; never infer a return action from it.
    pub fn decode(bytes: &[u8]) -> Result<Self, RecordError> {
        let mut reader = Reader { bytes };
        if reader.take(MAGIC.len())? != MAGIC {
            return Err(RecordError::Malformed);
        }
        if reader.take(1)?[0] != VERSION {
            return Err(RecordError::UnknownVersion);
        }
        if reader.take(1)?[0] != PREPARED {
            return Err(RecordError::Malformed);
        }
        let first = match reader.take(1)?[0] {
            1 => TouchProperty::Calibration,
            2 => TouchProperty::Transformation,
            _ => return Err(RecordError::Malformed),
        };
        let xinput_id = u32::from_le_bytes(
            reader
                .take(4)?
                .try_into()
                .map_err(|_| RecordError::Malformed)?,
        );
        let session = reader.label()?;
        let device_node = reader.label()?;
        let lifetime = reader.label()?;
        let before = reader.properties()?;
        let proposed = reader.properties()?;
        if !reader.bytes.is_empty() {
            return Err(RecordError::Malformed);
        }
        let record = Self {
            session,
            xinput_id,
            device_node,
            lifetime,
            first,
            before,
            proposed,
        };
        record.encode()?;
        Ok(record)
    }

    /// Decode recovered advisory evidence, if any. Decoded labels and values are
    /// untrusted and grant no authority to reuse, write, or return a touch route.
    pub fn read_recovered(owner: &LockedJournal) -> Result<Option<Self>, RecordError> {
        owner.recovered_payload().map(Self::decode).transpose()
    }

    /// Prepare the encoded payload using the existing lock-held, one-shot journal.
    /// Any failed journal preparation remains uncertain and must not be retried.
    pub fn prepare_evidence(&self, owner: &mut LockedJournal) -> io::Result<()> {
        let bytes = self
            .encode()
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid typed evidence"))?;
        owner.prepare_evidence(&bytes)
    }
}

fn push_label(bytes: &mut Vec<u8>, label: &str) -> Result<(), RecordError> {
    if label.trim().is_empty() || label.len() > MAX_LABEL || label.contains('\0') {
        return Err(RecordError::Malformed);
    }
    bytes.extend_from_slice(&(label.len() as u16).to_le_bytes());
    bytes.extend_from_slice(label.as_bytes());
    Ok(())
}

struct Reader<'a> {
    bytes: &'a [u8],
}

impl Reader<'_> {
    fn take(&mut self, count: usize) -> Result<&[u8], RecordError> {
        let (value, remaining) = self
            .bytes
            .split_at_checked(count)
            .ok_or(RecordError::Malformed)?;
        self.bytes = remaining;
        Ok(value)
    }

    fn label(&mut self) -> Result<String, RecordError> {
        let len = u16::from_le_bytes(
            self.take(2)?
                .try_into()
                .map_err(|_| RecordError::Malformed)?,
        ) as usize;
        if len == 0 || len > MAX_LABEL {
            return Err(RecordError::Malformed);
        }
        let label = std::str::from_utf8(self.take(len)?).map_err(|_| RecordError::Malformed)?;
        if label.trim().is_empty() || label.contains('\0') {
            return Err(RecordError::Malformed);
        }
        Ok(label.to_owned())
    }

    fn matrix(&mut self) -> Result<TouchMatrix, RecordError> {
        let mut values = [0.0; 9];
        for value in &mut values {
            let bits = u64::from_le_bytes(
                self.take(8)?
                    .try_into()
                    .map_err(|_| RecordError::Malformed)?,
            );
            *value = f64::from_bits(bits);
            if !value.is_finite() {
                return Err(RecordError::Malformed);
            }
        }
        Ok(TouchMatrix(values))
    }

    fn properties(&mut self) -> Result<TouchProperties, RecordError> {
        Ok(TouchProperties {
            calibration: self.matrix()?,
            transformation: self.matrix()?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::super::journal::{self, JournalInspection};
    use super::super::journal_owner::TrialEvidence;
    use super::super::{TouchDevice, TouchOutput};
    use super::*;
    use std::fs;
    use std::os::unix::fs::DirBuilderExt;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    fn properties(value: f64) -> TouchProperties {
        TouchProperties {
            calibration: TouchMatrix([value, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]),
            transformation: TouchMatrix::IDENTITY,
        }
    }

    fn record() -> PreparedRecord {
        PreparedRecord {
            session: "x11-session-a".into(),
            xinput_id: 17,
            device_node: "/dev/input/event9".into(),
            lifetime: "input-lifetime-a".into(),
            first: TouchProperty::Transformation,
            before: properties(1.0),
            proposed: properties(0.5),
        }
    }

    #[test]
    fn prepared_evidence_round_trips_without_inventing_a_transition() {
        let original = record();
        let bytes = original.encode().unwrap();
        assert_eq!(PreparedRecord::decode(&bytes), Ok(original));
    }

    #[test]
    fn singular_and_non_affine_matrices_are_refused_on_encode_and_decode() {
        let bytes = record().encode().unwrap();
        let matrix_start = bytes.len() - 4 * 9 * 8;
        for (index, value) in [(0, 0.0_f64), (6, 0.1_f64)] {
            let mut invalid = record();
            invalid.before.calibration.0[index] = value;
            assert_eq!(invalid.encode(), Err(RecordError::Malformed));
            let mut corrupted = bytes.clone();
            let offset = matrix_start + index * 8;
            corrupted[offset..offset + 8].copy_from_slice(&value.to_bits().to_le_bytes());
            assert_eq!(
                PreparedRecord::decode(&corrupted),
                Err(RecordError::Malformed)
            );
        }
    }

    #[test]
    fn truncation_at_every_offset_and_trailing_bytes_are_refused() {
        let bytes = record().encode().unwrap();
        for end in 0..bytes.len() {
            assert!(
                PreparedRecord::decode(&bytes[..end]).is_err(),
                "offset {end}"
            );
        }
        let mut extra = bytes;
        extra.push(0);
        assert_eq!(PreparedRecord::decode(&extra), Err(RecordError::Malformed));
    }

    #[test]
    fn unknown_version_stage_first_property_and_malformed_fields_are_refused() {
        let bytes = record().encode().unwrap();
        for (offset, value, error) in [
            (MAGIC.len(), VERSION + 1, RecordError::UnknownVersion),
            (MAGIC.len() + 1, PREPARED + 1, RecordError::Malformed),
            (MAGIC.len() + 2, 255, RecordError::Malformed),
        ] {
            let mut changed = bytes.clone();
            changed[offset] = value;
            assert_eq!(PreparedRecord::decode(&changed), Err(error));
        }
        let mut changed = bytes.clone();
        changed[0] ^= 1;
        assert_eq!(
            PreparedRecord::decode(&changed),
            Err(RecordError::Malformed)
        );
        let mut changed = bytes.clone();
        changed[MAGIC.len() + 3..MAGIC.len() + 7].copy_from_slice(&0u32.to_le_bytes());
        assert_eq!(
            PreparedRecord::decode(&changed),
            Err(RecordError::Malformed)
        );
        let mut invalid = record();
        invalid.session = " ".into();
        assert_eq!(invalid.encode(), Err(RecordError::Malformed));
        invalid = record();
        invalid.proposed.calibration.0[0] = f64::NAN;
        assert_eq!(invalid.encode(), Err(RecordError::Malformed));
        invalid = record();
        invalid.device_node = "x".repeat(MAX_LABEL + 1);
        assert_eq!(invalid.encode(), Err(RecordError::Malformed));

        let label_length = MAGIC.len() + 3 + 4;
        let mut changed = bytes.clone();
        changed[label_length..label_length + 2].copy_from_slice(&257u16.to_le_bytes());
        assert_eq!(
            PreparedRecord::decode(&changed),
            Err(RecordError::Malformed)
        );
        let mut changed = bytes.clone();
        changed[label_length + 2] = 0xff;
        assert_eq!(
            PreparedRecord::decode(&changed),
            Err(RecordError::Malformed)
        );
        let mut changed = bytes;
        let matrix_start = changed.len() - 4 * 9 * 8;
        changed[matrix_start..matrix_start + 8]
            .copy_from_slice(&f64::INFINITY.to_bits().to_le_bytes());
        assert_eq!(
            PreparedRecord::decode(&changed),
            Err(RecordError::Malformed)
        );
    }

    #[test]
    fn capture_refuses_a_mismatched_baseline() {
        let device = TouchDevice {
            name: "ELAN".into(),
            vendor: 1,
            product: 2,
            physical: true,
            finger: true,
        };
        let output = TouchOutput {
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
        let outputs = [output.clone(), output];
        let preview = TouchRoutePreview {
            device_name: "ELAN".into(),
            output_name: "eDP".into(),
            device_snapshot: device.clone(),
            output_snapshots: outputs.clone(),
            before: properties(1.0),
            proposed: properties(0.5),
        };
        let baseline = TouchObservation {
            session: "x11-session-a",
            xinput_id: 17,
            device_node: "/dev/input/event9",
            lifetime: "input-lifetime-a",
            device: &device,
            outputs: &outputs,
            properties: properties(0.5),
        };
        assert_eq!(
            PreparedRecord::capture(preview.clone(), TouchProperty::Transformation, baseline),
            Err(RecordError::Malformed)
        );
        let matching = TouchObservation {
            properties: properties(1.0),
            ..baseline
        };
        let captured =
            PreparedRecord::capture(preview, TouchProperty::Transformation, matching).unwrap();
        assert_eq!(captured, record());
    }

    static NEXT: AtomicU64 = AtomicU64::new(0);
    struct PrivateDir(PathBuf);
    impl PrivateDir {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-typed-record-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            let mut builder = fs::DirBuilder::new();
            builder.mode(0o700);
            builder.create(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for PrivateDir {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn recovered_typed_evidence_survives_process_restart_without_reuse() {
        let parent = PrivateDir::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(PreparedRecord::read_recovered(&owner), Ok(None));
        record().prepare_evidence(&mut owner).unwrap();
        // Only bytes observed on open after restart may be decoded.
        assert_eq!(PreparedRecord::read_recovered(&owner), Ok(None));
        drop(owner);

        let child = std::process::Command::new(std::env::current_exe().unwrap())
            .arg("--exact")
            .arg("touch_routing::typed_record::tests::recovered_typed_child")
            .env("DUO_TYPED_RESTART_TRIAL", &parent.0)
            .status()
            .unwrap();
        assert!(child.success());
        assert_eq!(fs::read_dir(parent.0.join("trial")).unwrap().count(), 1);
    }

    #[test]
    fn recovered_typed_child() {
        let Some(parent) = std::env::var_os("DUO_TYPED_RESTART_TRIAL") else {
            return;
        };
        let mut owner = LockedJournal::open(std::path::Path::new(&parent)).unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::EvidenceOnly);
        let decoded = PreparedRecord::read_recovered(&owner).unwrap().unwrap();
        assert_eq!(decoded, record());
        // Matching fields remain advisory: even the decoded record cannot reuse the journal.
        assert!(decoded.prepare_evidence(&mut owner).is_err());
        assert_eq!(PreparedRecord::read_recovered(&owner), Ok(Some(decoded)));
    }

    #[test]
    fn invalid_typed_payload_in_valid_outer_journal_is_an_error() {
        let original = record().encode().unwrap();
        let mut cases = Vec::new();
        let mut version = original.clone();
        version[MAGIC.len()] = VERSION + 1;
        cases.push((version, RecordError::UnknownVersion));
        let mut stage = original.clone();
        stage[MAGIC.len() + 1] = PREPARED + 1;
        cases.push((stage, RecordError::Malformed));
        let mut trailing = original.clone();
        trailing.push(0);
        cases.push((trailing, RecordError::Malformed));
        cases.push((
            original[..original.len() - 1].to_vec(),
            RecordError::Malformed,
        ));

        for (payload, expected) in cases {
            let parent = PrivateDir::new();
            journal::initialize(&parent.0, "trial").unwrap();
            journal::prepare(&parent.0.join("trial"), &payload).unwrap();
            let mut owner = LockedJournal::open(&parent.0).unwrap();
            assert_eq!(owner.evidence(), TrialEvidence::EvidenceOnly);
            assert_eq!(owner.recovered_payload(), Some(payload.as_slice()));
            assert_eq!(PreparedRecord::read_recovered(&owner), Err(expected));
            assert!(record().prepare_evidence(&mut owner).is_err());
        }
    }

    #[test]
    fn absent_or_uncertain_journal_has_no_recovered_typed_record() {
        let parent = PrivateDir::new();
        let owner = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(PreparedRecord::read_recovered(&owner), Ok(None));
        drop(owner);
        journal::initialize(&parent.0, "trial").unwrap();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::Uncertain);
        assert_eq!(PreparedRecord::read_recovered(&owner), Ok(None));
        assert!(record().prepare_evidence(&mut owner).is_err());
    }

    #[test]
    fn one_prepared_record_is_durable_evidence_only_and_cannot_be_retried() {
        let parent = PrivateDir::new();
        let mut owner = LockedJournal::open(&parent.0).unwrap();
        record().prepare_evidence(&mut owner).unwrap();
        assert_eq!(owner.evidence(), TrialEvidence::EvidenceOnly);
        assert!(record().prepare_evidence(&mut owner).is_err());
        drop(owner);
        assert_eq!(
            LockedJournal::open(&parent.0).unwrap().evidence(),
            TrialEvidence::EvidenceOnly
        );
        let trial = parent.0.join("trial");
        assert_eq!(
            journal::inspect(&trial).unwrap(),
            JournalInspection::EvidenceOnly
        );
        let envelope = fs::read(trial.join("record")).unwrap();
        let payload = &envelope[b"TOUCH-J10\0\x01".len() + 8..];
        assert_eq!(PreparedRecord::decode(payload), Ok(record()));
    }
}
