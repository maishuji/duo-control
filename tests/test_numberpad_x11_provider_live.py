"""Optional live read-only X11 keymap-provider check in disposable Xephyr."""

import os
import selectors
import shutil
import subprocess
import unittest

from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.x11_keymap import X11KeymapSnapshotProvider


class X11KeymapProviderLiveTests(unittest.TestCase):
    def test_provider_captures_stable_and_changed_generations_in_nested_xephyr(self):
        if not os.environ.get("DISPLAY"):
            self.skipTest("an authenticated host X11 display is required to launch Xephyr")
        missing = [tool for tool in ("Xephyr", "xmodmap") if shutil.which(tool) is None]
        if missing:
            self.skipTest("missing optional X11 integration tools: " + ", ".join(missing))

        server = subprocess.Popen(
            ("Xephyr", "-ac", "-displayfd", "1", "-screen", "640x480x24",
             "-nolisten", "tcp", "-noreset"),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            close_fds=True, start_new_session=True, bufsize=0,
        )
        try:
            if server.stdout is None:
                self.fail("Xephyr display-number pipe was not created")
            selector = selectors.DefaultSelector()
            try:
                selector.register(server.stdout, selectors.EVENT_READ)
                if not selector.select(5):
                    self.fail("Xephyr did not allocate a display")
                display_number = os.read(server.stdout.fileno(), 32).strip()
            finally:
                selector.close()
            if not display_number.isdigit():
                self.fail("Xephyr returned an invalid display number")
            display = ":" + display_number.decode("ascii")

            change = ("xmodmap", "-display", display, "-e", "keycode 10 = 1 exclam")
            result = subprocess.run(change, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    check=False, timeout=5)
            if result.returncode:
                self.fail("cannot initialize disposable Xephyr keymap: "
                          + result.stderr.decode(errors="replace"))

            keyboard = DeviceIdentity(
                "/dev/input/event2", "/sys/devices/platform/keyboard", "selected keyboard",
                3, 0x0B05, 0x1234, 101, 13, 2,
            )
            provider = X11KeymapSnapshotProvider(
                ("live-instance", "live-lifetime"), keyboard, display=display,
            )
            try:
                first = provider(timeout=2)
                stable = provider(timeout=2)
                self.assertGreaterEqual(stable.generation, first.generation)

                result = subprocess.run(
                    ("xmodmap", "-display", display, "-e", "keycode 10 = 2 at"),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    check=False, timeout=5,
                )
                if result.returncode:
                    self.fail("cannot change disposable Xephyr keymap: "
                              + result.stderr.decode(errors="replace"))
                changed = provider(timeout=2)
                self.assertGreater(changed.generation, first.generation)
                self.assertNotEqual(changed.fingerprint, first.fingerprint)
            finally:
                provider.close()
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=2)
            if server.stdout is not None:
                server.stdout.close()
            if server.stderr is not None:
                server.stderr.close()


if __name__ == "__main__":
    unittest.main()
