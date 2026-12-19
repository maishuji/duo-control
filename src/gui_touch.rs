//! Session-only finger routing. Keep the existing XInput transformation untouched.
use duo_control::touch_routing::{
    TouchMatrix, host::HostObservationSource, observe::ObservationSource, parse_touch_matrices,
    parse_xinput_identity, parse_xinput_touch_id, sysfs::Binding,
};
use libadwaita::{glib, gtk, prelude::*};
use std::{cell::RefCell, rc::Rc};
use std::{
    io::{self, BufRead, Write},
    process::{Command, Stdio},
    sync::mpsc,
    thread,
    time::Duration,
};

const FINGER: &str = "ELAN9009:00 04F3:2A5A";
const TRIAL: u64 = 15;

#[derive(Debug, Clone, PartialEq)]
struct Target {
    label: String,
    matrix: TouchMatrix,
}

fn layout_error() -> io::Error {
    io::Error::other(
        "Use both built-in panels at native resolution, without rotation or mirroring.",
    )
}

fn targets(layout: &str) -> io::Result<Vec<Target>> {
    let mut lines = layout.lines();
    let (width, height) = lines
        .next()
        .and_then(|line| line.split_once(", current "))
        .and_then(|(_, s)| s.split_once(','))
        .and_then(|(size, _)| size.split_once(" x "))
        .ok_or_else(layout_error)?;
    let number = |s: &str| s.parse::<u32>().map_err(|_| layout_error());
    let (width, height) = (number(width)?, number(height)?);
    let mut rectangles = Vec::new();
    for line in lines {
        let mut fields = line.split_whitespace();
        let Some(name) = fields.next() else { continue };
        if fields.next() != Some("connected") {
            continue;
        }
        let mut geometry = fields.next().ok_or_else(layout_error)?;
        if geometry == "primary" {
            geometry = fields.next().ok_or_else(layout_error)?;
        }
        if geometry.starts_with('(') {
            continue;
        }
        if fields.next() != Some("(normal") {
            return Err(layout_error());
        }
        let (size, pos) = geometry.split_once('+').ok_or_else(layout_error)?;
        let (w, h) = size.split_once('x').ok_or_else(layout_error)?;
        let (x, y) = pos.split_once('+').ok_or_else(layout_error)?;
        let (x, y, w, h) = (number(x)?, number(y)?, number(w)?, number(h)?);
        if w == 0
            || h == 0
            || x.checked_add(w).is_none_or(|r| r > width)
            || y.checked_add(h).is_none_or(|b| b > height)
            || rectangles.iter().any(|&(n, a, b, c, d)| {
                n == name || (x < a + c && a < x + w && y < b + d && b < y + h)
            })
        {
            return Err(layout_error());
        }
        rectangles.push((name, x, y, w, h));
    }
    rectangles.sort_by_key(|r| match r.0 {
        "eDP" => 0,
        "DisplayPort-0" => 1,
        _ => 2,
    });
    match rectangles.as_slice() {
        [
            ("eDP", x, y, 3840, 2400),
            ("DisplayPort-0", a, b, 3840, 1100),
            ..,
        ] if x == a && *y + 2400 == *b => (),
        _ => return Err(layout_error()),
    }
    let horizontal = |n| f64::from(n) / f64::from(width);
    let vertical = |n| f64::from(n) / f64::from(height);
    Ok(rectangles
        .into_iter()
        .map(|(name, x, y, w, h)| Target {
            label: match name {
                "eDP" => "Upper screen".into(),
                "DisplayPort-0" => "Lower screen".into(),
                _ => format!("External · {name} ({w} × {h})"),
            },
            matrix: TouchMatrix([
                horizontal(w),
                0.,
                horizontal(x),
                0.,
                vertical(h),
                vertical(y),
                0.,
                0.,
                1.,
            ]),
        })
        .collect())
}

fn matches_matrix(a: TouchMatrix, b: TouchMatrix) -> bool {
    a.0.iter().zip(b.0).all(|(x, y)| (x - y).abs() < 0.000002)
}

fn displays() -> io::Result<Vec<Target>> {
    let out = Command::new("/usr/bin/timeout")
        .args(["3", "/usr/bin/xrandr", "--query"])
        .env("LC_ALL", "C")
        .stdin(Stdio::null())
        .output()?;
    if !out.status.success() {
        return Err(io::Error::other("Cannot read X11 displays."));
    }
    targets(&String::from_utf8_lossy(&out.stdout))
}

