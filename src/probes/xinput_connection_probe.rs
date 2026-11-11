//! Opt-in, read-only XInput connection experiment. Run explicitly as
//! `xinput-connection-probe READ_ONLY_LOCAL_X11`; never use as write authority.
//! Explicit READ_ONLY_LOCAL_X11_RANDR also captures raw geometry on that connection.
//! The normal entry point kills and reaps its worker if Xlib or the server stalls.
//! The internal worker requires a parent-created Unix socket on stdin. A caller
//! that deliberately fabricates that internal protocol could bypass the deadline;
//! this prototype is not a security boundary against a malicious local caller.
//! The Linux RLIMIT_AS cap applies only to the child worker's virtual address
//! space, not to the parent, the X server, or total system memory.

#[cfg(not(target_os = "linux"))]
compile_error!("the XInput connection probe requires Linux RLIMIT_AS and SO_PEERCRED");

mod xrandr_geometry;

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
const MAX_GEOMETRY_EVIDENCE: usize = 64 * 1024;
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

// XIGetProperty returns packed, host-order 32-bit items in its data buffer;
// c_long is only used for the request's offset and length, not the data stride.
fn decode_matrix(
    actual: c_ulong,
    float_atom: c_ulong,
    format: c_int,
    items: c_ulong,
    remaining: c_ulong,
    words: &[u32],
    count: usize,
) -> io::Result<Vec<f32>> {
    if float_atom == 0
        || actual != float_atom
        || format != 32
        || items != count as c_ulong
        || remaining != 0
        || words.len() != count
    {
        return Err(invalid("malformed XInput matrix property"));
    }
    let values: Vec<f32> = words.iter().map(|&word| f32::from_bits(word)).collect();
    if count != 9 {
        return Err(invalid("invalid matrix size"));
    }
    // The bottom row is [0, 0, 1], so the determinant is the 2x2 minor.
    let (a, b, c, d) = (
        values[0] as f64,
        values[1] as f64,
        values[3] as f64,
        values[4] as f64,
    );
    let determinant = a * d - b * c;
    if !values.iter().all(|value| value.is_finite())
        || values[6..] != [0.0, 0.0, 1.0]
        || !determinant.is_finite()
        || determinant == 0.0
    {
        return Err(invalid("invalid XInput affine matrix"));
    }
    Ok(values)
}

fn packed_matrix_words(bytes: &[u8]) -> io::Result<[u32; 9]> {
    if bytes.len() != 9 * mem::size_of::<u32>() {
        return Err(invalid("invalid packed matrix length"));
    }
    Ok(std::array::from_fn(|index| {
        let start = index * 4;
        u32::from_ne_bytes([
            bytes[start],
            bytes[start + 1],
            bytes[start + 2],
            bytes[start + 3],
        ])
    }))
}

fn query_matrix(display: *mut c_void, id: c_int, name: &str, count: usize) -> io::Result<Vec<f32>> {
    if count != 9 {
        return Err(invalid("invalid matrix size"));
    }
    let name = CString::new(name).map_err(|_| invalid("invalid matrix atom name"))?;
    let float_name = c"FLOAT";
    // SAFETY: display is owned by observe; both names are NUL-terminated.
    let atom = unsafe { XInternAtom(display, name.as_ptr(), 1) };
    let float_atom = unsafe { XInternAtom(display, float_name.as_ptr(), 1) };
    if atom == 0 || float_atom == 0 {
        return Err(invalid("XInput matrix atom missing"));
    }
    let (mut actual, mut format, mut items, mut remaining) = (0, 0, 0, 0);
    let mut data: *mut c_uchar = std::ptr::null_mut();
    // SAFETY: outputs are initialized stack slots; count is fixed at 9,
    // and XIGetProperty length is measured in 32-bit units. No setter is called.
    let status = unsafe {
        XIGetProperty(
            display,
            id,
            atom,
            0,
            count as c_long,
            0,
            float_atom,
            &mut actual,
            &mut format,
            &mut items,
            &mut remaining,
            &mut data,
        )
    };
    let result = if status != 0
        || data.is_null()
        || actual != float_atom
        || format != 32
        || items != count as c_ulong
        || remaining != 0
    {
        Err(invalid("XInput matrix property unavailable"))
    } else {
        // SAFETY: a successful format-32 result with exactly nine items has
        // 36 packed bytes; no pointer is dereferenced on malformed metadata.
        let bytes = unsafe { std::slice::from_raw_parts(data, count * mem::size_of::<u32>()) };
        packed_matrix_words(bytes).and_then(|words| {
            decode_matrix(actual, float_atom, format, items, remaining, &words, count)
        })
    };
    if !data.is_null() {
        // SAFETY: XIGetProperty transfers one Xlib allocation regardless of status.
        unsafe {
            XFree(data.cast());
        }
    }
    result
}

