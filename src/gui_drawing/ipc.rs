//! Linux-only test client. No listener or installed application entry point.
use super::{ACTIVE, Mode, Session, replay, simulated_session};

const MAX_PACKET: usize = 4096;
const LEASE_NS: u64 = 1_000_000_000;
type Packet = (u8, u64, u64, u64, u8, Vec<(u16, i32)>);

#[derive(Default)]
struct Receiver {
    generation: Option<u64>,
    sequence: u64,
}

impl Receiver {
    fn accept(&mut self, data: &[u8], now: u64, session: &mut Session) -> Result<bool, ()> {
        if data.len() > MAX_PACKET {
            return Err(());
        }
        let (version, generation, seq, deadline, kind, fields) =
            serde_json::from_slice::<Packet>(data).map_err(|_| ())?;
        if version != 1
            || generation == 0
            || seq != self.sequence
            || self.generation.is_some_and(|g| g != generation)
            || deadline <= now
            || deadline - now > LEASE_NS
            || fields.len() > 128
            || (kind != 1 && !fields.is_empty())
        {
            return Err(());
        }
        match (self.generation, kind) {
            (None, 0) => {
                session.enter(Mode::Draw, ACTIVE).map_err(|_| ())?;
                self.generation = Some(generation);
            }
            (Some(_), 1) => replay::feed_report(session, &fields)?,
            (Some(_), 2) => (), // Idle challenge, not a pen lift.
            (Some(_), 3) if session.canvas().active().is_none() => (),
            _ => return Err(()),
        }
        self.sequence = seq.checked_add(1).ok_or(())?;
        Ok(kind == 3)
    }
}

use rustix::{
    net::{self, RecvFlags, SendFlags, sockopt},
    process, time,
};
use std::{io, process::Command, time::Duration};