#[derive(Debug, PartialEq)]
struct Device {
    id: u32,
    binding: Binding,
    calibration: TouchMatrix,
}

fn device() -> io::Result<Device> {
    if std::env::var("XDG_SESSION_TYPE").as_deref() != Ok("x11")
        || !std::env::var("DISPLAY").is_ok_and(|d| d.starts_with(':'))
        || std::fs::read_to_string("/sys/class/dmi/id/product_name")?.trim()
            != "ROG Zephyrus Duo 16 GX650RX_GX650RX"
    {
        return Err(io::Error::other("Requires a local GX650RX X11 session."));
    }
    let invalid =
        || io::Error::other("Cannot verify the ELAN finger touchscreen or its X11 mapping.");
    let host = HostObservationSource::new();
    let id = parse_xinput_touch_id(&host.xinput_list_short()?).map_err(|_| invalid())?;
    let props = host.xinput_props(id)?;
    let (node, vendor, product) = parse_xinput_identity(&props).map_err(|_| invalid())?;
    let matrices = parse_touch_matrices(&props).map_err(|_| invalid())?;
    if (vendor, product) != (0x04f3, 0x2a5a)
        || props.lines().next() != Some(format!("Device '{FINGER}':").as_str())
        || matrices.transformation != TouchMatrix::IDENTITY
    {
        return Err(invalid());
    }
    let binding = host.bind_node(&node, None).map_err(|_| invalid())?;
    if std::fs::read_to_string(binding.event_path.join("device/name"))?.trim() != FINGER {
        return Err(invalid());
    }
    Ok(Device {
        id,
        binding,
        calibration: matrices.calibration,
    })
}

#[cfg(test)]
#[test]
#[ignore = "read-only check on the owner's X11 session"]
fn inspect_touch_choices() {
    let current = device().unwrap();
    let choices = displays().unwrap();
    for item in choices {
        println!(
            "{} active={}",
            item.label,
            matches_matrix(current.calibration, item.matrix)
        );
    }
}

fn read_bound(original: &Device) -> io::Result<TouchMatrix> {
    let current = device()?;
    if current.id != original.id || current.binding != original.binding {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Touchscreen changed. Check the current mapping.",
        ));
    }
    Ok(current.calibration)
}

fn matrix_command(id: u32, next: TouchMatrix) -> Command {
    let mut command = Command::new("/usr/bin/timeout");
    command
        .args([
            "3",
            "/usr/bin/xinput",
            "--set-prop",
            &id.to_string(),
            "libinput Calibration Matrix",
        ])
        .args(next.0.map(|n| format!("{n:.9}")))
        .stdin(Stdio::null())
        .stdout(Stdio::null());
    command
}

fn write_matrix(id: u32, next: TouchMatrix) -> io::Result<()> {
    let status = matrix_command(id, next).status()?;
    if !status.success() {
        return Err(io::Error::other(
            "XInput did not confirm the touchscreen change.",
        ));
    }
    Ok(())
}

fn preview(
    original: TouchMatrix,
    target: TouchMatrix,
    read: impl Fn() -> io::Result<TouchMatrix>,
    write: impl Fn(TouchMatrix) -> io::Result<()>,
    confirm: impl FnOnce() -> io::Result<bool>,
) -> io::Result<bool> {
    let drift = || io::Error::other("Touch mapping changed externally. Check it before retrying.");
    if read()? != original {
        return Err(drift());
    }
    let applied = write(target);
    // Retry observation once, never a write. A changed binding ends ownership.
    let observe = || {
        read()
            .or_else(|error| match error.kind() {
                io::ErrorKind::InvalidData => Err(error),
                _ => read(),
            })
            .map_err(|e| {
                io::Error::other(format!(
                    "Touch mapping uncertain: {e}. Check the mapping in X11 before retrying."
                ))
            })
    };
    // Even a failed command may have reached X before returning an error.
    let actual = observe()?;
    if !matches_matrix(actual, target) {
        return Err(drift());
    }
    let decision = applied.and_then(|()| confirm());
    if observe()? != actual {
        return Err(drift());
    }
    if matches!(decision, Ok(true)) {
        return Ok(true);
    }
    let restored = write(original);
    if !matches_matrix(observe()?, original) {
        if let Err(error) = restored {
            return Err(io::Error::other(format!(
                "Restore not confirmed: {error}. Check the touch mapping."
            )));
        }
        return Err(io::Error::other(
            "Restore not confirmed. Check the touch mapping.",
        ));
    }
    decision
}

