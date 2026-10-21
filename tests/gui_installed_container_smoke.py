#!/usr/bin/env python3
"""Optional installed read-only GUI acceptance in disposable Debian 12/Xvfb.

Run: python3 -B tests/gui_installed_container_smoke.py
Requires an existing .private/debian-validation/duo-control-gui.deb and Docker.
Downloads the pinned official image and Debian packages INSIDE the container;
never installs host packages or uses a host desktop, bus, home, or device mount.
Exit 77 means unavailable infrastructure or an inconclusive shared smoke check.
This is container/Xvfb acceptance, not full-VM, Wayland, Orca, or hardware proof.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

import gui_deb_package_smoke as archive
import gui_numberpad_smoke as shared


IMAGE = "debian@sha256:2c037a04925515fdd6ea85ea14a682d0e79931f5e9f5d07b6dbfc6ba12f9e858"
ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / ".private/debian-validation/duo-control-gui.deb"
SCRIPTS = ("gui_installed_container_smoke.py", "gui_numberpad_smoke.py", "gui_deb_package_smoke.py")
INPUT = Path("/duo-input")
LABEL = "io.github.duo-control.installed-gui-smoke"
BINARY = "/usr/bin/duo-control-gui"
RUNTIME_TIMEOUT = 900
XVFB_LOG = Path("/home/duo-smoke/xvfb.stderr")
MAX_OUTPUT = 4 * 1024 * 1024
WRAPPER = '''#!/bin/sh
set -eu
: "${DUO_GUI_SMOKE_KSCREEN_FIXTURE:?private display fixture required}"
exec "$DUO_GUI_SMOKE_KSCREEN_FIXTURE" "$@"
'''
# This shell is used ONLY as the entrypoint of the exact newly created container.
# policy-rc.d denies package-triggered service starts, including D-Bus services.
INIT = r'''test -f /.dockerenv
test "$(id -u)" = 0
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod 755 /usr/sbin/policy-rc.d
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=30 update
apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=30 install -y --no-install-recommends /duo-input/duo-control-gui.deb python3 python3-gi python3-pyatspi gir1.2-gtk-4.0 xvfb xauth x11-utils dbus-daemon at-spi2-core desktop-file-utils util-linux
exec python3 -B /duo-input/gui_installed_container_smoke.py --container-root
'''


def require_container(root=False):
    archive.require(Path("/.dockerenv").is_file() and os.environ.get("DUO_INSTALLED_GUI_CONTAINER") == "1"
                    and Path(__file__).resolve() == INPUT / SCRIPTS[0], "internal mode requires the isolated container")
    archive.require((os.geteuid() == 0) == root, "GUI must run as the ordinary container user")


def file_hash(path):
    return archive.sha256(Path(path))


def mount(source, destination):
    source = Path(source)
    archive.require(source.is_absolute() and source.is_file() and not source.is_symlink(),
                    "mount source must be an absolute regular file")
    archive.require(not any(c in str(source) for c in ",\n\r\x00"), "unsafe mount source")
    return f"type=bind,source={source},destination={destination},readonly,bind-propagation=rprivate"


def create_command(docker, package, scripts, cidfile, token):
    """An allowlist of file mounts; no caller-supplied Docker options or binary."""
    archive.require(set(scripts) == set(SCRIPTS), "only the required test scripts may be mounted")
    archive.require(re.fullmatch(r"[0-9a-f]{32}", token), "invalid ownership token")
    command = [docker, "create", "--cidfile", str(cidfile), "--label", f"{LABEL}={token}",
               "--pull=never", "--platform=linux/amd64", "--network=bridge", "--hostname=duo-gui-smoke",
               "--security-opt=no-new-privileges:true", "--cap-drop=ALL"]
    for capability in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "SYS_CHROOT"):
        command += ["--cap-add", capability]
    command += ["--memory=2g", "--memory-swap=2g", "--cpus=2", "--pids-limit=256",
                "--shm-size=128m", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m",
                "--log-driver=json-file", "--log-opt=max-size=1m", "--log-opt=max-file=1",
                "--env=DUO_INSTALLED_GUI_CONTAINER=1", "--env=PYTHONDONTWRITEBYTECODE=1",
                "--mount", mount(package, INPUT / "duo-control-gui.deb")]
    for name in SCRIPTS:
        command += ["--mount", mount(scripts[name], INPUT / name)]
    return command + ["--entrypoint=/bin/sh", IMAGE, "-eu", "-c", INIT]


def command(args, *, timeout=30, check=True):
    """Bound both lifecycle time and captured output; interrupt only our CLI group."""
    print("COMMAND:", shlex.join(map(str, args)), flush=True)
    env = {"PATH": archive.SYSTEM_PATH, "HOME": str(Path.home()), "LC_ALL": "C"}
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(args, timeout)
                archive.require(os.fstat(output.fileno()).st_size <= MAX_OUTPUT, "command output exceeds limit")
                time.sleep(.05)
            output.seek(0)
            data = output.read(MAX_OUTPUT + 1)
            archive.require(len(data) <= MAX_OUTPUT, "command output exceeds limit")
        finally:
            if process.poll() is None:
                shared.cleanup_group(process)
        text = data.decode("utf-8", errors="replace")
        if check:
            archive.require(process.returncode == 0, f"command exited {process.returncode}: {text[-4000:]}")
        return subprocess.CompletedProcess(args, process.returncode, text)


def container_id(text):
    text = text.strip()
    archive.require(re.fullmatch(r"[0-9a-f]{64}", text), "refusing a non-exact container ID")
    return text


class Supervisor:
    def __init__(self, docker, run=command):
        self.docker = docker
        self.run = run
        self.token = uuid.uuid4().hex
        self.cid = None
        self.preexisting = None
        self.pull_attempted = False

    def call(self, *args, **kwargs):
        return self.run([self.docker, *args], **kwargs)

    def owned(self):
        identity = json.loads(self.call("inspect", "--type=container", self.cid).stdout)[0]
        archive.require(identity["Id"] == self.cid and identity["Config"]["Labels"].get(LABEL) == self.token,
                        "container ownership mismatch; refusing lifecycle operation")

    def acquire_image(self):
        self.preexisting = set(self.call("image", "ls", "--all", "--no-trunc", "--quiet").stdout.split())
        existing = self.call("image", "inspect", IMAGE, check=False)
        if existing.returncode:
            self.pull_attempted = True
            print(self.call("pull", "--platform=linux/amd64", IMAGE, timeout=300).stdout, flush=True)
        info = json.loads(self.call("image", "inspect", IMAGE).stdout)[0]
        archive.require(IMAGE in info["RepoDigests"] and info["Architecture"] == "amd64"
                        and info["Os"] == "linux", "pinned image identity/architecture mismatch")
        print("IMAGE:", IMAGE, "ID:", info["Id"], flush=True)

    def cleanup(self, cidfile):
        # A timed-out/interrupted create may have written its ID before the CLI died.
        if self.cid is None and cidfile.exists():
            self.cid = container_id(cidfile.read_text())
        if self.cid is not None:
            self.owned()
            self.call("stop", "--time=3", self.cid, timeout=20)
            self.call("rm", self.cid)
            print("CLEANUP: removed owned container", self.cid, flush=True)
        if self.pull_attempted and self.preexisting is not None:
            result = self.call("image", "inspect", IMAGE, check=False)
            if result.returncode:
                return
            info = json.loads(result.stdout)[0]
            # Preserve tags, concurrent references, and IDs that existed before pull.
            if (info["Id"] in self.preexisting or info.get("RepoTags")
                    or info.get("RepoDigests") != [IMAGE]
                    or self.call("ps", "--all", "--quiet", "--filter", f"ancestor={info['Id']}").stdout.strip()):
                print("CLEANUP: preserving referenced/preexisting image", info["Id"], flush=True)
                return
            self.call("image", "rm", IMAGE)  # Never force image removal.
            print("CLEANUP: removed newly pulled unreferenced image", IMAGE, flush=True)

    def execute(self, package, scripts, working):
        cidfile = working / "container.cid"
        try:
            self.acquire_image()
            result = self.run(create_command(self.docker, package, scripts, cidfile, self.token))
            self.cid = container_id(result.stdout)
            archive.require(container_id(cidfile.read_text()) == self.cid, "create/cidfile identity mismatch")
            self.owned()
            self.call("start", self.cid)
            try:
                result = self.call("wait", self.cid, timeout=RUNTIME_TIMEOUT)
                status = int(result.stdout.strip())
            finally:
                print(self.call("logs", self.cid, timeout=30).stdout, flush=True)
            archive.require(status in (0, 77), f"installed GUI container exited {status}")
            return status
        finally:
            previous = {s: signal.signal(s, signal.SIG_IGN)
                        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
            try:
                self.cleanup(cidfile)
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)


def inspect_package(package, working):
    runner = archive.Runner(working)
    artifact = runner.inspect(package)
    print("ARTIFACT SHA256:", file_hash(package), flush=True)
    for name, data in artifact.files.items():
        print("PAYLOAD SHA256:", name, hashlib.sha256(data).hexdigest(), flush=True)
    return artifact


def container_root():
    require_container(root=True)
    with tempfile.TemporaryDirectory() as directory:
        artifact = inspect_package(INPUT / "duo-control-gui.deb", Path(directory))
        for name, data in artifact.files.items():
            archive.require(file_hash("/" + name) == hashlib.sha256(data).hexdigest(),
                            f"installed payload differs from inspected archive: {name}")
    subprocess.run(["desktop-file-validate", "/" + archive.DESKTOP], check=True, timeout=10)
    owner = subprocess.run(["dpkg-query", "-S", "/usr/bin/kscreen-doctor"],
                           check=True, capture_output=True, text=True, timeout=10).stdout
    archive.require(owner.strip() == "libkf5screen-bin: /usr/bin/kscreen-doctor", "unexpected helper owner")
    print("CONTAINER HELPER:", owner.strip(), "original SHA256:", file_hash("/usr/bin/kscreen-doctor"), flush=True)
    helper = Path("/usr/bin/kscreen-doctor")
    archive.require(helper.is_file() and not helper.is_symlink(), "unexpected container helper type")
    helper.write_text(WRAPPER)
    helper.chmod(0o755)
    subprocess.run(["useradd", "--create-home", "--uid", "1000", "--shell", "/bin/sh", "duo-smoke"],
                   check=True, timeout=10)
    prepare_x11_socket_directory()
    runtime = Path("/tmp/duo-runtime")
    runtime.mkdir(mode=0o700)
    os.chown(runtime, 1000, 1000)
    try:
        return subprocess.run(gui_user_command(runtime), timeout=180).returncode
    finally:
        print("XVFB STDERR:", flush=True)
        if XVFB_LOG.is_file():
            with XVFB_LOG.open("rb") as log:
                print(log.read(16384).decode(errors="replace"), flush=True)
        else:
            print("Xvfb stderr file was not created", flush=True)


def prepare_x11_socket_directory(path=Path("/tmp/.X11-unix")):
    """Provision Xorg's root-owned socket directory before starting unprivileged Xvfb."""
    require_container(root=True)
    archive.require(not path.is_symlink(), "refusing a symlink at the X11 socket directory")
    path.mkdir(mode=0o1777, exist_ok=True)
    path.chmod(0o1777)
    os.chown(path, 0, 0)
    print("X11 SOCKET DIRECTORY:", path, "uid=", path.stat().st_uid,
          "mode=", oct(path.stat().st_mode & 0o7777), flush=True)


