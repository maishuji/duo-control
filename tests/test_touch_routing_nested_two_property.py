"""Disposable X11 property experiment; never targets the host touchscreen.

The second property is synthetic, not libinput Calibration Matrix. This test
cannot validate touchscreen routing or authorize a host XInput setter.
"""

import os
import selectors
import shutil
import subprocess
import unittest


class NestedTwoPropertyTests(unittest.TestCase):
    def test_virtual_pointer_two_property_return_and_refusals(self):
        if not os.environ.get("DISPLAY"):
            self.skipTest("an authenticated host X11 display is needed for Xephyr")
        if any(shutil.which(tool) is None for tool in ("Xephyr", "xinput")):
            self.skipTest("Xephyr and xinput are required")

        server = subprocess.Popen(
            ("Xephyr", "-displayfd", "1", "-screen", "640x480x24",
             "-nolisten", "tcp", "-noreset"),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
            bufsize=0,
        )
        try:
            self.assertIsNotNone(server.stdout)
            selector = selectors.DefaultSelector()
            try:
                selector.register(server.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(5), "Xephyr did not allocate a display")
                number = os.read(server.stdout.fileno(), 32).strip()
            finally:
                selector.close()
            self.assertTrue(number.isdigit(), "Xephyr returned invalid display number")
            display = ":" + number.decode("ascii")
            self.assertNotEqual(display, os.environ["DISPLAY"])
            env = dict(os.environ, DISPLAY=display)

            def xinput(*args):
                return subprocess.run(
                    ("xinput", *args), env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=5, check=False,
                )

            created = xinput("create-master", "DuoTrial")
            self.assertEqual(created.returncode, 0, created.stderr[:200])
            pointer = "DuoTrial pointer"
            name = "DUO Isolated Trial Calibration"
            identity = ("1", "0", "0", "0", "1", "0", "0", "0", "1")
            result = xinput("set-prop", pointer, "--type=float", "--format=32",
                            name, *identity)
            self.assertEqual(result.returncode, 0, result.stderr[:200])
            properties = xinput("list-props", pointer)
            self.assertEqual(properties.returncode, 0, properties.stderr[:200])
            self.assertIn(name, properties.stdout)

            ctm_name = "Coordinate Transformation Matrix"

            def matrix(property_name):
                result = xinput("list-props", pointer)
                self.assertEqual(result.returncode, 0, result.stderr[:200])
                lines = [line.strip() for line in result.stdout.splitlines()
                         if line.strip().startswith(property_name + " (")]
                self.assertEqual(len(lines), 1, property_name)
                values = tuple(float(value) for value in lines[0].split(":", 1)[1].split(","))
                self.assertEqual(len(values), 9)
                return values

            def set_matrix(property_name, values):
                result = xinput("set-prop", pointer, "--type=float", "--format=32",
                                property_name, *(str(value) for value in values))
                self.assertEqual(result.returncode, 0, result.stderr[:200])

            saved_ctm, saved_synthetic = matrix(ctm_name), matrix(name)
            proposed_ctm = (1.0, 0.0, 0.0, 0.0, 0.5, 0.0, 0.0, 0.0, 1.0)
            proposed_synthetic = (0.75, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)

            def return_confirmed(expected_ctm, expected_synthetic, restore_synthetic):
                # The two reads and writes are not atomic; this is a disposable
                # demonstration, never a live rollback protocol.
                if (matrix(ctm_name), matrix(name)) != (expected_ctm, expected_synthetic):
                    return False
                set_matrix(ctm_name, saved_ctm)
                self.assertEqual(matrix(ctm_name), saved_ctm)
                if restore_synthetic:
                    self.assertEqual(matrix(name), expected_synthetic)
                    set_matrix(name, saved_synthetic)
                self.assertEqual((matrix(ctm_name), matrix(name)),
                                 (saved_ctm, saved_synthetic))
                return True

            # Both setters acknowledged and read back on the nested pointer.
            set_matrix(ctm_name, proposed_ctm)
            self.assertEqual(matrix(ctm_name), proposed_ctm)
            set_matrix(name, proposed_synthetic)
            self.assertEqual(matrix(name), proposed_synthetic)
            self.assertTrue(return_confirmed(proposed_ctm, proposed_synthetic, True))

            # A second setter that did not run leaves only the confirmed first
            # property eligible for a conditional return.
            set_matrix(ctm_name, proposed_ctm)
            self.assertEqual(matrix(ctm_name), proposed_ctm)
            self.assertEqual(matrix(name), saved_synthetic)
            self.assertTrue(return_confirmed(proposed_ctm, saved_synthetic, False))

            # A missing acknowledgement after the second setter took effect is
            # uncertain: matching readback alone cannot prove whose write it is.
            set_matrix(ctm_name, proposed_ctm)

            # A separate client writes the property, then hangs before it
            # acknowledges completion. subprocess.run kills and reaps the
            # client on timeout; this is not a hanging XInput server setter.
            script = (
                "import subprocess,sys,time; "
                "subprocess.run(['xinput','set-prop',sys.argv[1],"
                "'--type=float','--format=32',sys.argv[2],*sys.argv[3:]],"
                "check=True); time.sleep(10)"
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                subprocess.run(
                    ("python3", "-c", script, pointer, name,
                     *(str(value) for value in proposed_synthetic)),
                    env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    timeout=2, check=False,
                )
            # No return attempt is allowed even though the new value is visible.
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (proposed_ctm, proposed_synthetic))

            # External drift also blocks a return of the first property.
            external = (0.8, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
            set_matrix(name, external)
            self.assertFalse(return_confirmed(proposed_ctm, proposed_synthetic, True))
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (proposed_ctm, external))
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
