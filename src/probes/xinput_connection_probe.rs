//! Opt-in, read-only XInput connection experiment. Run explicitly as
//! `xinput-connection-probe READ_ONLY_LOCAL_X11`; never use as write authority.
//! The normal entry point kills and reaps its worker if Xlib or the server stalls.
//! The internal worker requires a parent-created Unix socket on stdin. A caller
//! that deliberately fabricates that internal protocol could bypass the deadline;
//! this prototype is not a security boundary against a malicious local caller.
//! The Linux RLIMIT_AS cap applies only to the child worker's virtual address
//! space, not to the parent, the X server, or total system memory.

#[cfg(not(target_os = "linux"))]
compile_error!("the XInput connection probe requires Linux RLIMIT_AS and SO_PEERCRED");

use std::ffi::{CStr, CString};
use std::io::{self, Read};
use std::mem;
use std::os::raw::{c_char, c_int, c_long, c_uchar, c_ulong, c_void};
use std::os::unix::io::OwnedFd;
use std::os::unix::net::UnixStream;
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const TARGET: &str = "ELAN9009:00 04F3:2A5A";
const DEADLINE: Duration = Duration::from_secs(5);
const MAX_EVIDENCE: usize = 512;
const WORKER_AS_LIMIT: c_ulong = 512 * 1024 * 1024;
// Linux RLIMIT_AS limits total virtual address space, including Xlib allocations.
const RLIMIT_AS: c_int = 9;

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct RLimit {
    soft: c_ulong,
    hard: c_ulong,
}