fn messages(mut input: impl BufRead, tx: mpsc::Sender<String>) {
    for _ in 0..2 {
        let mut line = String::new();
        // EOF after a partial write must not turn an incomplete frame into Keep.
        if input.read_line(&mut line).is_err() || !line.ends_with('\n') {
            return;
        }
        line.pop();
        if tx.send(line).is_err() {
            return;
        }
    }
}

// EOF, timeout and a lost reader request restoration, subject to ownership checks.
// Never accept device names or matrices from the UI.
pub(super) fn worker() -> io::Result<()> {
    let choices = displays()?;
    let original = device()?;
    let active = choices
        .iter()
        .position(|c| matches_matrix(c.matrix, original.calibration));
    let labels: Vec<_> = choices.iter().map(|c| &c.label).collect();
    writeln!(io::stdout(), "{}", serde_json::json!([labels, active]))?;
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || messages(io::stdin().lock(), tx));
    let Ok(input) = rx.recv() else { return Ok(()) };
    let target = input
        .parse::<usize>()
        .ok()
        .and_then(|i| choices.get(i))
        .ok_or_else(layout_error)?;
    if displays()? != choices || device()? != original {
        return Err(io::Error::other(
            "Display layout or touch mapping changed. Reopen Touch destination.",
        ));
    }
    let kept = preview(
        original.calibration,
        target.matrix,
        || read_bound(&original),
        |next| write_matrix(original.id, next),
        || {
            writeln!(io::stdout(), "preview")?;
            if !rx
                .recv_timeout(Duration::from_secs(TRIAL))
                .is_ok_and(|v| v == "keep")
            {
                return Ok(false);
            }
            Ok(displays()? == choices)
        },
    )?;
    if kept {
        return writeln!(io::stdout(), "Kept: {}", target.label);
    }
    writeln!(io::stdout(), "Previous touch mapping restored.")
}

fn send_message(pipe: &mut Option<impl Write>, message: &str) -> io::Result<()> {
    let mut writer = pipe
        .take()
        .ok_or_else(|| io::Error::from(io::ErrorKind::BrokenPipe))?;
    writeln!(writer, "{message}")?;
    writer.flush()?;
    *pipe = Some(writer);
    Ok(())
}

