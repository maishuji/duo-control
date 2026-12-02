//! Opt-in read-only observation of the GUI's existing GTK X11 connection.
//! A peer PID alone does not bind KScreen, XInput, a logind seat or a device.

use libadwaita::{glib, gtk, prelude::*};
use std::ffi::{c_int, c_void};
use std::io;
use std::mem;

use glib::translate::{IntoGlib, ToGlibPtr};

#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PeerCredentials {
    pub pid: i32,
    pub uid: u32,
    pub gid: u32,
}

#[link(name = "gtk-4")]
unsafe extern "C" {
    fn gdk_x11_display_get_type() -> glib::ffi::GType;
    fn gdk_x11_display_get_xdisplay(display: *mut gtk::gdk::ffi::GdkDisplay) -> *mut c_void;
}

#[link(name = "X11")]
unsafe extern "C" {
    fn XConnectionNumber(display: *mut c_void) -> c_int;
}

unsafe extern "C" {
    fn getsockopt(
        fd: c_int,
        level: c_int,
        option: c_int,
        value: *mut c_void,
        length: *mut u32,
    ) -> c_int;
}

fn require_unix_domain(domain: c_int, size: u32) -> io::Result<()> {
    if size as usize != mem::size_of::<c_int>() || domain != 1 {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "GTK X11 connection is not a local Unix socket",
        ));
    }
    Ok(())
}

fn socket_peer(fd: c_int) -> io::Result<PeerCredentials> {
    let mut domain: c_int = 0;
    let mut domain_size = mem::size_of::<c_int>() as u32;
    // Linux SOL_SOCKET=1, SO_DOMAIN=39 and AF_UNIX=1. Reject remote
    // transports before interpreting SO_PEERCRED as a local server peer.
    // SAFETY: getsockopt writes at most domain_size bytes to a live integer.
    let domain_result = unsafe {
        getsockopt(
            fd,
            1,
            39,
            (&mut domain as *mut c_int).cast(),
            &mut domain_size,
        )
    };
    if domain_result != 0 {
        return Err(io::Error::last_os_error());
    }
    require_unix_domain(domain, domain_size)?;
    let mut peer = PeerCredentials {
        pid: 0,
        uid: 0,
        gid: 0,
    };
    let mut size = mem::size_of::<PeerCredentials>() as u32;
    // SAFETY: Linux SO_PEERCRED writes at most size bytes to a live stack
    // struct; the supplied socklen_t pointer is valid for this call.
    let result = unsafe {
        getsockopt(
            fd,
            1,
            17,
            (&mut peer as *mut PeerCredentials).cast(),
            &mut size,
        )
    };
    if result != 0 {
        return Err(io::Error::last_os_error());
    }
    if size as usize != mem::size_of::<PeerCredentials>() || peer.pid <= 0 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid local X11 socket peer credentials",
        ));
    }
    Ok(peer)
}

/// Inspect GTK's own live X11 socket on its main thread, without opening an
/// additional display or taking ownership of GDK's file descriptor.
pub fn active_gtk_x11_peer() -> io::Result<PeerCredentials> {
    let display = gtk::gdk::Display::default()
        .ok_or_else(|| io::Error::other("GTK has no active display"))?;
    // SAFETY: the live GTK display is a GObject and these ABI functions only
    // check its runtime type; Wayland and other backends are refused below.
    let is_x11 = unsafe {
        glib::gobject_ffi::g_type_is_a(display.type_().into_glib(), gdk_x11_display_get_type()) != 0
    };
    if !is_x11 {
        return Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "GTK is not using its X11 backend",
        ));
    }
    let gdk_display: *mut gtk::gdk::ffi::GdkDisplay = display.to_glib_none().0;
    // SAFETY: type check above, and the display stays alive until this
    // function returns. Neither pointer nor Xlib's fd is owned by us.
    let xdisplay = unsafe { gdk_x11_display_get_xdisplay(gdk_display) };
    if xdisplay.is_null() {
        return Err(io::Error::other("GTK X11 display has no Xlib connection"));
    }
    // SAFETY: xdisplay is the borrowed, live Xlib Display returned by GDK.
    let fd = unsafe { XConnectionNumber(xdisplay) };
    if fd < 0 {
        return Err(io::Error::other("GTK X11 connection has no socket"));
    }
    socket_peer(fd)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::fd::AsRawFd;
    use std::os::unix::net::UnixStream;

    #[test]
    fn peer_read_uses_the_supplied_live_unix_socket() {
        let (client, _server) = UnixStream::pair().unwrap();
        let peer = socket_peer(client.as_raw_fd()).unwrap();
        assert_eq!(peer.pid, std::process::id() as i32);
    }

    #[test]
    fn peer_domain_refuses_remote_or_malformed_socket_evidence() {
        assert!(require_unix_domain(2, mem::size_of::<c_int>() as u32).is_err());
        assert!(require_unix_domain(1, 0).is_err());
    }

    #[test]
    fn peer_read_refuses_a_non_socket_or_closed_descriptor() {
        let file = std::fs::File::open("/dev/null").unwrap();
        assert!(socket_peer(file.as_raw_fd()).is_err());
        assert!(socket_peer(-1).is_err());
    }
}