#[repr(C)]
struct XiDeviceInfo {
    id: c_int,
    name: *const c_char,
    use_type: c_int,
    attachment: c_int,
    enabled: c_int,
    class_count: c_int,
    classes: *mut c_void,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Peer {
    pid: i32,
    uid: u32,
    gid: u32,
}

#[link(name = "X11")]
unsafe extern "C" {
    fn XOpenDisplay(name: *const c_char) -> *mut c_void;
    fn XCloseDisplay(display: *mut c_void) -> c_int;
    fn XConnectionNumber(display: *mut c_void) -> c_int;
    fn XInternAtom(display: *mut c_void, name: *const c_char, only_if_exists: c_int) -> c_ulong;
    fn XFree(data: *mut c_void) -> c_int;
}
#[link(name = "Xi")]
unsafe extern "C" {
    fn XIQueryVersion(display: *mut c_void, major: *mut c_int, minor: *mut c_int) -> c_int;
    fn XIQueryDevice(display: *mut c_void, id: c_int, count: *mut c_int) -> *mut XiDeviceInfo;
    fn XIFreeDeviceInfo(info: *mut XiDeviceInfo);
    fn XIGetProperty(
        display: *mut c_void,
        id: c_int,
        atom: c_ulong,
        offset: c_long,
        length: c_long,
        delete: c_int,
        requested_type: c_ulong,
        actual_type: *mut c_ulong,
        format: *mut c_int,
        items: *mut c_ulong,
        remaining: *mut c_ulong,
        data: *mut *mut c_uchar,
    ) -> c_int;
}
unsafe extern "C" {
    fn getrlimit(resource: c_int, limit: *mut RLimit) -> c_int;
    fn setrlimit(resource: c_int, limit: *const RLimit) -> c_int;
    fn getppid() -> c_int;
    fn getsockopt(
        fd: c_int,
        level: c_int,
        option: c_int,
        value: *mut c_void,
        len: *mut u32,
    ) -> c_int;
}

fn capped_soft_limit(soft: c_ulong, hard: c_ulong) -> c_ulong {
    soft.min(hard).min(WORKER_AS_LIMIT)
}

fn current_address_space_limit() -> io::Result<RLimit> {
    let mut limit = RLimit { soft: 0, hard: 0 };
    // SAFETY: getrlimit writes one RLimit into the supplied stack location.
    if unsafe { getrlimit(RLIMIT_AS, &mut limit) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(limit)
}

fn limit_worker_address_space() -> io::Result<()> {
    let inherited = current_address_space_limit()?;
    let limit = RLimit {
        soft: capped_soft_limit(inherited.soft, inherited.hard),
        hard: inherited.hard,
    };
    // SAFETY: setrlimit reads one initialized RLimit; this executes only in the worker.
    if unsafe { setrlimit(RLIMIT_AS, &limit) } != 0 {
        return Err(io::Error::last_os_error());
    }
    let effective = current_address_space_limit()?;
    if effective.soft > limit.soft || effective.hard != inherited.hard {
        return Err(io::Error::other("worker address-space cap not enforced"));
    }
    Ok(())
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn validate_domain(domain: c_int, size: u32) -> io::Result<()> {
    if domain != 1 || size as usize != mem::size_of::<c_int>() {
        return Err(invalid("Xlib connection is not a Unix socket"));
    }
    Ok(())
}

fn peer_on_xlib_fd(fd: c_int) -> io::Result<Peer> {
    if fd < 0 {
        return Err(invalid("Xlib connection has no fd"));
    }
    let mut domain = 0;
    let mut len = mem::size_of::<c_int>() as u32;
    // SAFETY: both pointers refer to initialized, writable stack objects of the given length.
    if unsafe { getsockopt(fd, 1, 39, (&mut domain as *mut c_int).cast(), &mut len) } != 0 {
        return Err(io::Error::last_os_error());
    }
    validate_domain(domain, len)?;
    let mut peer = Peer {
        pid: 0,
        uid: 0,
        gid: 0,
    };
    len = mem::size_of::<Peer>() as u32;
    // SAFETY: the kernel writes at most the specified size into the stack object.
    if unsafe { getsockopt(fd, 1, 17, (&mut peer as *mut Peer).cast(), &mut len) } != 0 {
        return Err(io::Error::last_os_error());
    }
    if len as usize != mem::size_of::<Peer>() || peer.pid <= 0 {
        return Err(invalid("missing or malformed Xlib socket peer"));
    }
    Ok(peer)
}

fn require_supervisor(fd: c_int, parent_pid: i32) -> io::Result<()> {
    let peer = peer_on_xlib_fd(fd)?;
    if parent_pid <= 1 || peer.pid != parent_pid {
        return Err(invalid("internal worker requires its parent socket"));
    }
    Ok(())
}

fn select_unique(devices: &[(i32, &str, i32, bool)]) -> io::Result<i32> {
    let mut found = None;
    for &(id, name, kind, enabled) in devices {
        if name == TARGET {
            if id <= 1 || kind != 3 || !enabled || found.is_some() {
                return Err(invalid("ambiguous or invalid XInput touch device"));
            }
            found = Some(id);
        }
    }
    found.ok_or_else(|| invalid("XInput touch device missing"))
}

fn parse_node(bytes: &[u8]) -> io::Result<&str> {
    let node = std::str::from_utf8(bytes).map_err(|_| invalid("invalid device node encoding"))?;
    let suffix = node
        .strip_prefix("/dev/input/event")
        .ok_or_else(|| invalid("invalid device node"))?;
    if suffix.is_empty() || !suffix.bytes().all(|b| b.is_ascii_digit()) {
        return Err(invalid("invalid device node"));
    }
    Ok(node)
}

struct Display(*mut c_void);
impl Drop for Display {
    fn drop(&mut self) {
        // SAFETY: only constructed for a successful, owned XOpenDisplay result.
        unsafe {
            XCloseDisplay(self.0);
        }
    }
}

fn query_node(display: *mut c_void, id: c_int) -> io::Result<String> {
    let name = CString::new("Device Node").map_err(|_| invalid("invalid atom name"))?;
    // SAFETY: display belongs to the live worker; name is NUL-terminated.
    let atom = unsafe { XInternAtom(display, name.as_ptr(), 1) };
    if atom == 0 {
        return Err(invalid("Device Node property missing"));
    }
    let (mut actual, mut format, mut items, mut remaining) = (0, 0, 0, 0);
    let mut data: *mut c_uchar = std::ptr::null_mut();
    // SAFETY: output pointers refer to writable stack objects; only a bounded read is requested.
    let status = unsafe {
        XIGetProperty(
            display,
            id,
            atom,
            0,
            64,
            0,
            0,
            &mut actual,
            &mut format,
            &mut items,
            &mut remaining,
            &mut data,
        )
    };
    let result = if status != 0
        || actual != 31
        || format != 8
        || items == 0
        || items > 255
        || remaining != 0
        || data.is_null()
    {
        Err(invalid("malformed Device Node property"))
    } else {
        // SAFETY: successful XIGetProperty returns at least items bytes, capped above.
        let bytes = unsafe { std::slice::from_raw_parts(data, items as usize) };
        parse_node(bytes).map(str::to_owned)
    };
    if !data.is_null() {
        // SAFETY: Xlib allocates the returned property buffer, even on an error.
        unsafe {
            XFree(data.cast());
        }
    }
    result
}

fn observe() -> io::Result<String> {
    // SAFETY: NULL asks Xlib to authenticate the configured DISPLAY; ownership is local.
    let raw = unsafe { XOpenDisplay(std::ptr::null()) };
    if raw.is_null() {
        return Err(invalid("cannot open configured X display"));
    }
    let display = Display(raw);
    // SAFETY: display stays alive through every subsequent Xlib/XI request.
    let peer = peer_on_xlib_fd(unsafe { XConnectionNumber(display.0) })?;
    let (mut major, mut minor) = (2, 0);
    // SAFETY: version outputs are live stack integers; same owned display as peer check.
    if unsafe { XIQueryVersion(display.0, &mut major, &mut minor) } != 0 || major < 2 {
        return Err(invalid("XInput 2 unavailable"));
    }
    let mut count = 0;
    // SAFETY: XIAllDevices=0; returned allocation is released below.
    let info = unsafe { XIQueryDevice(display.0, 0, &mut count) };
    if info.is_null() || !(1..=1024).contains(&count) {
        if !info.is_null() {
            unsafe {
                XIFreeDeviceInfo(info);
            }
        }
        return Err(invalid("invalid XInput device listing"));
    }
    let result = (|| {
        // SAFETY: successful XIQueryDevice returns count entries; count has a strict cap.
        let slice = unsafe { std::slice::from_raw_parts(info, count as usize) };
        let mut devices = Vec::with_capacity(slice.len());
        for device in slice {
            if device.name.is_null() {
                return Err(invalid("missing XInput device name"));
            }
            // SAFETY: XIQueryDevice supplies NUL-terminated names for its live allocation.
            let name = unsafe { CStr::from_ptr(device.name) }
                .to_str()
                .map_err(|_| invalid("invalid XInput device name"))?;
            devices.push((device.id, name, device.use_type, device.enabled != 0));
        }
        let id = select_unique(&devices)?;
        let node = query_node(display.0, id)?;
        Ok(format!(
            "peer_pid={} peer_uid={} peer_gid={} xinput_id={} node={} (unverified; read-only)\n",
            peer.pid, peer.uid, peer.gid, id, node
        ))
    })();
    // SAFETY: this is the original allocation from XIQueryDevice.
    unsafe {
        XIFreeDeviceInfo(info);
    }
    result
}

fn drain(stream: &mut UnixStream, bytes: &mut Vec<u8>) -> io::Result<bool> {
    let mut buffer = [0; 512];
    loop {
        match stream.read(&mut buffer) {
            Ok(0) => return Ok(true),
            Ok(n) => {
                if n > MAX_EVIDENCE.saturating_sub(bytes.len()) {
                    return Err(invalid("worker evidence too large"));
                }
                bytes.extend_from_slice(&buffer[..n]);
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Ok(false),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

fn supervise(mut command: Command, timeout: Duration) -> io::Result<String> {
    let (mut reader, writer) = UnixStream::pair()?;
    let (supervisor, worker_stdin) = UnixStream::pair()?;
    reader.set_nonblocking(true)?;
    command
        .stdin(Stdio::from(OwnedFd::from(worker_stdin)))
        .stdout(Stdio::from(OwnedFd::from(writer)))
        .stderr(Stdio::null());
    let mut child = command.spawn()?;
    // Command retains configured stdio after spawn. Close its copy of stdout
    // now, or the reader cannot see EOF even when the worker exits normally.
    drop(command);
    // The worker inherits the other end; the socket's peer credentials identify this parent.
    drop(supervisor);
    let result = collect(&mut child, &mut reader, timeout);
    if result.is_err() {
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}

fn collect(child: &mut Child, reader: &mut UnixStream, timeout: Duration) -> io::Result<String> {
    let deadline = Instant::now() + timeout;
    let mut bytes = Vec::new();
    let mut exited = None;
    let mut eof = false;
    loop {
        if Instant::now() >= deadline {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "XInput worker exceeded deadline",
            ));
        }
        if !eof {
            eof = drain(reader, &mut bytes)?;
        }
        if exited.is_none() {
            exited = child.try_wait()?;
        }
        if let Some(status) = exited {
            if !status.success() {
                return Err(invalid("XInput worker failed closed"));
            }
            if eof {
                return String::from_utf8(bytes).map_err(|_| invalid("invalid worker evidence"));
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
}

fn validate_evidence(evidence: &str) -> io::Result<()> {
    let fields: Vec<_> = evidence.trim_end_matches('\n').split(' ').collect();
    if fields.len() != 7
        || fields[5] != "(unverified;"
        || fields[6] != "read-only)"
        || !evidence.ends_with('\n')
        || evidence.len() > MAX_EVIDENCE
    {
        return Err(invalid("malformed worker evidence"));
    }
    fn number<'a>(field: &'a str, prefix: &str) -> io::Result<u32> {
        let value = field
            .strip_prefix(prefix)
            .ok_or_else(|| invalid("malformed worker evidence"))?;
        let parsed = value
            .parse::<u32>()
            .map_err(|_| invalid("malformed worker evidence"))?;
        if parsed == 0 && (prefix == "peer_pid=" || prefix == "xinput_id=") {
            return Err(invalid("malformed worker evidence"));
        }
        Ok(parsed)
    }
    number(fields[0], "peer_pid=")?;
    number(fields[1], "peer_uid=")?;
    number(fields[2], "peer_gid=")?;
    number(fields[3], "xinput_id=")?;
    parse_node(
        fields[4]
            .strip_prefix("node=")
            .ok_or_else(|| invalid("malformed worker evidence"))?
            .as_bytes(),
    )?;
    Ok(())
}

fn run() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() == 3 && args[1] == "READ_ONLY_LOCAL_X11" && args[2] == "--worker" {
        // SAFETY: getppid reads the kernel's current parent PID and has no side effects.
        require_supervisor(0, unsafe { getppid() })?;
        limit_worker_address_space()?;
        let evidence = observe()?;
        print!("{evidence}");
        return Ok(());
    }
    if args.len() != 2 || args[1] != "READ_ONLY_LOCAL_X11" {
        return Err(invalid("explicit READ_ONLY_LOCAL_X11 argument required"));
    }
    let mut command = Command::new(std::env::current_exe()?);
    command.arg("READ_ONLY_LOCAL_X11").arg("--worker");
    let evidence = supervise(command, DEADLINE)?;
    validate_evidence(&evidence)?;
    print!("{evidence}");
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("XInput connection probe unavailable: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::io::AsRawFd;
    use std::os::unix::net::UnixStream;

    #[test]
    fn address_space_cap_preserves_stricter_inherited_limits() {
        assert_eq!(
            capped_soft_limit(c_ulong::MAX, c_ulong::MAX),
            WORKER_AS_LIMIT
        );
        assert_eq!(
            capped_soft_limit(128 * 1024 * 1024, c_ulong::MAX),
            128 * 1024 * 1024
        );
        assert_eq!(
            capped_soft_limit(c_ulong::MAX, 256 * 1024 * 1024),
            256 * 1024 * 1024
        );
    }

    #[test]
    fn address_space_cap_applies_in_worker_without_limiting_parent() {
        let before = current_address_space_limit().unwrap();
        if std::env::var_os("DUO_PROBE_TEST_RLIMIT_CHILD").is_some() {
            limit_worker_address_space().unwrap();
            let after = current_address_space_limit().unwrap();
            assert_eq!(after.soft, capped_soft_limit(before.soft, before.hard));
            assert_eq!(after.hard, before.hard);
            return;
        }
        let mut command = Command::new(std::env::current_exe().unwrap());
        command
            .args([
                "--exact",
                "tests::address_space_cap_applies_in_worker_without_limiting_parent",
            ])
            .env("DUO_PROBE_TEST_RLIMIT_CHILD", "1");
        supervise(command, Duration::from_secs(3)).unwrap();
        assert_eq!(current_address_space_limit().unwrap(), before);
    }

    #[test]
    fn rejects_missing_duplicate_or_wrong_role() {
        assert!(select_unique(&[]).is_err());
        assert!(select_unique(&[(17, TARGET, 3, true), (18, TARGET, 3, true)]).is_err());
        assert!(select_unique(&[(17, TARGET, 5, true)]).is_err());
        assert!(select_unique(&[(17, TARGET, 3, false)]).is_err());
        assert_eq!(
            select_unique(&[(17, TARGET, 3, true), (18, "stylus", 3, true)]).unwrap(),
            17
        );
    }

    #[test]
    fn rejects_malformed_node_and_non_unix_domain() {
        for node in [
            "/dev/input/event",
            "/dev/input/event1\0",
            "/tmp/event1",
            "/dev/input/event1/../2",
        ] {
            assert!(parse_node(node.as_bytes()).is_err());
        }
        assert_eq!(
            parse_node(b"/dev/input/event12").unwrap(),
            "/dev/input/event12"
        );
        assert!(validate_domain(2, mem::size_of::<c_int>() as u32).is_err());
        assert!(validate_domain(1, 0).is_err());
    }

    #[test]
    fn peer_is_measured_on_supplied_socket_only() {
        let (client, _server) = UnixStream::pair().unwrap();
        assert_eq!(
            peer_on_xlib_fd(client.as_raw_fd()).unwrap().pid,
            std::process::id() as i32
        );
        assert!(peer_on_xlib_fd(-1).is_err());
    }

    #[test]
    fn internal_worker_requires_a_socket_created_by_its_parent() {
        let (client, _server) = UnixStream::pair().unwrap();
        assert!(require_supervisor(client.as_raw_fd(), std::process::id() as i32).is_ok());
        assert!(require_supervisor(client.as_raw_fd(), -1).is_err());
        assert!(require_supervisor(-1, std::process::id() as i32).is_err());
    }

    #[test]
    fn parent_collects_fast_exit_and_eof_without_waiting_for_deadline() {
        let mut echo = Command::new("/usr/bin/printf");
        echo.arg("ready");
        let start = Instant::now();
        assert_eq!(supervise(echo, Duration::from_secs(2)).unwrap(), "ready");
        assert_eq!(
            supervise(Command::new("/bin/true"), Duration::from_secs(2)).unwrap(),
            ""
        );
        assert!(start.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn parent_kills_and_reaps_stalled_worker() {
        let mut command = Command::new("/bin/sleep");
        command.arg("3");
        let start = Instant::now();
        let error = supervise(command, Duration::from_millis(50)).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
        assert!(start.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn parent_refuses_malformed_evidence() {
        let good = "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 (unverified; read-only)\n";
        assert!(validate_evidence(good).is_ok());
        for bad in [
            "",
            "peer_pid=0 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 (unverified; read-only)\n",
            "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/tmp/event12 (unverified; read-only)\n",
            "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 (unverified; read-only)\nextra",
        ] {
            assert!(validate_evidence(bad).is_err());
        }
    }

    #[test]
    fn parent_rejects_failed_or_oversized_worker() {
        let mut failed = Command::new("/bin/sh");
        failed
            .arg("-c")
            .arg("echo sensitive-worker-stderr >&2; exit 7");
        let start = Instant::now();
        let error = supervise(failed, Duration::from_secs(2)).unwrap_err();
        assert!(!error.to_string().contains("sensitive-worker-stderr"));
        assert!(start.elapsed() < Duration::from_secs(1));
        let mut large = Command::new("/usr/bin/printf");
        large.arg("%600s").arg("x");
        assert_eq!(
            supervise(large, Duration::from_secs(1)).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }
}
