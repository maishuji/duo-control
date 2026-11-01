"""Explicit opt-in, no-contact uinput fixture and device-isolated Xorg probe.

Never emits contacts or changes host XInput properties. Creates one disposable
kernel-global device, passes ONLY its event node to a namespace, and removes it.
"""
import os
from pathlib import Path
import selectors
import shutil
import stat
import subprocess
import sys
import tempfile
import time

NAME = "Duo Control Disposable Test Touchscreen (NO EVENTS)"
ROOT = Path(__file__).parent
MODULE = Path(os.environ.get("DUO_TEST_DUMMY_DRIVER", ""))
HELPER_SOURCE = ROOT / "synthetic_touch_no_events.c"

RUNNER = r'''
import json, os, secrets, selectors, subprocess, sys
name = "SyntheticTouch"
node = sys.argv[1]
if os.environ.get("DISPLAY") or os.environ.get("XAUTHORITY") or os.path.exists("/dev/dri"):
    raise RuntimeError("host desktop or GPU visible")
if not os.path.exists(node):
    raise RuntimeError("only synthetic input node missing")
if os.listdir("/dev/input") != [os.path.basename(node)]:
    raise RuntimeError("unexpected physical input node exposed")
def run(*args, **kwargs):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=4, check=True, **kwargs)
token = secrets.token_hex(16)
run("xauth", "-f", "/tmp/auth", "add", ":0", "MIT-MAGIC-COOKIE-1", token)
server = subprocess.Popen(
    ("/usr/lib/xorg/Xorg", "-displayfd", "1", "-config", "/mnt/dummy.conf",
     "-layout", "Isolated", "-configdir", "/mnt/empty-config",
     "-auth", "/tmp/auth", "-logfile", "/tmp/Xorg.log",
     "-nolisten", "tcp", "-noreset"),
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    close_fds=True, start_new_session=True, bufsize=0,
)
try:
    selector = selectors.DefaultSelector()
    try:
        selector.register(server.stdout, selectors.EVENT_READ)
        if not selector.select(3):
            raise RuntimeError("Xorg did not allocate a display")
        number = os.read(server.stdout.fileno(), 32).strip()
    finally:
        selector.close()
    if not number.isdigit():
        raise RuntimeError("invalid display allocation")
    display = ":" + number.decode("ascii")
    run("xauth", "-f", "/tmp/auth", "add", display,
        "MIT-MAGIC-COOKIE-1", token)
    env = dict(os.environ, DISPLAY=display, XAUTHORITY="/tmp/auth")
    listing = run("xinput", "--list", "--short", env=env).stdout
    if listing.count(name) != 1:
        raise RuntimeError("synthetic libinput device missing/ambiguous in isolated XInput")
    else:
        props = run("xinput", "--list-props", name, env=env).stdout
        print("isolated XInput synthetic device present", flush=True)
        print("CTM:", "Coordinate Transformation Matrix (" in props, flush=True)
        print("libinput calibration:", "libinput Calibration Matrix (" in props, flush=True)
        def matrix(label):
            lines = [line.strip() for line in run("xinput", "--list-props", name, env=env).stdout.splitlines()
                     if line.strip().startswith(label + " (")]
            if len(lines) != 1:
                raise RuntimeError("missing or ambiguous matrix: " + label)
            values = tuple(float(value) for value in lines[0].split(":", 1)[1].split(","))
            if len(values) != 9:
                raise RuntimeError("wrong matrix size: " + label)
            return values
        def put(label, values):
            run("xinput", "set-prop", name, "--type=float", "--format=32",
                label, *(str(value) for value in values), env=env)
        ctm = "Coordinate Transformation Matrix"
        cal = "libinput Calibration Matrix"
        saved_ctm, saved_cal = matrix(ctm), matrix(cal)
        proposed_ctm = (1., 0., 0., 0., .5, 0., 0., 0., 1.)
        proposed_cal = (.75, 0., 0., 0., 1., 0., 0., 0., 1.)
        try:
            put(ctm, proposed_ctm)
            if matrix(ctm) != proposed_ctm:
                raise RuntimeError("CTM readback mismatch")
            put(cal, proposed_cal)
            if matrix(cal) != proposed_cal:
                raise RuntimeError("calibration readback mismatch")
            if matrix(ctm) != proposed_ctm:
                raise RuntimeError("CTM drift")
            print("both real libinput properties wrote and read back", flush=True)
        finally:
            if server.poll() is None:
                # No host device can be reached from this isolated namespace.
                if matrix(ctm) == proposed_ctm and matrix(cal) == proposed_cal:
                    put(cal, saved_cal)
                    put(ctm, saved_ctm)
                    if (matrix(ctm), matrix(cal)) != (saved_ctm, saved_cal):
                        raise RuntimeError("synthetic return readback failed")
                    print("both synthetic properties restored", flush=True)
                else:
                    print("synthetic drift: do not overwrite", flush=True)
        # The writer and returner are separate short-lived clients, with the
        # Xorg and uinput fixture still owned by this test process.
        contract = json.dumps({"display": display, "node": node, "device": name,
                               "saved": [saved_ctm, saved_cal],
                               "expected": [proposed_ctm, proposed_cal]})
        worker = r"""
import json, os, subprocess, sys
contract = json.loads(sys.argv[2])
if (os.environ.get("DISPLAY") != contract["display"] or
    os.listdir("/dev/input") != [os.path.basename(contract["node"])] or
    os.path.exists("/dev/dri")):
    raise RuntimeError("isolated worker identity changed")
def run(*args):
    return subprocess.run(("xinput", *args), capture_output=True, text=True,
                          check=True, timeout=2, stdin=subprocess.DEVNULL).stdout
def matrix(label):
    lines = [line.strip() for line in run("--list-props", contract["device"]).splitlines()
             if line.strip().startswith(label + " (")]
    if len(lines) != 1:
        raise RuntimeError("missing/ambiguous matrix")
    values = tuple(float(x) for x in lines[0].split(":", 1)[1].split(","))
    if len(values) != 9:
        raise RuntimeError("invalid matrix")
    return values
def put(label, values):
    run("set-prop", contract["device"], "--type=float", "--format=32",
        label, *(str(value) for value in values))
a, b = "Coordinate Transformation Matrix", "libinput Calibration Matrix"
saved, expected = contract["saved"], contract["expected"]
if sys.argv[1] in ("write-and-exit", "write-without-ack"):
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("writer baseline drift")
    put(a, expected[0])
    if matrix(a) != tuple(expected[0]):
        raise RuntimeError("first readback failed")
    put(b, expected[1])
    if [matrix(a), matrix(b)] != [tuple(x) for x in expected]:
        raise RuntimeError("second readback failed")
    # The second case simulates a lost client acknowledgement *after* both
    # setter subprocesses completed; this is not a server-side timeout.
    os._exit(9 if sys.argv[1] == "write-without-ack" else 0)
elif sys.argv[1] == "write-first-and-exit":
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("first-only writer baseline drift")
    put(a, expected[0])
    if [matrix(a), matrix(b)] != [tuple(expected[0]), tuple(saved[1])]:
        raise RuntimeError("first-only write readback failed")
    os._exit(0)
elif sys.argv[1] in ("watch", "watch-unknown"):
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("watcher baseline drift")
    # This separate test-only process owns the writer-child wait and return.
    action = "write-without-ack" if sys.argv[1] == "watch-unknown" else "write-and-exit"
    writer = subprocess.run((sys.executable, "-c", sys.argv[3], action, sys.argv[2]),
                            stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=2, check=False)
    if [matrix(a), matrix(b)] != [tuple(x) for x in expected]:
        raise RuntimeError("watcher readback drift: refuse")
    if sys.argv[1] == "watch-unknown":
        if writer.returncode == 0:
            raise RuntimeError("unknown-completion fixture unexpectedly acknowledged")
        print("isolated watcher refused unacknowledged second write")
        sys.exit(0)  # No return, even though both setter values are visible.
    if writer.returncode != 0:
        raise RuntimeError("writer exited without confirmed acknowledgement")
    put(b, saved[1])
    if [matrix(a), matrix(b)] != [tuple(expected[0]), tuple(saved[1])]:
        raise RuntimeError("watcher partial return mismatch")
    put(a, saved[0])
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("watcher final return mismatch")
    print("isolated watcher returned after writer-child exit")
elif sys.argv[1] == "return-first":
    if [matrix(a), matrix(b)] != [tuple(expected[0]), tuple(saved[1])]:
        raise RuntimeError("first-only state drift: return refused")
    put(a, saved[0])
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("first-only return readback failed")
elif sys.argv[1] == "return":
    if [matrix(a), matrix(b)] != [tuple(x) for x in expected]:
        raise RuntimeError("external drift: return refused")
    put(b, saved[1])
    if [matrix(a), matrix(b)] != [tuple(expected[0]), tuple(saved[1])]:
        raise RuntimeError("partial return readback failed")
    put(a, saved[0])
    if [matrix(a), matrix(b)] != [tuple(x) for x in saved]:
        raise RuntimeError("return readback failed")
else:
    raise RuntimeError("unexpected worker action")
"""
        run(sys.executable, "-c", worker, "write-and-exit", contract, env=env)
        run(sys.executable, "-c", worker, "return", contract, env=env)
        if (matrix(ctm), matrix(cal)) != (saved_ctm, saved_cal):
            raise RuntimeError("post-worker return drift")
        print("abrupt synthetic writer exit and separate returner passed", flush=True)
        run(sys.executable, "-c", worker, "write-first-and-exit", contract, env=env)
        run(sys.executable, "-c", worker, "return-first", contract, env=env)
        if (matrix(ctm), matrix(cal)) != (saved_ctm, saved_cal):
            raise RuntimeError("post-first-only return drift")
        print("first-only synthetic libinput partial return passed", flush=True)
        watched = run(sys.executable, "-c", worker, "watch", contract, worker, env=env)
        if ("isolated watcher returned after writer-child exit" not in watched.stdout
                or (matrix(ctm), matrix(cal)) != (saved_ctm, saved_cal)):
            raise RuntimeError("isolated watcher did not return both properties")
        print("separate synthetic watcher triggered return", flush=True)
        unknown = run(sys.executable, "-c", worker, "watch-unknown", contract, worker, env=env)
        if ("isolated watcher refused unacknowledged second write" not in unknown.stdout
                or (matrix(ctm), matrix(cal)) != (proposed_ctm, proposed_cal)):
            raise RuntimeError("watcher returned or misread uncertain write")
        print("synthetic unacknowledged write retained for independent review", flush=True)
        external_cal = (.8, 0., 0., 0., 1., 0., 0., 0., 1.)
        put(cal, external_cal)  # Synthetic external change, only in disposable Xorg.
        if (matrix(ctm), matrix(cal)) != (proposed_ctm, external_cal):
            raise RuntimeError("synthetic external change not visible")
        refused = subprocess.run((sys.executable, "-c", worker, "return", contract),
                                 env=env, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=4)
        if (refused.returncode == 0 or "external drift: return refused" not in refused.stderr
                or (matrix(ctm), matrix(cal)) != (proposed_ctm, external_cal)):
            raise RuntimeError("returner overwrote external synthetic drift")
        print("synthetic external calibration drift refused without overwrite", flush=True)
finally:
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=1)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=1)
    server.stdout.close()
'''


