//! Bounded raw RandR observations, not KDE logical geometry or write authority.
//! Panning and transform filter metadata are deliberately not captured. The caller
//! must provide process isolation, an Xlib error policy, and a request deadline.
use serde_json::{Value, json};
use std::collections::HashSet;
use std::io;
use std::os::raw::{c_char, c_int, c_uint, c_ulong, c_ushort, c_void};

const MAX_OUTPUTS: usize = 32;
const MAX_MODES: usize = 4096;
fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid or unstable raw RandR geometry",
    )
}

// Layouts transcribed from Xrandr.h / Xrender.h; XID and Time are unsigned long.
#[repr(C)]
struct Resources {
    timestamp: c_ulong,
    config: c_ulong,
    ncrtc: c_int,
    crtcs: *mut c_ulong,
    noutput: c_int,
    outputs: *mut c_ulong,
    nmode: c_int,
    modes: *mut Mode,
}
#[repr(C)]
struct Mode {
    id: c_ulong,
    width: c_uint,
    height: c_uint,
    clock: c_ulong,
    hs: c_uint,
    he: c_uint,
    ht: c_uint,
    skew: c_uint,
    vs: c_uint,
    ve: c_uint,
    vt: c_uint,
    name: *mut c_char,
    len: c_uint,
    flags: c_ulong,
}
#[repr(C)]
struct Output {
    timestamp: c_ulong,
    crtc: c_ulong,
    name: *mut c_char,
    len: c_int,
    mmw: c_ulong,
    mmh: c_ulong,
    connection: c_ushort,
    subpixel: c_ushort,
    ncrtc: c_int,
    crtcs: *mut c_ulong,
    nclone: c_int,
    clones: *mut c_ulong,
    nmode: c_int,
    preferred: c_int,
    modes: *mut c_ulong,
}
#[repr(C)]
struct Crtc {
    timestamp: c_ulong,
    x: c_int,
    y: c_int,
    width: c_uint,
    height: c_uint,
    mode: c_ulong,
    rotation: c_ushort,
    noutput: c_int,
    outputs: *mut c_ulong,
    rotations: c_ushort,
    npossible: c_int,
    possible: *mut c_ulong,
}
#[repr(C)]
struct Transform {
    pending: [[c_int; 3]; 3],
    pending_filter: *mut c_char,
    npending: c_int,
    pending_params: *mut c_int,
    current: [[c_int; 3]; 3],
    current_filter: *mut c_char,
    ncurrent: c_int,
    current_params: *mut c_int,
}
#[link(name = "Xrandr")]
unsafe extern "C" {
    fn XRRQueryVersion(d: *mut c_void, major: *mut c_int, minor: *mut c_int) -> c_int;
    fn XRRGetScreenResourcesCurrent(d: *mut c_void, root: c_ulong) -> *mut Resources;
    fn XRRFreeScreenResources(p: *mut Resources);
    fn XRRGetOutputInfo(d: *mut c_void, r: *mut Resources, id: c_ulong) -> *mut Output;
    fn XRRFreeOutputInfo(p: *mut Output);
    fn XRRGetCrtcInfo(d: *mut c_void, r: *mut Resources, id: c_ulong) -> *mut Crtc;
    fn XRRFreeCrtcInfo(p: *mut Crtc);
    fn XRRGetCrtcTransform(d: *mut c_void, id: c_ulong, p: *mut *mut Transform) -> c_int;
}
#[link(name = "X11")]
unsafe extern "C" {
    fn XDefaultRootWindow(d: *mut c_void) -> c_ulong;
    fn XGetGeometry(
        d: *mut c_void,
        drawable: c_ulong,
        root: *mut c_ulong,
        x: *mut c_int,
        y: *mut c_int,
        width: *mut c_uint,
        height: *mut c_uint,
        border: *mut c_uint,
        depth: *mut c_uint,
    ) -> c_int;
    fn XFree(p: *mut c_void) -> c_int;
}
unsafe extern "C" fn free_transform(p: *mut Transform) {
    unsafe {
        XFree(p.cast());
    }
}
struct Owned<T>(*mut T, unsafe extern "C" fn(*mut T));
impl<T> Owned<T> {
    fn new(p: *mut T, free: unsafe extern "C" fn(*mut T)) -> io::Result<Self> {
        if p.is_null() {
            Err(invalid())
        } else {
            Ok(Self(p, free))
        }
    }
}
impl<T> Drop for Owned<T> {
    fn drop(&mut self) {
        unsafe { (self.1)(self.0) }
    }
}
fn count<T>(p: *const T, n: c_int, max: usize) -> io::Result<usize> {
    let n = usize::try_from(n).map_err(|_| invalid())?;
    if n > max
        || (n != 0 && p.is_null())
        || (!p.is_null() && (p as usize) % std::mem::align_of::<T>() != 0)
    {
        return Err(invalid());
    }
    Ok(n)
}
unsafe fn array<'a, T>(p: *const T, n: c_int, max: usize) -> io::Result<&'a [T]> {
    let n = count(p, n, max)?;
    if n == 0 {
        Ok(&[])
    } else {
        Ok(unsafe { std::slice::from_raw_parts(p, n) })
    }
}
fn id(v: u64) -> io::Result<()> {
    if v == 0 || v > u32::MAX as u64 {
        Err(invalid())
    } else {
        Ok(())
    }
}
unsafe fn resource_ids(r: &Resources) -> io::Result<()> {
    for ids in [
        unsafe { array(r.outputs, r.noutput, MAX_OUTPUTS)? },
        unsafe { array(r.crtcs, r.ncrtc, MAX_OUTPUTS)? },
    ] {
        let mut seen = HashSet::new();
        for &v in ids {
            id(v as u64)?;
            if !seen.insert(v) {
                return Err(invalid());
            }
        }
    }
    let modes = unsafe { array(r.modes, r.nmode, MAX_MODES)? };
    let mut seen = HashSet::new();
    for m in modes {
        id(m.id as u64)?;
        if !seen.insert(m.id) {
            return Err(invalid());
        }
    }
    Ok(())
}

