"""One-shot rescue for a private Linux test PTY, never the caller's stdin."""
from contextlib import ExitStack, contextmanager, suppress
import os
from pathlib import Path
import select
import subprocess
import sys
import termios
import time
import tty


def _listen(writer, seconds):
    with os.fdopen(writer, 'wb', buffering=0):
        saved = termios.tcgetattr(0)
        try:
            os.set_blocking(writer, False)
            os.set_blocking(0, False)
            tty.setraw(0, termios.TCSANOW)
            poll = select.poll()
            poll.register(0, select.POLLIN)
            poll.register(writer, 0)  # Reader loss reports POLLERR even without POLLOUT.
            deadline = time.monotonic() + seconds
            os.write(1, b'R')
            while (remaining := deadline - time.monotonic()) > 0:
                for fd, flags in poll.poll(remaining * 1000):
                    if fd == writer or flags != select.POLLIN:
                        return
                    data = os.read(0, 256)
                    if not data:
                        return
                    if b'\x1b' in data:
                        os.write(writer, b'\x1b')
                        return
        except OSError:
            return  # A disconnected PTY or broken pipe ends this attempt.
        finally:
            with suppress(termios.error):  # A hung-up slave can reject restoration.
                termios.tcsetattr(0, termios.TCSANOW, saved)


@contextmanager
def rescue_console(abort, seconds=10):
    """Consume spawn_guardian's writer; yield the synthetic input and child."""
    with abort, ExitStack() as stack:
        master, slave = os.openpty()
        stack.callback(os.close, slave)
        keyboard = stack.enter_context(os.fdopen(master, 'wb', buffering=0))
        saved = termios.tcgetattr(slave)
        try:
            writer = abort.fileno()
            child = subprocess.Popen([
                sys.executable, '-B', '-c',
                'import sys; from draw_rescue import _listen; '
                '_listen(int(sys.argv[1]), float(sys.argv[2]))', str(writer), str(seconds)],
                cwd=Path(__file__).resolve().parent, stdin=slave, stdout=subprocess.PIPE,
                pass_fds=(writer,))
            try:
                abort.close()  # No spare writer can mask helper death.
                if not select.select([child.stdout], [], [], 2)[0] or child.stdout.read(1) != b'R':
                    raise RuntimeError('rescue console not ready')
                yield keyboard, child, saved
            finally:
                child.stdout.close()
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=2)
        finally:
            if not keyboard.closed:
                termios.tcsetattr(slave, termios.TCSANOW, saved)