pub(super) fn open(parent: &impl IsA<gtk::Window>) -> io::Result<()> {
    super::gui_x11_peer::active_gtk_x11_peer()?;
    use std::os::unix::process::CommandExt;
    let mut child = Command::new(std::env::current_exe()?)
        .process_group(0)
        .arg("__touch-preview")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let input = Rc::new(RefCell::new(child.stdin.take()));
    let output = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("No preview channel"))?;
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        for line in io::BufReader::new(output).lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
        // Notify GTK before waiting: the worker may itself be waiting for stdin EOF.
        drop(tx);
        let _ = child.wait();
    });
    let dialog = gtk::Window::builder()
        .title("Touch destination")
        .transient_for(parent)
        .modal(true)
        .destroy_with_parent(true)
        .default_width(420)
        .build();
    let content = super::gui_widgets::page();
    super::gui_widgets::page_intro(
        &content,
        "Touch destination",
        "Choose where a finger on the lower screen points. This changes only the current X11 session, not the stylus or touchpad.",
    );
    let selector = gtk::DropDown::from_strings(&[]);
    selector.set_sensitive(false);
    selector.update_property(&[gtk::accessible::Property::Label("Touch destination")]);
    let info = gtk::Label::new(Some("Checking connected screens…"));
    info.set_wrap(true);
    info.set_xalign(0.0);
    let buttons = gtk::Box::new(gtk::Orientation::Horizontal, 12);
    buttons.set_halign(gtk::Align::End);
    let cancel = gtk::Button::with_label("Cancel");
    let apply = gtk::Button::with_label("Try mapping");
    apply.add_css_class("suggested-action");
    apply.set_sensitive(false);
    buttons.append(&cancel);
    buttons.append(&apply);
    content.append(&selector);
    content.append(&info);
    content.append(&buttons);
    dialog.set_child(Some(&content));
    let weak = dialog.downgrade();
    let pipe = input.clone();
    let action = apply.downgrade();
    let previewing = Rc::new(std::cell::Cell::new(false));
    let reverting = previewing.clone();
    cancel.connect_clicked(move |button| {
        pipe.borrow_mut().take();
        if reverting.get()
            && let Some(action) = action.upgrade()
        {
            action.set_sensitive(false);
            button.set_sensitive(false);
        } else if let Some(window) = weak.upgrade() {
            window.close();
        }
    });
    let pipe = input.clone();
    dialog.connect_close_request(move |_| {
        pipe.borrow_mut().take();
        glib::Propagation::Proceed
    });
    let send = input.clone();
    let confirming = previewing.clone();
    let selection = selector.clone();
    let feedback = info.clone();
    let back = cancel.clone();
    apply.connect_clicked(move |button| {
        let message = if confirming.get() {
            "keep".into()
        } else {
            selection.selected().to_string()
        };
        selection.set_sensitive(false);
        button.set_sensitive(false);
        back.set_sensitive(false);
        feedback.set_text("Checking mapping…");
        if let Err(error) = send_message(&mut send.borrow_mut(), &message) {
            feedback.set_text(&format!(
                "Could not send preview decision: {error}. Check the touch mapping."
            ));
            confirming.set(false);
            button.set_visible(false);
            back.set_label("Close");
            back.set_sensitive(true);
        }
    });
    let weak = dialog.downgrade();
    let mut deadline = None;
    glib::timeout_add_local(Duration::from_millis(100), move || {
        if weak.upgrade().is_none() {
            return glib::ControlFlow::Break;
        }
        match rx.try_recv() {
            Ok(line) if line.starts_with('[') => {
                if let Ok((names, active)) =
                    serde_json::from_str::<(Vec<String>, Option<u32>)>(&line)
                {
                    let items = names.iter().map(String::as_str).collect::<Vec<_>>();
                    selector.set_model(Some(&gtk::StringList::new(&items)));
                    selector.set_selected(active.unwrap_or(0));
                    selector.set_sensitive(true);
                    let current = active
                        .and_then(|i| items.get(i as usize).copied())
                        .unwrap_or("Custom mapping");
                    info.set_text(&format!("Current: {current}. Try a destination for {TRIAL} seconds before keeping it."));
                    apply.set_sensitive(true);
                }
            }
            Ok(line) if line == "preview" => {
                previewing.set(true);
                cancel.set_label("Revert");
                cancel.set_sensitive(true);
                apply.set_label("Keep");
                apply.set_sensitive(true);
                deadline = Some(std::time::Instant::now() + Duration::from_secs(TRIAL));
            }
            Err(mpsc::TryRecvError::Empty) => {}
            result => {
                input.borrow_mut().take();
                info.set_text(&result.unwrap_or_else(|_| {
                    "Preview ended unexpectedly. Check the touch mapping.".into()
                }));
                selector.set_sensitive(false);
                apply.set_visible(false);
                previewing.set(false);
                cancel.set_label("Close");
                cancel.set_sensitive(true);
                return glib::ControlFlow::Break;
            }
        }
        if let Some(end) = deadline
            && apply.is_sensitive()
        {
            let left = end
                .saturating_duration_since(std::time::Instant::now())
                .as_secs_f64()
                .ceil();
            let message = format!(
                "Touch the lower screen to check the pointer. Reverting in {left} s unless you keep this mapping."
            );
            if info.text() != message.as_str() {
                info.set_text(&message);
            }
        }
        glib::ControlFlow::Continue
    });
    dialog.present();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const LAYOUT: &str = "Screen 0: minimum 320 x 200, current 5760 x 3500, maximum 16384 x 16384
    eDP connected primary 3840x2400+1920+0 (normal left inverted right x axis y axis)
    DisplayPort-0 connected 3840x1100+1920+2400 (normal left inverted right x axis y axis)
    HDMI-1-0 connected 1920x1080+0+0 (normal left inverted right x axis y axis)
    DP-2 disconnected (normal left inverted right x axis y axis)";

    #[test]
    fn routes_finger_to_each_active_rectangle_including_left_hdmi() {
        let choices = targets(LAYOUT).unwrap();
        assert_eq!(choices.len(), 3);
        for (choice, [x, y, w, h]) in choices.iter().zip([
            [1920., 0., 3840., 2400.],
            [1920., 2400., 3840., 1100.],
            [0., 0., 1920., 1080.],
        ]) {
            assert_eq!(
                choice.matrix.0,
                [
                    w / 5760.,
                    0.,
                    x / 5760.,
                    0.,
                    h / 3500.,
                    y / 3500.,
                    0.,
                    0.,
                    1.
                ]
            );
        }
        assert!(choices[2].label.contains("HDMI-1-0"));
    }

    #[test]
    fn only_explicit_confirmation_keeps_the_trial() {
        let choices = targets(LAYOUT).unwrap();
        let old = choices[0].matrix;
        let target = choices[1].matrix;
        for decision in [Ok(true), Ok(false), Err(io::Error::other("dialog closed"))] {
            let keep = matches!(decision, Ok(true));
            let state = std::cell::Cell::new(old);
            let result = preview(
                old,
                target,
                || Ok(state.get()),
                |m| {
                    state.set(m);
                    Ok(())
                },
                || {
                    assert_eq!(state.get(), target);
                    decision
                },
            );
            assert_eq!(result.unwrap_or(false), keep);
            assert_eq!(state.get(), if keep { target } else { old });
        }
    }

    #[test]
    fn transient_read_failure_does_not_leave_an_unconfirmed_mapping() {
        let choices = targets(LAYOUT).unwrap();
        let old = choices[0].matrix;
        for failure in [2, 3, 4] {
            let state = std::cell::Cell::new(old);
            let reads = std::cell::Cell::new(0);
            let result = preview(
                old,
                choices[1].matrix,
                || {
                    reads.set(reads.get() + 1);
                    if reads.get() == failure {
                        return Err(io::Error::other("lost readback"));
                    }
                    Ok(state.get())
                },
                |m| {
                    state.set(m);
                    Ok(())
                },
                || Ok(false),
            );
            assert_eq!(state.get(), old);
            assert!(!result.unwrap());
        }
    }

    #[test]
    fn incomplete_keep_is_not_confirmation() {
        for (input, expected) in [("1\nkeep", None), ("1\nkeep\n", Some("keep"))] {
            let (tx, rx) = mpsc::channel();
            messages(input.as_bytes(), tx);
            assert_eq!(rx.recv().unwrap(), "1");
            assert_eq!(rx.recv().ok().as_deref(), expected);
        }
    }

    #[test]
    fn uncertain_or_replaced_device_never_gets_a_blind_restore() {
        for (kind, expected_reads) in [
            (io::ErrorKind::InvalidData, 2),
            (io::ErrorKind::TimedOut, 3),
        ] {
            let choices = targets(LAYOUT).unwrap();
            let old = choices[0].matrix;
            let reads = std::cell::Cell::new(0);
            let writes = RefCell::new(Vec::new());
            let result = preview(
                old,
                choices[1].matrix,
                || {
                    reads.set(reads.get() + 1);
                    if reads.get() == 1 {
                        Ok(old)
                    } else {
                        Err(io::Error::from(kind))
                    }
                },
                |m| {
                    writes.borrow_mut().push(m);
                    Ok(())
                },
                || panic!("unverified preview"),
            );
            assert!(result.unwrap_err().to_string().contains("uncertain"));
            assert_eq!(reads.get(), expected_reads);
            assert_eq!(*writes.borrow(), [choices[1].matrix]);
        }
    }

    #[test]
    fn targets_verified_numeric_device() {
        let cmd = matrix_command(37, TouchMatrix::IDENTITY);
        assert_eq!(cmd.get_args().nth(3), Some(std::ffi::OsStr::new("37")));
    }

    #[test]
    fn failed_decision_closes_pipe_and_reports_error() {
        let mut pipe = Some(&mut [0u8; 1][..]);
        assert!(send_message(&mut pipe, "keep").is_err());
        assert!(pipe.is_none());
        assert!(send_message(&mut pipe, "keep").is_err());
    }

    #[test]
    fn external_change_is_not_overwritten_on_timeout() {
        let choices = targets(LAYOUT).unwrap();
        let state = std::cell::Cell::new(choices[0].matrix);
        let result = preview(
            state.get(),
            choices[1].matrix,
            || Ok(state.get()),
            |m| {
                state.set(m);
                Ok(())
            },
            || {
                state.set(choices[2].matrix);
                Ok(false)
            },
        );
        assert!(result.is_err());
        assert_eq!(state.get(), choices[2].matrix);
    }

    #[test]
    fn refuses_overlap_rotation_and_missing_touch_panel() {
        for invalid in [
            LAYOUT.replace("1080+0", "1080+100"),
            LAYOUT.replace("+0 (", "+0 left ("),
            LAYOUT.replace("DisplayPort-0", "DP-1"),
        ] {
            assert!(targets(&invalid).is_err());
        }
    }
}
