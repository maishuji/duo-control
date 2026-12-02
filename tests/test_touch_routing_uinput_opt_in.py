"""Explicit opt-in kernel-global no-contact touchscreen trial; never in default suite.

Requires an owner-authorized workstation, a locally verified dummy video driver,
and a disposable bubblewrap Xorg. Never substitutes the host DISPLAY for Xorg.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


NAME = "Duo Control Disposable Test Touchscreen (NO EVENTS)"
ELAN = "ELAN9009:00 04F3:2A5A"
FIXTURE = Path(__file__).parent / "fixtures" / "touch_lab.py"


def present_in_sysfs():
    return any(path.read_text().strip() == NAME
               for path in Path("/sys/class/input").glob("event*/device/name"))


class OptInUinputTests(unittest.TestCase):
    def test_real_libinput_properties_only_on_disposable_server(self):
        if os.environ.get("DUO_TEST_UINPUT_TOUCH") != "I_ACCEPT_TEMPORARY_HOST_DEVICE":
            self.skipTest("kernel-global uinput device requires explicit owner opt-in")
        module = Path(os.environ.get("DUO_TEST_DUMMY_DRIVER", ""))
        if not module.is_file():
            self.skipTest("verified local Xorg dummy module required")
        for tool in ("cc", "bwrap", "xinput", "xauth"):
            if shutil.which(tool) is None:
                self.skipTest(f"{tool} required")
        self.assertFalse(present_in_sysfs(), "earlier synthetic device still present")
        before = subprocess.run(("xinput", "--list", "--short"),
                                stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=3, check=True).stdout
        self.assertIn(ELAN, before, "this trial requires the known GX650RX X11 target")
        self.assertNotIn(NAME, before)
        try:
            result = subprocess.run((sys.executable, "-B", str(FIXTURE)),
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, timeout=15, check=False)
            self.assertEqual(result.returncode, 0, result.stdout[:500] + result.stderr[:300])
            self.assertIn("both real libinput properties wrote and read back", result.stdout)
            self.assertIn("both synthetic properties restored", result.stdout)
            self.assertIn("abrupt synthetic writer exit and separate returner passed", result.stdout)
            self.assertIn("first-only synthetic libinput partial return passed", result.stdout)
            self.assertIn("separate synthetic watcher triggered return", result.stdout)
            self.assertIn("synthetic unacknowledged write retained for independent review", result.stdout)
            self.assertIn("synthetic external calibration drift refused without overwrite", result.stdout)
            self.assertIn("synthetic node removed: True", result.stdout)
        finally:
            self.assertFalse(present_in_sysfs(), "synthetic device still present: stop testing")
            after = subprocess.run(("xinput", "--list", "--short"),
                                   stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=3, check=True).stdout
            self.assertIn(ELAN, after)
            self.assertNotIn(NAME, after)


if __name__ == "__main__":
    unittest.main()