def gui_user_command(runtime):
    # Keep /tmp noexec; executable fixtures live only in the container user's home.
    return [
        "setpriv", "--reuid=1000", "--regid=1000", "--init-groups", "--no-new-privs",
        "env", "-i", "PATH=" + archive.SYSTEM_PATH, "HOME=/home/duo-smoke", "TMPDIR=/home/duo-smoke",
        "USER=duo-smoke",
        "LOGNAME=duo-smoke", "LC_ALL=C.UTF-8", "XDG_RUNTIME_DIR=" + str(runtime),
        "XDG_DATA_DIRS=/usr/local/share:/usr/share", "DUO_INSTALLED_GUI_CONTAINER=1", "PYTHONDONTWRITEBYTECODE=1",
        "xvfb-run", "-a", "-e", str(XVFB_LOG), "-s", "-screen 0 1280x1024x24 -nolisten tcp",
        "python3", "-B", str(INPUT / SCRIPTS[0]), "--container-run",
    ]


def desktop_run():
    """Discover the installed entry through Gio and launch/reap only its owned PID."""
    require_container()
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    import pyatspi

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    # Prevent portal and service-manager autostart on this second private bus too.
    for name in ("org.freedesktop.portal.Desktop", "org.freedesktop.systemd1"):
        claimed = bus.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
            GLib.Variant("(su)", (name, 4)), GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NONE, 5000, None,
        ).unpack()[0]
        archive.require(claimed == 1, f"desktop private name already owned: {name}")
    info = Gio.DesktopAppInfo.new(archive.APP_ID + ".desktop")
    archive.require(info is not None and info.get_filename() == "/" + archive.DESKTOP
                    and info.get_executable() == BINARY, "Gio did not discover the real installed desktop entry")
    pids = []
    reaped = False
    with tempfile.TemporaryDirectory() as directory:
        calls = Path(directory) / "calls"
        fixture = Path(directory) / "kscreen-doctor"
        fixture.write_text('#!/usr/bin/python3\nimport sys\n'
                           'if sys.argv[1:] != ["--json"]: sys.exit(64)\n'
                           f'with open({str(calls)!r}, "a") as log: log.write("--json\\n")\n'
                           'print(\'{"outputs": []}\')\n')
        fixture.chmod(0o755)
        context = Gio.AppLaunchContext()
        for key, value in dict(GTK_A11Y="atspi", GDK_BACKEND="x11", ADW_DISABLE_PORTAL="1",
                               GTK_USE_PORTAL="0", GIO_USE_VFS="local", GSETTINGS_BACKEND="memory",
                               DUO_GUI_SMOKE_KSCREEN_FIXTURE=str(fixture)).items():
            context.setenv(key, value)

        def launched(app, pid, data):
            pids.append(pid)

        def wait_for(predicate):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                shared.drain_context(GLib.MainContext.default())
                value = predicate()
                if value:
                    return value
                time.sleep(.03)
            raise archive.Failure("desktop launch/close timed out")

        def nodes(root, depth=0):
            yield root
            if depth < 24:
                for child in root:
                    if child is not None:
                        yield from nodes(child, depth + 1)

        try:
            archive.require(info.launch_uris_as_manager([], context, GLib.SpawnFlags.DO_NOT_REAP_CHILD,
                                                       None, None, launched, None), "Gio launch refused")
            archive.require(len(pids) == 1, "expected exactly one owned desktop-launched process")
            pid = pids[0]
            print("GIO DESKTOP:", info.get_filename(), "OWNED PID:", pid, flush=True)
            # Gio can report its launch trampoline before it execs the desktop Exec.
            wait_for(lambda: Path(f"/proc/{pid}/exe").resolve() == Path(BINARY))
            app = wait_for(lambda: next((app for app in pyatspi.Registry.getDesktop(0)
                                         if app is not None and app.get_process_id() == pid), None))
            wait_for(lambda: calls.exists() and calls.read_text().splitlines() == ["--json"])
            close = wait_for(lambda: next((node for node in nodes(app)
                                          if node.getRole() == pyatspi.ROLE_PUSH_BUTTON and node.name == "Close window"), None))
            archive.require(close.queryAction().doAction(0), "desktop-launched Close refused")
            waited = wait_for(lambda: reap(pid))
            reaped = True
            archive.require(waited == (pid, 0), f"desktop-launched GUI exited abnormally: {waited}")
            print("PASS: Gio discovered installed desktop entry, launched installed binary, accessible Close exited owned PID normally", flush=True)
        finally:
            if not reaped:
                for pid in pids:
                    try:
                        os.kill(pid, signal.SIGKILL)
                        os.waitpid(pid, 0)
                    except ProcessLookupError:
                        pass
    return 0