fn authenticated_socket() -> io::Result<io::Stdin> {
    let socket = io::stdin();
    let peer = sockopt::socket_peercred(&socket)?;
    if sockopt::socket_domain(&socket)? != net::AddressFamily::UNIX
        || sockopt::socket_type(&socket)? != net::SocketType::SEQPACKET
        || Some(peer.pid) != process::getppid()
        || peer.uid != process::getuid()
    {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok(socket)
}

fn receive(session: &mut Session) -> io::Result<()> {
    let socket = authenticated_socket()?;
    sockopt::set_socket_timeout(
        &socket,
        sockopt::Timeout::Recv,
        Some(Duration::from_secs(1)),
    )?;
    let mut receiver = Receiver::default();
    while !receiver.step(&socket, session, RecvFlags::empty())? {}
    Ok(())
}

impl Receiver {
    fn step(
        &mut self,
        socket: &io::Stdin,
        session: &mut Session,
        flags: RecvFlags,
    ) -> io::Result<bool> {
        let mut buffer = [0u8; MAX_PACKET + 1];
        let (_, n) = net::recv(socket, &mut buffer[..], flags)?;
        // There is at most one outstanding packet. Reject queued ink if the
        // owner has already shut down the channel or sent another packet.
        let mut probe = [0u8; 1];
        match net::recv(
            socket,
            &mut probe[..],
            RecvFlags::PEEK | RecvFlags::DONTWAIT,
        ) {
            Err(rustix::io::Errno::AGAIN) => (),
            _ => return Err(io::ErrorKind::ConnectionAborted.into()),
        }
        let clock = time::clock_gettime(time::ClockId::Monotonic);
        let now = clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64;
        let done = self
            .accept(&buffer[..n], now, session)
            .map_err(|_| io::ErrorKind::InvalidData)?;
        let generation = self.generation.ok_or(io::ErrorKind::InvalidData)?;
        let ack = [generation.to_be_bytes(), (self.sequence - 1).to_be_bytes()].concat();
        // Only a would-block on receive is retryable: the session has
        // already consumed this packet when we attempt its acknowledgement.
        if net::send(socket, &ack, SendFlags::DONTWAIT | SendFlags::NOSIGNAL)
            .map_err(|_| io::ErrorKind::BrokenPipe)?
            != ack.len()
        {
            return Err(io::ErrorKind::WriteZero.into());
        }
        Ok(done)
    }
}

#[test]
#[ignore = "private child of the synthetic owner only"]
fn inherited_client() {
    let sample = std::env::var("DUO_FIXTURE_SAMPLE").expect("launched by drawing_ipc.py");
    if std::env::var("DUO_WORKSPACE_LAB").as_deref() == Ok("owned-xvfb") {
        let fd = std::env::var("DUO_RESCUE_FD").unwrap();
        assert_eq!(std::env::var("GDK_BACKEND").as_deref(), Ok("x11"));
        let socket = authenticated_socket().expect("authenticated synthetic owner");
        live::workspace_rescue(socket, fd.parse().unwrap(), &sample);
        return;
    }
    if let Some(output) = std::env::var_os("DUO_FIXTURE_LIVE_GTK") {
        require_broadway();
        let socket = authenticated_socket().expect("authenticated synthetic owner");
        live::run(socket, &sample, std::path::Path::new(&output));
        return;
    }
    let mut session = simulated_session();
    let result = receive(&mut session);
    let unfinished = session.canvas().active().is_some();
    session.interrupt();
    if sample == "expired" {
        assert!(result.is_err() && unfinished);
        assert!(session.canvas().active().is_none() && session.canvas().completed().is_empty());
    } else if sample == "reject" {
        assert!(result.is_err());
    } else {
        result.expect("complete packet stream");
        replay::check_paths(&session, &replay::fixtures()[&sample].0);
    }
}

#[test]
#[ignore = "requires an explicitly configured isolated GTK Broadway display"]
fn live_workspace() {
    require_broadway();
    let output = std::env::current_dir()
        .unwrap()
        .join(format!("target/live-drawing-{}", std::process::id()));
    std::fs::create_dir(&output).unwrap();
    let status = Command::new("python3")
        .args([
            "-B",
            "tests/drawing_runtime.py",
            "RuntimeTrials.test_all_paths_and_idle",
        ])
        .arg(std::env::current_exe().unwrap())
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .env("PYTHONPATH", env!("CARGO_MANIFEST_DIR"))
        .env("DUO_FIXTURE_LIVE_GTK", &output)
        .env("RUST_TEST_NOCAPTURE", "1")
        .status()
        .unwrap();
    assert!(status.success());
    for name in ["十", "口", "が", "永", "學"] {
        for phase in ["active", "final"] {
            assert!(
                output.join(format!("{name}-{phase}.png")).is_file(),
                "missing {name} {phase} render"
            );
        }
    }
    eprintln!("Live workspace renders: {}", output.display());
}

#[path = "live.rs"]
mod live;

fn require_broadway() {
    assert_eq!(std::env::var("GDK_BACKEND").as_deref(), Ok("broadway"));
    assert!(std::env::var("BROADWAY_DISPLAY").is_ok_and(|s| !s.is_empty()));
}

#[test]
fn integrated_drawing_runtime() {
    run_fixture("tests/drawing_runtime.py");
}

#[test]
fn isolated_owner_and_client() {
    run_fixture("tests/drawing_ipc.py");
}

fn run_fixture(script: &str) {
    let status = Command::new("python3")
        .args(["-B", script])
        .env_remove("DUO_FIXTURE_LIVE_GTK")
        .arg(std::env::current_exe().expect("test binary"))
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .env("PYTHONPATH", env!("CARGO_MANIFEST_DIR"))
        .status()
        .expect("run offline owner");
    assert!(status.success());
}

#[test]
fn one_stream_carries_two_characters() {
    let fixtures = replay::fixtures();
    let mut session = simulated_session();
    let mut receiver = Receiver::default();
    receiver
        .accept(b"[1,7,0,90,0,[]]", 1, &mut session)
        .unwrap();
    for name in ["十", "口"] {
        let (paths, frames) = &fixtures[name];
        for fields in frames {
            let packet = serde_json::to_vec(&(1, 7, receiver.sequence, 90, 1, fields)).unwrap();
            assert_eq!(receiver.accept(&packet, 1, &mut session), Ok(false));
        }
        replay::check_paths(&session, paths);
        assert_eq!(session.next_character(), Ok(true));
    }
    // The same generation is still drawing: no reconnection or new entry.
    assert_eq!((receiver.generation, session.mode()), (Some(7), Mode::Draw));
}

#[test]
fn expired_lift_cannot_publish_ink() {
    let mut session = simulated_session();
    let mut receiver = Receiver::default();
    assert_eq!(
        receiver.accept(b"[1,7,0,90,0,[]]", 1, &mut session),
        Ok(false)
    );
    assert_eq!(
        receiver.accept(b"[1,7,1,100,1,[[57,2],[53,3],[54,4]]]", 2, &mut session),
        Ok(false)
    );
    assert!(
        receiver
            .accept(b"[1,7,2,110,1,[[57,-1]]]", 110, &mut session)
            .is_err()
    );
    assert!(session.canvas().completed().is_empty());
}

#[test]
fn reject_stale_reordered_or_invalid_reports() {
    for packet in [
        "[1,8,1,1000000001,1,[]]",
        "[1,7,0,1000000001,1,[]]",
        "[1,7,2,1000000001,1,[]]",
        "[1,7,1,1000000000,1,[]]",
        "[1,7,1,2000000001,1,[]]",
        "[2,7,1,1000000001,1,[]]",
        "[1,7,1,1000000001,1,[[99,0]]]",
        "[1,7,1,1000000001,1,[[57,2]]]",
        "not JSON",
    ] {
        let mut session = simulated_session();
        let mut receiver = Receiver::default();
        assert_eq!(
            receiver.accept(b"[1,7,0,1000000001,0,[]]", 1, &mut session),
            Ok(false)
        );
        assert!(
            receiver
                .accept(packet.as_bytes(), LEASE_NS, &mut session)
                .is_err()
        );
    }
}