/// Reads only the supplied connection's default root. No connection is opened.
///
/// # Safety
/// `display` must be a live Xlib Display exclusively usable for these requests;
/// Xlib's process-global error handling and worker supervision are caller-owned.
pub(super) unsafe fn query(display: *mut c_void) -> io::Result<Value> {
    if display.is_null() {
        return Err(invalid());
    }
    unsafe {
        let (mut major, mut minor) = (1, 3);
        if XRRQueryVersion(display, &mut major, &mut minor) == 0 || major != 1 || minor < 3 {
            return Err(invalid());
        }
        let root = XDefaultRootWindow(display);
        id(root as u64)?;
        let (mut returned_root, mut x, mut y, mut w, mut h, mut border, mut depth) =
            (0, 0, 0, 0, 0, 0, 0);
        if XGetGeometry(
            display,
            root,
            &mut returned_root,
            &mut x,
            &mut y,
            &mut w,
            &mut h,
            &mut border,
            &mut depth,
        ) == 0
            || returned_root != root
        {
            return Err(invalid());
        }
        let resources = Owned::new(
            XRRGetScreenResourcesCurrent(display, root),
            XRRFreeScreenResources,
        )?;
        let r = &*resources.0;
        resource_ids(r)?;
        let mut outputs = Vec::new();
        for &output_id in array(r.outputs, r.noutput, MAX_OUTPUTS)? {
            let info = Owned::new(
                XRRGetOutputInfo(display, resources.0, output_id),
                XRRFreeOutputInfo,
            )?;
            let o = &*info.0;
            let name = std::str::from_utf8(array(o.name.cast::<u8>(), o.len, 128)?)
                .map_err(|_| invalid())?;
            count(o.crtcs, o.ncrtc, MAX_OUTPUTS)?;
            count(o.clones, o.nclone, MAX_OUTPUTS)?;
            count(o.modes, o.nmode, MAX_MODES)?;
            if o.preferred < 0 || o.preferred > o.nmode || o.connection > 2 || o.subpixel > 5 {
                return Err(invalid());
            }
            let crtc = if o.crtc == 0 {
                Value::Null
            } else {
                if !array(r.crtcs, r.ncrtc, MAX_OUTPUTS)?.contains(&o.crtc) {
                    return Err(invalid());
                }
                let info = Owned::new(
                    XRRGetCrtcInfo(display, resources.0, o.crtc),
                    XRRFreeCrtcInfo,
                )?;
                let c = &*info.0;
                if !array(c.outputs, c.noutput, MAX_OUTPUTS)?.contains(&output_id)
                    || !array(r.modes, r.nmode, MAX_MODES)?
                        .iter()
                        .any(|m| m.id == c.mode)
                {
                    return Err(invalid());
                }
                count(c.possible, c.npossible, MAX_OUTPUTS)?;
                let mut ptr = std::ptr::null_mut();
                let status = XRRGetCrtcTransform(display, o.crtc, &mut ptr);
                // Even an unsuccessful call may have returned an allocation.
                let transform = Owned::new(ptr, free_transform)?;
                if status == 0 {
                    return Err(invalid());
                }
                let t = &*transform.0;
                count(t.pending_params, t.npending, 128)?;
                count(t.current_params, t.ncurrent, 128)?;
                json!({"id":o.crtc,"timestamp":c.timestamp,"mode":c.mode,"x":c.x,"y":c.y,"width":c.width,"height":c.height,"rotation":c.rotation,"current":t.current,"pending":t.pending})
            };
            outputs.push(json!({"id":output_id,"name":name,"timestamp":o.timestamp,"connection":o.connection,"crtc":crtc}));
        }
        let end = Owned::new(
            XRRGetScreenResourcesCurrent(display, root),
            XRRFreeScreenResources,
        )?;
        let e = &*end.0;
        resource_ids(e)?;
        if (r.timestamp, r.config) != (e.timestamp, e.config) {
            return Err(invalid());
        }
        let result = json!({"schema":"raw_randr_v1","scope":"raw_prototype_without_panning","root":{"id":root,"width":w,"height":h},"timestamp":r.timestamp,"config_timestamp":r.config,"outputs":outputs});
        validate(&result)?;
        Ok(result)
    }
}

