//! Disposable-lab evidence process, never a host writer or restarted owner.
//! The fixed virtual device/output labels below are synthetic comparison data,
//! not claims of physical topology or authenticated logind identity.

use duo_control::touch_routing::history_store::{LockedHistory, inspect_persisted_history};
use duo_control::touch_routing::transition_record::{Acknowledgement, Transition};
use duo_control::touch_routing::typed_record::PreparedRecord;
use duo_control::touch_routing::{
    TouchDevice, TouchMatrix, TouchOutput, TouchProperties, TouchProperty,
};
use std::io::{self, BufRead, Read, Write};
use std::path::Path;

const IDENTITY: [f64; 9] = [1., 0., 0., 0., 1., 0., 0., 0., 1.];
const CTM: [f64; 9] = [1., 0., 0., 0., 0.5, 0., 0., 0., 1.];
const SYNTHETIC: [f64; 9] = [0.75, 0., 0., 0., 1., 0., 0., 0., 1.];

fn prepared() -> PreparedRecord {
    let output = |name: &str, y| TouchOutput {
        name: name.to_owned(),
        connected: true,
        enabled: true,
        x: 0,
        y,
        width: 640,
        height: 240,
        scale: 1.,
        rotation: 1,
    };
    PreparedRecord {
        session: "disposable-owned-server".to_owned(),
        xinput_id: 1, // Explicit synthetic model label, not a discovered device ID.
        device_node: "virtual:no-input-node".to_owned(),
        lifetime: "new-process-only".to_owned(),
        device_snapshot: TouchDevice {
            name: "DisposableOwnerLab pointer".to_owned(),
            vendor: 0,
            product: 0,
            physical: false,
            finger: false,
        },
        output_snapshots: [output("synthetic-top", 0), output("synthetic-bottom", 240)],
        output_name: "synthetic-top".to_owned(),
        first: TouchProperty::Transformation,
        before: TouchProperties {
            calibration: TouchMatrix(IDENTITY),
            transformation: TouchMatrix(IDENTITY),
        },
        proposed: TouchProperties {
            calibration: TouchMatrix(SYNTHETIC),
            transformation: TouchMatrix(CTM),
        },
    }
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid evidence frame")
}

fn transition(frame: &[u8]) -> io::Result<Transition> {
    let value: serde_json::Value = serde_json::from_slice(frame).map_err(|_| invalid())?;
    let object = value.as_object().ok_or_else(invalid)?;
    let op = object
        .get("op")
        .and_then(|v| v.as_str())
        .ok_or_else(invalid)?;
    let acknowledgement = || -> io::Result<Acknowledgement> {
        if object.len() != 3 || object.get("completed").and_then(|v| v.as_bool()) != Some(true) {
            return Err(invalid());
        }
        let matrices: [[f64; 9]; 2] =
            serde_json::from_value(object.get("readback").ok_or_else(invalid)?.clone())
                .map_err(|_| invalid())?;
        Ok(Acknowledgement {
            completed: true,
            readback: TouchProperties {
                calibration: TouchMatrix(matrices[1]),
                transformation: TouchMatrix(matrices[0]),
            },
        })
    };
    if op.starts_with("begin-") && object.len() != 1 {
        return Err(invalid());
    }
    match op {
        "begin-first" => Ok(Transition::BeginFirst),
        "ack-first" => Ok(Transition::AcknowledgeFirst(acknowledgement()?)),
        "begin-second" => Ok(Transition::BeginSecond),
        "ack-second" => Ok(Transition::AcknowledgeSecond(acknowledgement()?)),
        "begin-calibration-return" => Ok(Transition::BeginCalibrationReturn),
        "ack-calibration-return" => {
            Ok(Transition::AcknowledgeCalibrationReturn(acknowledgement()?))
        }
        "begin-transformation-return" => Ok(Transition::BeginTransformationReturn),
        "ack-transformation-return" => Ok(Transition::AcknowledgeTransformationReturn(
            acknowledgement()?,
        )),
        _ => Err(invalid()),
    }
}

fn serve(parent: &Path, mut input: impl BufRead, mut output: impl Write) -> io::Result<()> {
    let mut history = LockedHistory::create(parent, &prepared())?;
    writeln!(output, "{{\"state\":\"{:?}\"}}", history.evidence_state())?;
    output.flush()?;
    loop {
        let mut frame = Vec::new();
        (&mut input).take(1025).read_until(b'\n', &mut frame)?;
        if frame.is_empty() {
            return Ok(()); // EOF drops the lock, never clears or adopts evidence.
        }
        if frame.len() > 1024 || frame.last() != Some(&b'\n') {
            return Err(invalid());
        }
        let state = history.append_evidence(transition(&frame)?)?;
        // No worker release until append, sync, verification AND flushed reply.
        writeln!(output, "{{\"state\":\"{state:?}\"}}")?;
        output.flush()?;
    }
}