def reap(pid):
    result = os.waitpid(pid, os.WNOHANG)
    return result if result[0] else None


def probe_x11():
    """Check the container X server with the same display/authentication as GTK."""
    require_container()
    display = os.environ.get("DISPLAY", "")
    archive.require(re.fullmatch(r":[0-9]+", display), "expected a container-local X11 display")
    return subprocess.run(["xdpyinfo", "-display", display], capture_output=True, text=True, timeout=3)


def wait_for_x11(timeout=10):
    deadline = time.monotonic() + timeout
    last = "no probe completed"
    while time.monotonic() < deadline:
        try:
            probe = probe_x11()
            if probe.returncode == 0:
                print("PASS: authenticated X11 readiness on", os.environ["DISPLAY"], flush=True)
                return
            last = f"exit={probe.returncode}: {probe.stderr[-2000:]}"
        except subprocess.TimeoutExpired:
            last = "xdpyinfo timed out"
        time.sleep(.1)
    raise archive.Failure(f"X11 readiness timed out: {last}")


def report_x11():
    """Retain connectivity and non-secret server/auth metadata even on failure."""
    require_container()
    print("X11 DIAGNOSTICS:", "DISPLAY=" + os.environ.get("DISPLAY", ""),
          "XAUTHORITY=" + os.environ.get("XAUTHORITY", ""), flush=True)
    authority = Path(os.environ.get("XAUTHORITY", "/nonexistent"))
    if authority.is_file():
        metadata = authority.stat()
        print("XAUTHORITY metadata:", "uid=", metadata.st_uid, "mode=", oct(metadata.st_mode & 0o777),
              "bytes=", metadata.st_size, flush=True)
    # Never print authentication-cookie contents or inspect an unrelated process.
    display = os.environ.get("DISPLAY", "")
    if re.fullmatch(r":[0-9]+", display):
        lock = Path(f"/tmp/.X{display[1:]}-lock")
        print("X11 socket exists:", Path(f"/tmp/.X11-unix/X{display[1:]}").exists(),
              "lock exists:", lock.exists(), flush=True)
        if lock.is_file():
            pid = lock.read_text().strip()
            process = Path("/proc") / pid
            if pid.isdecimal() and process.exists() and process.stat().st_uid == os.getuid():
                print("OWNED X SERVER:", pid, (process / "cmdline").read_bytes().replace(b"\x00", b" ").decode(), flush=True)
    try:
        probe = probe_x11()
        print("X11 final probe:", "exit=", probe.returncode, probe.stderr[-2000:], flush=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        print("X11 final probe:", error, flush=True)


def container_run():
    require_container()
    archive.require(os.getuid() == 1000, "unexpected GUI user")
    print("GUI USER:", os.getuid(), "DISPLAY:", os.environ.get("DISPLAY"), flush=True)
    # Fail at the actual pinned-helper boundary before diagnosing GUI timeouts.
    with tempfile.TemporaryDirectory() as directory:
        fixture = Path(directory) / "kscreen-doctor"
        fixture.write_text('#!/usr/bin/python3\nprint(\'{"outputs": []}\')\n')
        fixture.chmod(0o755)
        missing_env = dict(os.environ)
        missing_env.pop("DUO_GUI_SMOKE_KSCREEN_FIXTURE", None)
        denied = subprocess.run(["/usr/bin/kscreen-doctor", "--json"], env=missing_env,
                                capture_output=True, text=True, timeout=5)
        archive.require(denied.returncode != 0 and "private display fixture required" in denied.stderr,
                        "container wrapper did not fail closed without fixture environment")
        probe = subprocess.run(["/usr/bin/kscreen-doctor", "--json"],
                               env=dict(missing_env, DUO_GUI_SMOKE_KSCREEN_FIXTURE=str(fixture)),
                               capture_output=True, text=True, timeout=5)
        archive.require(probe.returncode == 0 and probe.stdout.strip() == '{"outputs": []}',
                        f"container fixture execution failed (filesystem flags={os.statvfs(directory).f_flag}): {probe.stderr}")
    print("PASS: pinned container helper fails closed and executes private fixture", flush=True)
    return run_gui_checks()


def run_gui_checks():
    require_container()
    try:
        wait_for_x11()
        result = shared.run_private(BINARY)
        if result:
            return result
        wait_for_x11()
        return subprocess.run(["dbus-run-session", "--", "python3", "-B", str(INPUT / SCRIPTS[0]),
                               "--desktop-run"], check=False, timeout=45).returncode
    finally:
        try:
            report_x11()
        except (OSError, archive.Failure) as error:
            print("X11 diagnostics unavailable:", error, flush=True)


def host_run():
    if os.geteuid() == 0:
        raise archive.UnsafeEnvironment("run the supervisor as an ordinary host user")
    docker = shutil.which("docker", path=archive.SYSTEM_PATH)
    if not docker:
        raise archive.UnsafeEnvironment("Docker is unavailable; no host tools will be installed")
    if command([docker, "version", "--format", "{{.Server.Version}}"], check=False).returncode:
        raise archive.UnsafeEnvironment("Docker daemon unavailable; isolation will not be weakened")
    archive.require(PACKAGE.is_file() and not PACKAGE.is_symlink(), f"missing regular artifact: {PACKAGE}")
    original = file_hash(PACKAGE)
    with tempfile.TemporaryDirectory(prefix="duo-installed-gui-") as directory:
        working = Path(directory)
        # Freeze the bytes inspected and mounted, avoiding a validation/install race.
        snapshot = working / PACKAGE.name
        shutil.copyfile(PACKAGE, snapshot)
        snapshot.chmod(0o444)
        inspection = working / "inspection"
        inspection.mkdir()
        inspect_package(snapshot, inspection)
        scripts = {name: ROOT / "tests" / name for name in SCRIPTS}
        try:
            return Supervisor(docker).execute(snapshot, scripts, working)
        finally:
            archive.require(file_hash(PACKAGE) == original, "original package changed during acceptance")


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    if not __debug__:
        raise SystemExit("Run without Python optimization so shared test assertions stay enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container-root", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--container-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--desktop-run", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, interrupted)
    try:
        if args.container_root:
            return container_root()
        if args.container_run:
            return container_run()
        if args.desktop_run:
            return desktop_run()
        return host_run()
    except archive.UnsafeEnvironment as error:
        print("UNAVAILABLE:", error, file=sys.stderr)
        return 77
    except (archive.Failure, OSError, ValueError, subprocess.SubprocessError) as error:
        print("FAILED:", error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
