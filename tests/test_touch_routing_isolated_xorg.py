"""Opt-in, device-free Xorg dummy smoke in an isolated bubblewrap namespace.

No host input nodes, DRM nodes, sysfs or session bus are passed to Xorg. This
cannot test libinput Calibration Matrix or rescue on a real touchscreen.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


RUNNER = r'''
import os
import secrets
import selectors
import subprocess
import sys

if (os.environ.get("DISPLAY") or os.environ.get("XAUTHORITY")
        or os.path.exists("/dev/dri") or os.path.exists("/dev/input")
        or os.path.exists("/sys/class/input") or os.path.exists("/sys/class/drm")):
    sys.exit("host display or device path visible inside sandbox")

def run(*args, **kwargs):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, check=True, timeout=5, **kwargs)

token = secrets.token_hex(16)
run("xauth", "-f", "/tmp/auth", "add", ":0", "MIT-MAGIC-COOKIE-1", token)
server = subprocess.Popen(
    ("/usr/lib/xorg/Xorg", "-displayfd", "1", "-config", "/mnt/dummy.conf",
     "-auth", "/tmp/auth", "-logfile", "/tmp/Xorg.log",
     "-nolisten", "tcp", "-noreset"),
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    close_fds=True, start_new_session=True, bufsize=0,
)
try:
    if server.stdout is None:
        raise RuntimeError("Xorg display pipe missing")
    selector = selectors.DefaultSelector()
    try:
        selector.register(server.stdout, selectors.EVENT_READ)
        if not selector.select(5):
            raise RuntimeError("Xorg did not allocate a display")
        number = os.read(server.stdout.fileno(), 32).strip()
    finally:
        selector.close()
    if not number.isdigit():
        raise RuntimeError("invalid Xorg display allocation")
    display = ":" + number.decode("ascii")
    run("xauth", "-f", "/tmp/auth", "add", display,
        "MIT-MAGIC-COOKIE-1", token)
    output = run("xinput", "--list", "--short",
                 env=dict(os.environ, DISPLAY=display, XAUTHORITY="/tmp/auth"))
    if "Virtual core pointer" not in output.stdout or "ELAN" in output.stdout:
        raise RuntimeError("unexpected XInput device inventory")
    print("isolated Xorg dummy and virtual pointer: OK")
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
'''


class IsolatedXorgTests(unittest.TestCase):
    def test_dummy_server_cannot_access_host_devices(self):
        driver = os.environ.get("DUO_TEST_DUMMY_DRIVER")
        if not driver:
            self.skipTest("set DUO_TEST_DUMMY_DRIVER to a locally verified dummy_drv.so")
        if any(shutil.which(tool) is None for tool in ("bwrap", "xauth", "xinput")):
            self.skipTest("bubblewrap, xauth and xinput are required")
        source = Path(driver).resolve(strict=True)
        if not source.is_file() or source.name != "dummy_drv.so":
            self.fail("expected a verified dummy_drv.so file")

        with tempfile.TemporaryDirectory(prefix="duo-xorg-isolated-") as temp:
            root = Path(temp)
            module_dir = root / "modules" / "drivers"
            module_dir.mkdir(parents=True)
            shutil.copyfile(source, module_dir / "dummy_drv.so")
            scratch = root / "scratch"
            scratch.mkdir()
            (root / "dummy.conf").write_text('''
Section "ServerFlags"
    Option "AutoAddDevices" "false"
    Option "AutoEnableDevices" "false"
    Option "AllowEmptyInput" "true"
EndSection
Section "Files"
    ModulePath "/mnt/modules"
    ModulePath "/usr/lib/xorg/modules"
EndSection
Section "Device"
    Identifier "DisposableDummy"
    Driver "dummy"
    VideoRam 16384
EndSection
Section "Monitor"
    Identifier "DisposableMonitor"
    HorizSync 28-80
    VertRefresh 48-75
EndSection
Section "Screen"
    Identifier "DisposableScreen"
    Device "DisposableDummy"
    Monitor "DisposableMonitor"
    DefaultDepth 24
    SubSection "Display"
        Depth 24
        Modes "640x480"
    EndSubSection
EndSection
Section "ServerLayout"
    Identifier "DisposableLayout"
    Screen 0 "DisposableScreen" 0 0
EndSection
''')
            result = subprocess.run(
                ("bwrap", "--ro-bind", "/", "/", "--dev", "/dev",
                 "--tmpfs", "/sys", "--proc", "/proc", "--tmpfs", "/run",
                 "--bind", temp, "/mnt", "--bind", str(scratch), "/tmp",
                 "--unshare-all", "--uid", "0", "--gid", "0", "--clearenv",
                 "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
                 "--die-with-parent", "/usr/bin/python3", "-c", RUNNER),
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=20, check=False,
            )
            # Xorg.log includes host kernel cmdline; do not print its contents.
            self.assertEqual(result.returncode, 0, result.stderr[:300])
            self.assertIn("isolated Xorg dummy and virtual pointer: OK", result.stdout)
            log = (scratch / "Xorg.log").read_text(errors="replace")
            self.assertIn('Option "AutoAddDevices" "false"', log)
            self.assertIn("Loading /mnt/modules/drivers/dummy_drv.so", log)
            self.assertNotIn("Adding drm device", log)
            self.assertNotIn("config/udev: Adding input device", log)


if __name__ == "__main__":
    unittest.main()