fn keys(v: &Value, names: &[&str]) -> io::Result<()> {
    let o = v.as_object().ok_or_else(invalid)?;
    if o.len() != names.len() || names.iter().any(|k| !o.contains_key(*k)) {
        return Err(invalid());
    }
    Ok(())
}
fn uint(v: &Value, min: u64, max: u64) -> io::Result<u64> {
    v.as_u64()
        .filter(|n| (min..=max).contains(n))
        .ok_or_else(invalid)
}
fn sint(v: &Value, min: i64, max: i64) -> io::Result<()> {
    v.as_i64()
        .filter(|n| (min..=max).contains(n))
        .map(|_| ())
        .ok_or_else(invalid)
}
fn matrix(v: &Value) -> io::Result<()> {
    let rows = v.as_array().filter(|a| a.len() == 3).ok_or_else(invalid)?;
    for row in rows {
        for n in row
            .as_array()
            .filter(|a| a.len() == 3)
            .ok_or_else(invalid)?
        {
            sint(n, i32::MIN as i64, i32::MAX as i64)?;
        }
    }
    Ok(())
}
/// Validates the exact bounded prototype schema without accessing X11.
pub(super) fn validate(v: &Value) -> io::Result<()> {
    keys(
        v,
        &[
            "schema",
            "scope",
            "root",
            "timestamp",
            "config_timestamp",
            "outputs",
        ],
    )?;
    if v["schema"] != "raw_randr_v1" || v["scope"] != "raw_prototype_without_panning" {
        return Err(invalid());
    }
    for k in ["timestamp", "config_timestamp"] {
        uint(&v[k], 0, u32::MAX as u64)?;
    }
    keys(&v["root"], &["id", "width", "height"])?;
    uint(&v["root"]["id"], 1, u32::MAX as u64)?;
    for k in ["width", "height"] {
        uint(&v["root"][k], 1, 65535)?;
    }
    let outputs = v["outputs"]
        .as_array()
        .filter(|a| a.len() <= MAX_OUTPUTS)
        .ok_or_else(invalid)?;
    let (mut ids, mut names, mut crtcs) = (
        HashSet::new(),
        HashSet::new(),
        std::collections::HashMap::new(),
    );
    for o in outputs {
        keys(o, &["id", "name", "timestamp", "connection", "crtc"])?;
        if !ids.insert(uint(&o["id"], 1, u32::MAX as u64)?) {
            return Err(invalid());
        }
        let name = o["name"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 128 && !s.chars().any(char::is_control))
            .ok_or_else(invalid)?;
        if !names.insert(name) {
            return Err(invalid());
        }
        uint(&o["timestamp"], 0, u32::MAX as u64)?;
        let connection = uint(&o["connection"], 0, 2)?;
        let c = &o["crtc"];
        if c.is_null() {
            continue;
        }
        if connection != 0 {
            return Err(invalid());
        }
        keys(
            c,
            &[
                "id",
                "timestamp",
                "mode",
                "x",
                "y",
                "width",
                "height",
                "rotation",
                "current",
                "pending",
            ],
        )?;
        let cid = uint(&c["id"], 1, u32::MAX as u64)?;
        // Cloned outputs may share a CRTC, but must report identical state.
        if let Some(previous) = crtcs.insert(cid, c) {
            if previous != c {
                return Err(invalid());
            }
        }
        uint(&c["timestamp"], 0, u32::MAX as u64)?;
        uint(&c["mode"], 1, u32::MAX as u64)?;
        for k in ["x", "y"] {
            sint(&c[k], -32768, 32767)?;
        }
        for k in ["width", "height"] {
            uint(&c[k], 1, 65535)?;
        }
        let rotation = uint(&c["rotation"], 1, 63)?;
        if !(rotation & 15).is_power_of_two() {
            return Err(invalid());
        }
        matrix(&c["current"])?;
        matrix(&c["pending"])?;
    }
    Ok(())
}
/// Requires exactly two successful, validated, identical observations; no retries.
pub(super) fn stable_pair(mut read: impl FnMut() -> io::Result<Value>) -> io::Result<Value> {
    let first = read()?;
    validate(&first)?;
    let second = read()?;
    validate(&second)?;
    if first != second {
        return Err(invalid());
    }
    Ok(second)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(target_pointer_width = "64")]
    #[test]
    fn lp64_layout_matches_compiled_system_header_measurements() {
        assert_eq!(std::mem::size_of::<Resources>(), 64);
        assert_eq!(std::mem::size_of::<Mode>(), 80);
        assert_eq!(std::mem::size_of::<Output>(), 96);
        assert_eq!(std::mem::size_of::<Crtc>(), 64);
        assert_eq!(std::mem::size_of::<Transform>(), 128);
        assert_eq!(std::mem::offset_of!(Transform, pending), 0);
        assert_eq!(std::mem::offset_of!(Transform, current), 64);
    }

    fn sample() -> Value {
        json!({"schema":"raw_randr_v1","scope":"raw_prototype_without_panning","root":{"id":1,"width":1920,"height":1080},"timestamp":1,"config_timestamp":2,"outputs":[{"id":2,"name":"DP-1","timestamp":1,"connection":0,"crtc":{"id":3,"timestamp":1,"mode":4,"x":0,"y":0,"width":1920,"height":1080,"rotation":1,"current":[[65536,0,0],[0,65536,0],[0,0,65536]],"pending":[[65536,0,0],[0,65536,0],[0,0,65536]]}}]})
    }
    #[test]
    fn schema_and_bounds() {
        let good = sample();
        assert!(validate(&good).is_ok());
        for (pointer, bad) in [
            ("/root/width", json!(0)),
            ("/timestamp", json!(4294967296u64)),
            ("/outputs/0/name", json!("x".repeat(129))),
            ("/outputs/0/connection", json!(3)),
            ("/outputs/0/crtc/rotation", json!(3)),
            ("/outputs/0/crtc/current/0/0", json!(2147483648i64)),
            ("/outputs/0/crtc/x", json!(32768)),
            ("/outputs/0/id", json!(0)),
            ("/outputs/0/crtc/pending", json!([])),
            ("/outputs/0/timestamp", json!(1.0)),
        ] {
            let mut v = good.clone();
            *v.pointer_mut(pointer).unwrap() = bad;
            assert!(validate(&v).is_err(), "{pointer}");
        }
        let mut v = good.clone();
        v["extra"] = json!(true);
        assert!(validate(&v).is_err());
        let mut v = good.clone();
        v.as_object_mut().unwrap().remove("scope");
        assert!(validate(&v).is_err());
        let mut v = good.clone();
        v["outputs"] = json!(vec![good["outputs"][0].clone(); 33]);
        assert!(validate(&v).is_err());
        let mut v = good.clone();
        v["outputs"]
            .as_array_mut()
            .unwrap()
            .push(good["outputs"][0].clone());
        assert!(validate(&v).is_err());
    }
    #[test]
    fn stable_and_errors() {
        assert!(stable_pair(|| Ok(sample())).is_ok());
        let mut n = 0;
        assert!(
            stable_pair(|| {
                n += 1;
                let mut v = sample();
                v["timestamp"] = json!(n);
                Ok(v)
            })
            .is_err()
        );
        assert_eq!(n, 2);
        let mut n = 0;
        let e = stable_pair(|| {
            n += 1;
            Err(io::Error::new(io::ErrorKind::BrokenPipe, "read"))
        })
        .unwrap_err();
        assert_eq!(e.kind(), io::ErrorKind::BrokenPipe);
        assert_eq!(n, 1);
        let mut n = 0;
        assert!(
            stable_pair(|| {
                n += 1;
                if n == 2 { Err(invalid()) } else { Ok(sample()) }
            })
            .is_err()
        );
        let mut n = 0;
        assert!(
            stable_pair(|| {
                n += 1;
                Ok(Value::Null)
            })
            .is_err()
        );
        assert_eq!(n, 1);
    }
    #[test]
    fn pointer_count_bounds() {
        let p = &1u32 as *const u32;
        assert_eq!(count::<u32>(std::ptr::null(), 0, 32).unwrap(), 0);
        assert!(count::<u32>(std::ptr::null(), 1, 32).is_err());
        assert!(count(p, -1, 32).is_err());
        assert!(count(p, 33, 32).is_err());
        assert!(count(p, 32, 32).is_ok());
        assert!(count::<u32>(1usize as *const u32, 1, 32).is_err());
    }
}