def sys_names():
    return [path for path in Path("/sys/class/input").glob("event*/device/name")
            if path.read_text().strip() == NAME]


def main():
    if os.environ.get("DUO_TEST_UINPUT_TOUCH") != "I_ACCEPT_TEMPORARY_HOST_DEVICE":
        raise RuntimeError("explicit uinput host-device opt-in required")
    if not MODULE.is_file() or not HELPER_SOURCE.is_file() or sys_names():
        raise RuntimeError("missing dummy driver/source or existing synthetic device")
    with tempfile.TemporaryDirectory(prefix="duo-uinput-helper-") as binary_dir:
        helper_binary = Path(binary_dir) / "synthetic_touch"
        subprocess.run(("cc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-o", str(helper_binary), str(HELPER_SOURCE)),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       check=True, timeout=5)
        return probe(helper_binary)


def probe(helper_binary):
    helper = subprocess.Popen((str(helper_binary), str(os.getpid())),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, close_fds=True, bufsize=0)
    try:
        selector = selectors.DefaultSelector()
        try:
            selector.register(helper.stdout, selectors.EVENT_READ)
            if not selector.select(2) or os.read(helper.stdout.fileno(), 32).strip() != b"READY":
                raise RuntimeError("synthetic helper did not become ready")
        finally:
            selector.close()
        for _ in range(20):
            found = sys_names()
            if len(found) == 1:
                break
            time.sleep(0.1)
        if len(found) != 1:
            raise RuntimeError("synthetic event node missing or ambiguous")
        node = Path("/dev/input") / found[0].parts[-3]
        metadata = node.stat()
        if not stat.S_ISCHR(metadata.st_mode) or found[0].read_text().strip() != NAME:
            raise RuntimeError("event node identity mismatch")
        for _ in range(20):
            if os.access(node, os.R_OK):
                break
            time.sleep(0.1)
        if not os.access(node, os.R_OK):
            raise RuntimeError("synthetic event node inaccessible after udev")
        major, minor = os.major(metadata.st_rdev), os.minor(metadata.st_rdev)
        if major != 13:
            raise RuntimeError("synthetic event has unexpected major")
        udev = Path(f"/run/udev/data/c{major}:{minor}")
        if not udev.is_file() or "E:ID_INPUT_TOUCHSCREEN=1" not in udev.read_text().splitlines():
            raise RuntimeError("synthetic touchscreen udev classification missing")
        with tempfile.TemporaryDirectory(prefix="duo-touch-lab-") as temp:
            root = Path(temp)
            (root / "modules/drivers").mkdir(parents=True)
            shutil.copyfile(MODULE, root / "modules/drivers/dummy_drv.so")
            scratch = root / "scratch"
            scratch.mkdir()
            (root / "empty-config").mkdir()
            (root / "dummy.conf").write_text('''
Section "ServerFlags"
 Option "AutoAddDevices" "false"
 Option "AllowEmptyInput" "true"
EndSection
Section "Files"
 ModulePath "/mnt/modules"
 ModulePath "/usr/lib/xorg/modules"
EndSection
Section "Device"
 Identifier "Dummy"
 Driver "dummy"
 VideoRam 16384
EndSection
Section "Monitor"
 Identifier "Virtual"
 HorizSync 28-80
 VertRefresh 48-75
EndSection
Section "Screen"
 Identifier "Screen"
 Device "Dummy"
 Monitor "Virtual"
 DefaultDepth 24
 SubSection "Display"
  Depth 24
  Modes "640x480"
 EndSubSection
EndSection
Section "InputDevice"
 Identifier "SyntheticTouch"
 Driver "libinput"
 Option "Device" "/dev/input/''' + node.name + '''"
EndSection
Section "ServerLayout"
 Identifier "Isolated"
 Screen 0 "Screen" 0 0
 InputDevice "SyntheticTouch" "SendCoreEvents"
EndSection
''')
            cmd = ("bwrap", "--ro-bind", "/", "/", "--dev", "/dev",
                   "--dir", "/dev/input", "--dev-bind", str(node), str(node),
                   "--ro-bind", "/sys", "/sys", "--proc", "/proc", "--tmpfs", "/run",
                   "--dir", "/run/udev", "--dir", "/run/udev/data",
                   "--ro-bind", str(udev), str(udev),
                   "--bind", temp, "/mnt", "--bind", str(scratch), "/tmp",
                   "--unshare-all", "--uid", "0", "--gid", "0", "--clearenv",
                   "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
                   "--die-with-parent", "/usr/bin/python3", "-c", RUNNER, str(node))
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=7, check=False)
            if (result.returncode or "both synthetic properties restored" not in result.stdout or
                    "abrupt synthetic writer exit and separate returner passed" not in result.stdout or
                    "first-only synthetic libinput partial return passed" not in result.stdout or
                    "separate synthetic watcher triggered return" not in result.stdout or
                    "synthetic unacknowledged write retained for independent review" not in result.stdout or
                    "synthetic external calibration drift refused without overwrite" not in result.stdout):
                raise RuntimeError("isolated Xorg trial failed: " + result.stdout[:300] + result.stderr[:200])
            print("sandbox summary:", result.stdout.strip()[:600], flush=True)
            log = scratch / "Xorg.log"
            if log.exists():
                for line in log.read_text(errors="replace").splitlines():
                    if any(marker in line for marker in ("SyntheticTouch", "libinput: ",
                                                        "(EE) PreInit", "(EE) libinput")):
                        print("log:", line[:250], flush=True)
    finally:
        if helper.poll() is None:
            helper.terminate()
            try:
                helper.wait(timeout=1)
            except subprocess.TimeoutExpired:
                helper.kill()
                helper.wait(timeout=1)
        helper.stdout.close()
        helper.stderr.close()
        for _ in range(30):
            if not sys_names():
                break
            time.sleep(0.1)
        print("synthetic node removed:", not sys_names(), flush=True)
        if sys_names():
            raise RuntimeError("synthetic node persisted after trial")


if __name__ == "__main__":
    sys.exit(main())