fn matrix_field(values: &[f32]) -> String {
    values
        .iter()
        .map(|value| format!("{value:e}"))
        .collect::<Vec<_>>()
        .join(",")
}

fn parse_matrix_field(field: &str, prefix: &str, count: usize) -> io::Result<()> {
    let raw = field
        .strip_prefix(prefix)
        .ok_or_else(|| invalid("malformed worker evidence"))?;
    let parts: Vec<_> = raw.split(',').collect();
    if parts.len() != count || parts.iter().any(|part| part.is_empty()) {
        return Err(invalid("malformed worker matrix evidence"));
    }
    let values: Vec<f32> = parts
        .iter()
        .map(|part| {
            part.parse::<f32>()
                .map_err(|_| invalid("malformed worker matrix evidence"))
        })
        .collect::<io::Result<_>>()?;
    let words: Vec<u32> = values.iter().map(|value| value.to_bits()).collect();
    decode_matrix(1, 1, 32, count as c_ulong, 0, &words, count)?;
    Ok(())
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

fn stable_matrix_pair<F>(mut read: F) -> io::Result<(Vec<f32>, Vec<f32>)>
where
    F: FnMut(&'static str) -> io::Result<Vec<f32>>,
{
    let ctm = read("Coordinate Transformation Matrix")?;
    let calibration = read("libinput Calibration Matrix")?;
    let ctm_again = read("Coordinate Transformation Matrix")?;
    let calibration_again = read("libinput Calibration Matrix")?;
    // These are sequential observations on one connection, not an atomic
    // snapshot. In particular, a change-and-revert (ABA) can go undetected.
    let same_bits = |first: &[f32], second: &[f32]| {
        first.len() == 9
            && second.len() == 9
            && first
                .iter()
                .zip(second)
                .all(|(left, right)| left.to_bits() == right.to_bits())
    };
    if !same_bits(&ctm, &ctm_again) || !same_bits(&calibration, &calibration_again) {
        return Err(invalid("XInput matrix pair changed between reads"));
    }
    Ok((ctm, calibration))
}

fn observe(with_geometry: bool) -> io::Result<String> {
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
        let (ctm, calibration) = stable_matrix_pair(|name| query_matrix(display.0, id, name, 9))?;
        let geometry = if with_geometry {
            let value = xrandr_geometry::stable_pair(|| {
                // SAFETY: this is the same live Display used for the peer and XI2 reads.
                unsafe { xrandr_geometry::query(display.0) }
            })?;
            format!(" randr={}", geometry_field(&value))
        } else {
            String::new()
        };
        Ok(format!(
            "peer_pid={} peer_uid={} peer_gid={} xinput_id={} node={} ctm={} calibration={}{} (unverified; read-only)\n",
            peer.pid,
            peer.uid,
            peer.gid,
            id,
            node,
            matrix_field(&ctm),
            matrix_field(&calibration),
            geometry
        ))
    })();
    // SAFETY: this is the original allocation from XIQueryDevice.
    unsafe {
        XIFreeDeviceInfo(info);
    }
    result
}

