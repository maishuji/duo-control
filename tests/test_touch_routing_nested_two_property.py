"""Disposable X11 property experiment; never targets the host touchscreen.

The second property is synthetic, not libinput Calibration Matrix. This test
cannot validate touchscreen routing or authorize a host XInput setter.
"""

import json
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

            # This test-only rescue runs as a separate process after the
            # writer subprocesses have exited. It does not rely on Python
            # objects in the test runner, but still lacks session authority
            # and an independent GUI lifecycle.
            rescue_script = """
import json, os, subprocess, sys
contract = json.loads(sys.argv[1])
if os.environ.get('DISPLAY') != contract['display'] or os.environ.get('DISPLAY') == contract['host']:
    sys.exit(4)
def xinput(*args):
    return subprocess.run(('xinput', *args), stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=5, check=True).stdout
def matrix(name):
    lines = [line.strip() for line in xinput('list-props', contract['pointer']).splitlines()
             if line.strip().startswith(name + ' (')]
    if len(lines) != 1:
        sys.exit(5)
    return [float(value) for value in lines[0].split(':', 1)[1].split(',')]
def put(name, values):
    xinput('set-prop', contract['pointer'], '--type=float', '--format=32',
           name, *(str(value) for value in values))
first, second = contract['first'], contract['second']
if contract.get('resume_second'):
    if matrix(first) != contract['saved_first'] or matrix(second) != contract['expected_second']:
        sys.exit(3)
    put(second, contract['saved_second'])
    if matrix(first) != contract['saved_first'] or matrix(second) != contract['saved_second']:
        sys.exit(7)
    sys.exit(0)
if matrix(first) != contract['expected_first'] or matrix(second) != contract['expected_second']:
    sys.exit(3)
put(first, contract['saved_first'])
if matrix(first) != contract['saved_first'] or matrix(second) != contract['expected_second']:
    sys.exit(6)
if contract.get('fail_after_first'):
    sys.exit(8)
put(second, contract['saved_second'])
if matrix(first) != contract['saved_first'] or matrix(second) != contract['saved_second']:
    sys.exit(7)
"""
            contract = {
                "display": display, "host": os.environ["DISPLAY"],
                "pointer": pointer, "first": ctm_name, "second": name,
                "saved_first": saved_ctm, "saved_second": saved_synthetic,
                "expected_first": proposed_ctm,
                "expected_second": proposed_synthetic,
            }

            def rescue():
                return subprocess.run(
                    ("python3", "-c", rescue_script, json.dumps(contract)),
                    env=env, stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, timeout=10, check=False,
                )

            # A changed second property blocks the separate rescue process.
            refused = rescue()
            self.assertEqual(refused.returncode, 3, refused.stderr[:200])
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (proposed_ctm, external))
            set_matrix(name, proposed_synthetic)
            restored = rescue()
            self.assertEqual(restored.returncode, 0, restored.stderr[:200])
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (saved_ctm, saved_synthetic))

            # Interrupted return is not atomic: after a confirmed first
            # restoration, the original two-property contract cannot safely
            # be retried as though no write had happened.
            set_matrix(ctm_name, proposed_ctm)
            set_matrix(name, proposed_synthetic)
            contract["fail_after_first"] = True
            interrupted = rescue()
            self.assertEqual(interrupted.returncode, 8, interrupted.stderr[:200])
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (saved_ctm, proposed_synthetic))
            contract["fail_after_first"] = False
            self.assertEqual(rescue().returncode, 3)
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (saved_ctm, proposed_synthetic))

            # A distinct, explicitly selected second-only contract can
            # continue from a separately confirmed mixed-state readback.
            contract["resume_second"] = True
            set_matrix(name, external)
            self.assertEqual(rescue().returncode, 3)
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (saved_ctm, external))
            set_matrix(name, proposed_synthetic)
            self.assertEqual(rescue().returncode, 0)
            self.assertEqual((matrix(ctm_name), matrix(name)),
                             (saved_ctm, saved_synthetic))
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
