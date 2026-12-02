"""Optional XInput CTM readback/return smoke on a disposable nested X server.

The synthetic master pointer is not a physical touchscreen and does not expose
libinput Calibration Matrix. This cannot authorize any host XInput write.
"""

import os
import selectors
import shutil
import subprocess
import unittest


class NestedTouchRoutingTests(unittest.TestCase):
    def test_nested_virtual_pointer_matrix_returns_to_original_value(self):
        if not os.environ.get("DISPLAY"):
            self.skipTest("an existing X11 display is required to launch Xephyr")
        if any(shutil.which(tool) is None for tool in ("Xephyr", "xinput")):
            self.skipTest("Xephyr and xinput are required for this optional test")

        server = subprocess.Popen(
            ("Xephyr", "-displayfd", "1", "-screen", "640x480x24",
             "-nolisten", "tcp", "-noreset"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        )
        try:
            if server.stdout is None:
                self.fail("nested display pipe unavailable")
            selector = selectors.DefaultSelector()
            try:
                selector.register(server.stdout, selectors.EVENT_READ)
                if not selector.select(5):
                    self.fail("nested X server did not allocate a display")
                number = os.read(server.stdout.fileno(), 32).strip()
            finally:
                selector.close()
            if not number.isdigit():
                self.fail("nested X server returned an invalid display number")
            display = ":" + number.decode("ascii")
            self.assertNotEqual(display, os.environ["DISPLAY"])
            env = dict(os.environ, DISPLAY=display)

            def xinput(*args):
                result = subprocess.run(
                    ("xinput", *args), env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=5, check=False,
                )
                if result.returncode:
                    self.fail(f"nested xinput {args[0]} failed: {result.stderr[:200]}")
                return result.stdout

            xinput("create-master", "TouchTrial")
            pointer = "TouchTrial pointer"

            def ctm():
                lines = [line.strip() for line in xinput("--list-props", pointer).splitlines()
                         if line.strip().startswith("Coordinate Transformation Matrix (")]
                self.assertEqual(len(lines), 1)
                values = lines[0].split(":", 1)[1].split(",")
                self.assertEqual(len(values), 9)
                return [float(value) for value in values]

            original = ctm()
            proposed = [1.0, 0.0, 0.0, 0.0, 0.5, 0.0, 0.0, 0.0, 1.0]

            def restore_if_unchanged(expected):
                if ctm() != expected:
                    return False
                xinput("set-prop", pointer, "Coordinate Transformation Matrix",
                       *(str(value) for value in original))
                return True
            try:
                xinput("set-prop", pointer, "Coordinate Transformation Matrix",
                       *(str(value) for value in proposed))
                self.assertEqual(ctm(), proposed)
            finally:
                # This is still only a nested single-property check. Do not
                # overwrite a different value observed after our trial.
                restore_if_unchanged(proposed)
            self.assertEqual(ctm(), original)

            # Another client in the disposable server may change the value.
            # Do not replace it with our earlier snapshot during cleanup.
            xinput("set-prop", pointer, "Coordinate Transformation Matrix",
                   *(str(value) for value in proposed))
            external = [1.0, 0.0, 0.0, 0.0, 0.75, 0.0, 0.0, 0.0, 1.0]
            xinput("set-prop", pointer, "Coordinate Transformation Matrix",
                   *(str(value) for value in external))
            self.assertFalse(restore_if_unchanged(proposed))
            self.assertEqual(ctm(), external)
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


if __name__ == "__main__":
    unittest.main()