fn drain(stream: &mut UnixStream, bytes: &mut Vec<u8>, limit: usize) -> io::Result<bool> {
    let mut buffer = [0; 512];
    loop {
        match stream.read(&mut buffer) {
            Ok(0) => return Ok(true),
            Ok(n) => {
                if n > limit.saturating_sub(bytes.len()) {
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

fn supervise(command: Command, timeout: Duration) -> io::Result<String> {
    supervise_bounded(command, timeout, MAX_EVIDENCE)
}

fn supervise_bounded(mut command: Command, timeout: Duration, limit: usize) -> io::Result<String> {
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
    let result = collect(&mut child, &mut reader, timeout, limit);
    if result.is_err() {
        let _ = child.kill();
        let _ = child.wait();
    }
    result
}

fn collect(
    child: &mut Child,
    reader: &mut UnixStream,
    timeout: Duration,
    limit: usize,
) -> io::Result<String> {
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
            eof = drain(reader, &mut bytes, limit)?;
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
    let fields: Vec<_> = evidence
        .strip_suffix('\n')
        .unwrap_or(evidence)
        .split(' ')
        .collect();
    if fields.len() != 9
        || fields[7] != "(unverified;"
        || fields[8] != "read-only)"
        || !evidence.ends_with('\n')
        || evidence.len() > MAX_EVIDENCE
    {
        return Err(invalid("malformed worker evidence"));
    }
    fn number<'a>(field: &'a str, prefix: &str) -> io::Result<u32> {
        let value = field
            .strip_prefix(prefix)
            .ok_or_else(|| invalid("malformed worker evidence"))?;
        if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(invalid("malformed worker evidence"));
        }
        let parsed = value
            .parse::<u32>()
            .map_err(|_| invalid("malformed worker evidence"))?;
        if (parsed == 0 || parsed > i32::MAX as u32)
            && (prefix == "peer_pid=" || prefix == "xinput_id=")
        {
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
    parse_matrix_field(fields[5], "ctm=", 9)?;
    parse_matrix_field(fields[6], "calibration=", 9)?;
    Ok(())
}

fn geometry_field(value: &serde_json::Value) -> String {
    // Compact JSON contains spaces only inside strings. Canonical re-encoding
    // also lets the parent reject duplicate keys and ambiguous wire forms.
    value.to_string().replace(' ', "\\u0020")
}

fn validate_for_mode(evidence: &str, with_geometry: bool) -> io::Result<()> {
    if !with_geometry {
        return validate_evidence(evidence);
    }
    if !evidence.ends_with('\n') || evidence.len() > MAX_GEOMETRY_EVIDENCE {
        return Err(invalid("malformed raw geometry evidence"));
    }
    let fields: Vec<_> = evidence
        .strip_suffix('\n')
        .unwrap_or(evidence)
        .split(' ')
        .collect();
    if fields.len() != 10 {
        return Err(invalid("missing raw geometry evidence"));
    }
    let base = format!("{} {} {}\n", fields[..7].join(" "), fields[8], fields[9]);
    validate_evidence(&base)?;
    let raw = fields[7]
        .strip_prefix("randr=")
        .ok_or_else(|| invalid("missing raw geometry field"))?;
    let geometry: serde_json::Value =
        serde_json::from_str(raw).map_err(|_| invalid("invalid raw geometry JSON"))?;
    xrandr_geometry::validate(&geometry)?;
    if raw != geometry_field(&geometry) {
        return Err(invalid("noncanonical raw geometry JSON"));
    }
    Ok(())
}

fn run() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    let with_geometry = args
        .get(1)
        .is_some_and(|arg| arg == "READ_ONLY_LOCAL_X11_RANDR");
    let valid_mode = with_geometry || args.get(1).is_some_and(|arg| arg == "READ_ONLY_LOCAL_X11");
    if args.len() == 3 && valid_mode && args[2] == "--worker" {
        // SAFETY: getppid reads the kernel's current parent PID and has no side effects.
        require_supervisor(0, unsafe { getppid() })?;
        limit_worker_address_space()?;
        let evidence = observe(with_geometry)?;
        validate_for_mode(&evidence, with_geometry)?;
        print!("{evidence}");
        return Ok(());
    }
    if args.len() != 2 || !valid_mode {
        return Err(invalid(
            "explicit READ_ONLY_LOCAL_X11 or READ_ONLY_LOCAL_X11_RANDR argument required",
        ));
    }
    let mut command = Command::new(std::env::current_exe()?);
    command.arg(&args[1]).arg("--worker");
    let evidence = if with_geometry {
        supervise_bounded(command, DEADLINE, MAX_GEOMETRY_EVIDENCE)?
    } else {
        supervise(command, DEADLINE)?
    };
    validate_for_mode(&evidence, with_geometry)?;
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
    fn geometry_mode_requires_and_validates_its_own_payload_without_downgrade() {
        let base = "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 ctm=1,0,0,0,1,0,0,0,1 calibration=1,0,0,0,1,0,0,0,1 (unverified; read-only)\n";
        let geometry = serde_json::json!({"schema":"raw_randr_v1", "scope":"raw_prototype_without_panning",
            "root":{"id":1,"width":1920,"height":1080}, "timestamp":0,"config_timestamp":0,"outputs":[]});
        let evidence = base.replace(
            " (unverified;",
            &format!(" randr={} (unverified;", geometry),
        );
        assert!(validate_for_mode(&evidence, true).is_ok());
        assert!(validate_for_mode(base, true).is_err());
        assert!(validate_for_mode(&evidence, false).is_err());
        assert!(validate_for_mode(&evidence.replace("raw_randr_v1", "unknown"), true).is_err());
        assert!(
            validate_for_mode(&evidence.replace("\"width\":1920", "\"width\":0"), true).is_err()
        );
        assert!(validate_for_mode(&(evidence.clone() + "\n"), true).is_err());
    }

    #[test]
    fn geometry_wire_names_round_trip_and_duplicate_keys_are_refused() {
        let base = "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 ctm=1,0,0,0,1,0,0,0,1 calibration=1,0,0,0,1,0,0,0,1 (unverified; read-only)\n";
        let geometry = serde_json::json!({"schema":"raw_randr_v1", "scope":"raw_prototype_without_panning",
            "root":{"id":1,"width":1920,"height":1080}, "timestamp":0,"config_timestamp":0,
            "outputs":[{"id":2,"name":"DP test\\path","timestamp":0,"connection":1,"crtc":null}]});
        let field = geometry_field(&geometry);
        assert!(!field.contains(' '));
        assert!(field.contains("DP\\u0020test\\\\path"));
        let evidence = base.replace(" (unverified;", &format!(" randr={field} (unverified;"));
        assert!(validate_for_mode(&evidence, true).is_ok());
        let duplicate = evidence.replace("\"schema\":", "\"schema\":\"raw_randr_v1\",\"schema\":");
        assert!(validate_for_mode(&duplicate, true).is_err());
    }

    #[test]
    fn geometry_transport_keeps_old_limit_and_enforces_its_own_boundary() {
        let command = |width| {
            let mut command = Command::new("/bin/sh");
            command.args(["-c", &format!("printf '%{width}s' x")]);
            command
        };
        assert!(supervise(command(1024), Duration::from_secs(2)).is_err());
        assert_eq!(
            supervise_bounded(command(1024), Duration::from_secs(2), MAX_GEOMETRY_EVIDENCE)
                .unwrap()
                .len(),
            1024
        );
        assert_eq!(
            supervise_bounded(
                command(65536),
                Duration::from_secs(2),
                MAX_GEOMETRY_EVIDENCE
            )
            .unwrap()
            .len(),
            MAX_GEOMETRY_EVIDENCE
        );
        assert!(
            supervise_bounded(
                command(65537),
                Duration::from_secs(2),
                MAX_GEOMETRY_EVIDENCE
            )
            .is_err()
        );
    }

    #[test]
    fn parent_refuses_malformed_evidence() {
        let good = "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 (unverified; read-only)\n";
        assert!(validate_evidence(good).is_err()); // Identity alone cannot establish matrix evidence.
        let with_matrices = "peer_pid=12 peer_uid=0 peer_gid=0 xinput_id=17 node=/dev/input/event12 ctm=1,0,0,0,1,0,0,0,1 calibration=1,0,0,0,0.485830,0.291498,0,0,1 (unverified; read-only)\n";
        assert!(validate_evidence(with_matrices).is_ok());
        for bad in [
            with_matrices.replace("ctm=1,0,0,0,1", "ctm=1,0,0,0,0"),
            with_matrices.replace("calibration=1,0,0,0,0.485830", "calibration=1,0,0,0,NaN"),
            with_matrices.replace("ctm=1,0,0,0,1,0,0,0,1", "ctm=1,0,0,0,1,0,0,0,2"),
            with_matrices.replace(
                "calibration=1,0,0,0,0.485830,0.291498,0,0,1",
                "calibration=1,0,0,0,1,0",
            ),
            with_matrices.replace(
                "calibration=1,0,0,0,0.485830,0.291498",
                "calibration=1,0,0,0,0,0",
            ),
            with_matrices.replace("peer_pid=12", "peer_pid=+12"),
            with_matrices.replace("peer_pid=12", "peer_pid=2147483648"),
            with_matrices.replace("read-only)\n", "read-only)\n\n"),
        ] {
            assert!(validate_evidence(&bad).is_err(), "accepted {bad}");
        }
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
    fn fake_xi_properties_require_exact_float_affine_payloads() {
        let identity = [1.0_f32, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
        let bytes: Vec<u8> = identity
            .iter()
            .flat_map(|value| value.to_bits().to_ne_bytes())
            .collect();
        let words = packed_matrix_words(&bytes).unwrap();
        assert!(packed_matrix_words(&bytes[..24]).is_err());
        assert_eq!(
            decode_matrix(42, 42, 32, 9, 0, &words, 9).unwrap(),
            identity
        );
        let calibration = [1.0_f32, 0.0, 0.0, 0.0, 0.485830, 0.291498, 0.0, 0.0, 1.0];
        let calibration_words: Vec<u32> = calibration.iter().map(|value| value.to_bits()).collect();
        assert_eq!(
            decode_matrix(42, 42, 32, 9, 0, &calibration_words, 9).unwrap(),
            calibration
        );
        assert!(decode_matrix(42, 42, 32, 6, 0, &calibration_words[..6], 9).is_err());
        assert!(decode_matrix(41, 42, 32, 9, 0, &calibration_words, 9).is_err());
        assert!(decode_matrix(42, 42, 32, 9, 4, &calibration_words, 9).is_err());
        #[cfg(target_pointer_width = "64")]
        assert_eq!(mem::size_of::<c_long>(), 8);
        for (actual, format, items, remaining) in [
            (41, 32, 9, 0),
            (42, 8, 9, 0),
            (42, 32, 8, 0),
            (42, 32, 10, 0),
            (42, 32, 9, 4),
        ] {
            assert!(decode_matrix(actual, 42, format, items, remaining, &words, 9).is_err());
        }
        for bad in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
            let mut corrupt = words.clone();
            corrupt[0] = bad.to_bits();
            assert!(decode_matrix(42, 42, 32, 9, 0, &corrupt, 9).is_err());
        }
        let mut singular = words.clone();
        singular[4] = 0;
        assert!(decode_matrix(42, 42, 32, 9, 0, &singular, 9).is_err());
        let mut singular_calibration = calibration_words.clone();
        singular_calibration[4] = 0;
        assert!(decode_matrix(42, 42, 32, 9, 0, &singular_calibration, 9).is_err());
        let mut non_affine = words.clone();
        non_affine[8] = 2.0_f32.to_bits();
        assert!(decode_matrix(42, 42, 32, 9, 0, &non_affine, 9).is_err());
        assert!(decode_matrix(42, 42, 32, 9, 0, &words[..6], 9).is_err());
    }

    #[test]
    fn stable_pair_reads_both_properties_twice_in_order() {
        let ctm = vec![1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
        let calibration = vec![1.0, 0.0, 0.0, 0.0, 0.485830, 0.291498, 0.0, 0.0, 1.0];
        let expected = [
            "Coordinate Transformation Matrix",
            "libinput Calibration Matrix",
            "Coordinate Transformation Matrix",
            "libinput Calibration Matrix",
        ];
        let mut seen = Vec::new();
        let pair = stable_matrix_pair(|name| {
            seen.push(name);
            if name == expected[0] {
                Ok(ctm.clone())
            } else {
                Ok(calibration.clone())
            }
        })
        .unwrap();
        assert_eq!(seen, expected);
        assert_eq!(pair, (ctm, calibration));
    }

    #[test]
    fn drift_in_either_property_or_float_bits_rejects_pair() {
        let identity = vec![1.0_f32, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
        for (changed_read, changed_index, changed_value) in [
            (2, 2, 0.25), // CTM translation drift.
            (3, 4, 0.5),  // Calibration scale drift.
            (2, 2, -0.0), // Equal floats can have different bits.
        ] {
            let mut calls = 0;
            let result = stable_matrix_pair(|_| {
                let read = calls;
                calls += 1;
                let mut value = identity.clone();
                if read == changed_read {
                    value[changed_index] = changed_value;
                }
                Ok(value)
            });
            assert!(
                result.is_err(),
                "accepted bitwise drift in read {changed_read}"
            );
            assert_eq!(calls, 4);
        }
    }

    #[test]
    fn any_pair_read_error_fails_closed() {
        let identity = vec![1.0_f32, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
        for failed_read in 0..4 {
            let mut calls = 0;
            let result = stable_matrix_pair(|_| {
                let read = calls;
                calls += 1;
                if read == failed_read {
                    Err(invalid("fake XIGetProperty failure"))
                } else {
                    Ok(identity.clone())
                }
            });
            assert!(result.is_err(), "accepted error in read {failed_read}");
            assert_eq!(calls, failed_read + 1);
        }
    }

    #[test]
    fn parent_accepts_serialized_finite_matrices_and_rejects_oversized_numbers() {
        let ctm = [1.0_f32, 0.0, 0.25, 0.0, 1.0, -0.5, 0.0, 0.0, 1.0];
        let cal = [1.0_f32, 0.0, 0.0, 0.0, 0.485830, 0.291498, 0.0, 0.0, 1.0];
        let evidence = format!(
            "peer_pid=1 peer_uid=0 peer_gid=0 xinput_id=2 node=/dev/input/event1 ctm={} calibration={} (unverified; read-only)\n",
            matrix_field(&ctm),
            matrix_field(&cal)
        );
        assert!(validate_evidence(&evidence).is_ok());
        assert!(validate_evidence(&format!("{}{}", evidence, "x".repeat(512))).is_err());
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