fn main() {
    let result = (|| -> io::Result<()> {
        if std::env::var("TOUCH_OWNER_SANDBOX").as_deref() != Ok("1") {
            return Err(io::Error::other("sandbox required"));
        }
        let args: Vec<_> = std::env::args().skip(1).collect();
        if args.len() != 2 || !Path::new(&args[1]).starts_with("/tmp") {
            return Err(io::Error::other("invalid lab invocation"));
        }
        let parent = Path::new(&args[1]);
        match args[0].as_str() {
            "new" => serve(parent, io::stdin().lock(), io::stdout().lock()),
            "inspect" => {
                let inspection = inspect_persisted_history(parent)?;
                println!("{{\"inspection\":\"{inspection:?}\"}}");
                Ok(())
            }
            _ => Err(io::Error::other("unknown lab mode")),
        }
    })();
    if result.is_err() {
        // Never print caller payloads, paths, matrices or underlying errors.
        eprintln!("private evidence process refused");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use duo_control::touch_routing::checkpoint::CheckpointState;
    use duo_control::touch_routing::history_store::HistoryInspection;
    use std::fs;
    use std::os::unix::fs::DirBuilderExt;
    use std::sync::atomic::{AtomicU64, Ordering};

    static NEXT: AtomicU64 = AtomicU64::new(0);
    struct Parent(std::path::PathBuf);
    impl Parent {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "duo-evidence-protocol-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Parent {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    fn frame(op: &str, matrices: Option<[[f64; 9]; 2]>) -> Vec<u8> {
        let value = if let Some(readback) = matrices {
            serde_json::json!({"op": op, "completed": true, "readback": readback})
        } else {
            serde_json::json!({"op": op})
        };
        let mut bytes = serde_json::to_vec(&value).unwrap();
        bytes.push(b'\n');
        bytes
    }

    #[test]
    fn complete_live_history_is_advisory_and_never_reopened() {
        let parent = Parent::new();
        let mut input = Vec::new();
        for (op, matrices) in [
            ("begin-first", None),
            ("ack-first", Some([CTM, IDENTITY])),
            ("begin-second", None),
            ("ack-second", Some([CTM, SYNTHETIC])),
            ("begin-calibration-return", None),
            ("ack-calibration-return", Some([CTM, IDENTITY])),
            ("begin-transformation-return", None),
            ("ack-transformation-return", Some([IDENTITY, IDENTITY])),
        ] {
            input.extend(frame(op, matrices));
        }
        let mut output = Vec::new();
        serve(&parent.0, input.as_slice(), &mut output).unwrap();
        assert_eq!(String::from_utf8(output).unwrap().lines().count(), 9);
        assert_eq!(
            inspect_persisted_history(&parent.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::Returned)
        );
        let before = fs::read(parent.0.join("history-v1/step-08")).unwrap();
        assert!(serve(&parent.0, &b""[..], Vec::new()).is_err());
        assert_eq!(
            fs::read(parent.0.join("history-v1/step-08")).unwrap(),
            before
        );
    }

    #[test]
    fn matching_bytes_without_explicit_completion_never_create_ack() {
        for completed in [serde_json::Value::Null, serde_json::Value::Bool(false)] {
            let parent = Parent::new();
            let mut input = frame("begin-first", None);
            input.extend(
                serde_json::to_vec(&serde_json::json!({
                    "op": "ack-first", "completed": completed, "readback": [CTM, IDENTITY]
                }))
                .unwrap(),
            );
            input.push(b'\n');
            assert!(serve(&parent.0, input.as_slice(), Vec::new()).is_err());
            assert!(!parent.0.join("history-v1/step-02").exists());
            assert_eq!(
                inspect_persisted_history(&parent.0).unwrap(),
                HistoryInspection::Advisory(CheckpointState::Uncertain)
            );
        }
    }

    #[test]
    fn malformed_oversize_partial_or_out_of_order_frames_never_release_a_step() {
        for input in [
            b"garbage\n".to_vec(),
            vec![b'x'; 1025],
            b"{\"op\":\"begin-first\"}".to_vec(),
            frame("begin-second", None),
            frame("begin-first", Some([CTM, IDENTITY])),
        ] {
            let parent = Parent::new();
            assert!(serve(&parent.0, input.as_slice(), Vec::new()).is_err());
            assert!(!parent.0.join("history-v1/step-01").exists());
        }
    }

    #[test]
    fn drifted_readback_cannot_create_completion_evidence() {
        let parent = Parent::new();
        let mut input = frame("begin-first", None);
        input.extend(frame("ack-first", Some([CTM, SYNTHETIC])));
        assert!(serve(&parent.0, input.as_slice(), Vec::new()).is_err());
        assert!(!parent.0.join("history-v1/step-02").exists());
    }

    #[test]
    fn synced_intent_is_persisted_before_worker_release() {
        let parent = Parent::new();
        let mut output = Vec::new();
        serve(&parent.0, &b"{\"op\":\"begin-first\"}\n"[..], &mut output).unwrap();
        assert!(parent.0.join("history-v1/step-01").is_file());
        assert_eq!(
            String::from_utf8(output).unwrap(),
            "{\"state\":\"Prepared\"}\n{\"state\":\"Uncertain\"}\n"
        );
        assert_eq!(
            inspect_persisted_history(&parent.0).unwrap(),
            HistoryInspection::Advisory(CheckpointState::Uncertain)
        );
    }
}
