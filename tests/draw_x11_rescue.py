"""Opt-in test on a fresh cookie-protected Xvfb. Never use the caller's display."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from fixtures.touch_owner_lab import authenticated_peer


def _window(server_pid, writer):
    authenticated_peer(server_pid)
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    gi.require_version('GdkX11', '4.0')
    from gi.repository import Gdk, GdkX11, GLib, Gtk

    loop = GLib.MainLoop()
    canvas, other = Gtk.Window(), Gtk.Window()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    area = Gtk.DrawingArea()
    area.set_focusable(True)
    area.set_size_request(300, 200)
    box.append(area)
    cancel = Gtk.Button(label='Exit drawing (Esc)')
    box.append(cancel)
    canvas.set_child(box)
    active = intercept = False
    os.set_blocking(writer, False)

    def pulse():
        if not active:
            return False
        # One atomic pipe write. The receiver checks the send time, not arrival.
        os.write(writer, b'H' + time.monotonic_ns().to_bytes(8, 'big'))
        return True

    def finish(reason, token):
        nonlocal active
        if active:
            active = False
            os.write(writer, token)
            print(reason, flush=True)
            loop.quit()

    def focus(*_):
        nonlocal active
        if canvas.is_active() and not active:
            active = True
            cancel.grab_focus()
            pulse()
            GLib.timeout_add(40, pulse)
            print('ready', flush=True)
        elif not canvas.is_active():
            finish('focus', b'F')

    def shortcut(_, key, *_args):
        nonlocal intercept
        if key == Gdk.KEY_F8:
            intercept = area.grab_focus()
            return True
        if key == Gdk.KEY_Escape and intercept and area.has_focus():
            print('consumed', flush=True)
            return True
        return False

    def key(_, value, *_args):
        if value == Gdk.KEY_Escape:
            finish('escape', b'\x1b')
            return True
        return False

    for phase, callback in ((Gtk.PropagationPhase.CAPTURE, shortcut),
                            (Gtk.PropagationPhase.BUBBLE, key)):
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(phase)
        controller.connect('key-pressed', callback)
        canvas.add_controller(controller)
    cancel.connect('clicked', lambda *_: finish('button', b'B'))
    canvas.connect('notify::is-active', focus)
    for window in (canvas, other):
        window.set_visible(True)
    Gdk.Display.get_default().sync()
    print(*(GdkX11.X11Surface.get_xid(w.get_surface()) for w in (canvas, other)), flush=True)
    GLib.timeout_add_seconds(10, loop.quit)
    loop.run()


def _stop(child):
    if child.poll() is None:
        child.terminate()
        child.send_signal(signal.SIGCONT)
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=2)
    finally:
        child.stdout.close()


def _line(child):
    if not select.select([child.stdout], [], [], 3)[0]:
        raise TimeoutError('isolated X11 fixture not ready')
    value = child.stdout.readline(512).strip()
    if not value:
        raise RuntimeError('isolated X11 fixture exited before readiness')
    return value.decode('ascii')


@contextmanager
def owned_display():
    local = Path(__file__).resolve().parents[1] / '.private/owner-lab-tools/xvfb-root/usr/bin/Xvfb'
    server = shutil.which('Xvfb', path='/usr/bin') or str(local)
    with ExitStack() as stack:
        home = stack.enter_context(tempfile.TemporaryDirectory())
        auth = Path(home) / 'Xauthority'
        auth.touch(mode=0o600)
        env = dict(PATH='/usr/bin:/bin', HOME=home, XDG_RUNTIME_DIR=home,
                   GDK_BACKEND='x11', GSK_RENDERER='cairo', LIBGL_ALWAYS_SOFTWARE='1', GTK_A11Y='none', NO_AT_BRIDGE='1', GIO_USE_VFS='local', XAUTHORITY=str(auth))

        def start(*args, pass_fds=()):
            child = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, bufsize=0, pass_fds=pass_fds)
            stack.callback(_stop, child)
            return child

        def run(*args, data=None):
            return subprocess.check_output(args, env=env, input=data, timeout=2).strip()

        cookie = secrets.token_hex(16)

        def authorize(display):
            run('xauth', '-q', data=f'add {display} MIT-MAGIC-COOKIE-1 {cookie}\n'.encode())

        authorize(':0')
        xvfb = start(server, '-displayfd', '1', '-screen', '0', '1100x950x24',
                     '-nolisten', 'tcp', '-noreset', '-auth', str(auth))
        env['DISPLAY'] = ':' + str(int(_line(xvfb)))
        authorize(env['DISPLAY'])
        # No service directories: libadwaita probes must not launch portals.
        config = Path(home) / 'bus.conf'
        config.write_text('<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen>'
                          '<auth>EXTERNAL</auth><policy context="default"><allow user="*"/>'
                          '<allow send_destination="*"/><allow receive_sender="*"/>'
                          '<allow own="*"/></policy></busconfig>', encoding='ascii')
        bus = start('dbus-daemon', f'--config-file={config}', '--nofork', '--print-address=1')
        env['DBUS_SESSION_BUS_ADDRESS'] = _line(bus)
        def xdo(*args):
            if xvfb.poll() is not None:
                raise RuntimeError('lost owned X server')
            return run('xdotool', *args)

        yield env, xvfb, xdo, start


@contextmanager
def rescue_window(abort):
    with abort, owned_display() as (_, xvfb, xdo, start):
        helper = start('/usr/bin/python3', '-B', __file__, str(xvfb.pid), str(abort.fileno()),
                       pass_fds=(abort.fileno(),))
        abort.close()
        target, other = map(int, _line(helper).split())

        xdo('windowfocus', str(target))
        if _line(helper) != 'ready' or int(xdo('getwindowfocus', '-f')) != target:
            raise RuntimeError('rescue window not focused')

        def interrupt(reason):
            if helper.poll() is not None or xvfb.poll() is not None:
                raise RuntimeError('rescue channel exited before injection')
            if reason == 'escape':
                xdo('key', 'Escape')
            elif reason == 'focus':
                xdo('windowfocus', str(other), 'windowfocus', str(target))
            elif reason == 'consume':
                xdo('key', 'F8', 'Escape')
                if _line(helper) != 'consumed' or int(xdo('getwindowfocus', '-f')) != target:
                    raise RuntimeError('missing local shortcut conflict')
                return
            elif reason == 'intercept':
                xdo('key', 'Tab', 'space')
                reason = 'button'
            elif reason == 'frozen':
                helper.send_signal(signal.SIGSTOP)
                end = time.monotonic() + 1
                while os.waitid(os.P_PID, helper.pid, os.WSTOPPED | os.WNOHANG) is None:
                    if time.monotonic() >= end:
                        raise TimeoutError('GTK fixture did not stop')
                    time.sleep(0.002)
                return
            elif reason == 'helper':
                helper.kill()
            elif reason == 'server':
                xvfb.terminate()
                if xvfb.wait(timeout=2) not in (0, -signal.SIGTERM):
                    raise RuntimeError('unexpected Xvfb exit')
            else:
                raise ValueError(reason)
            status = helper.wait(timeout=2)
            if reason in ('escape', 'focus', 'button'):
                if status != 0 or _line(helper) != reason:
                    raise RuntimeError('unexpected GTK rescue outcome')
            elif reason == 'helper' and status != -signal.SIGKILL:
                raise RuntimeError('unexpected helper exit')
            elif reason == 'server' and status == 0:
                raise RuntimeError('missing X connection failure')

        yield interrupt


if __name__ == '__main__':
    _window(int(sys.argv[1]), int(sys.argv[2]))
