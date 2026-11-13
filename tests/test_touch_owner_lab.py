"""Real multi-process owned-session lab, skipped without disposable Xvfb tools.

No host DISPLAY, devices, session bus, or writable host root is passed through.
Optional Rust evidence integration remains disposable-only, not host logind
authority, production recovery, or evidence for a 90% milestone.
No tools are installed by this test.
"""

import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import tempfile
import unittest


FIXTURE = Path(__file__).parent / "fixtures" / "touch_owner_lab.py"
PRIVATE_XVFB = (Path(__file__).resolve().parents[1] / ".private" /
                "owner-lab-tools/xvfb-root/usr/bin/Xvfb")
EVIDENCE = Path(__file__).resolve().parents[1] / "target/debug/examples/touch-owner-evidence"
MARKERS = {"owner-lab:" + name + ":OK"
           for name in ("restore", "drift", "crash", "death", "revoke")}
EVIDENCE_CASES = (
    "first-crash", "ack-crash", "evidence-loss",
    "return-pre-ack", "return-post-ack", "return-final-pre-ack", "return-command-loss",
    "supervisor-after-apply", "supervisor-first-write", "supervisor-return-write",
    "supervisor-held-peer",
)


def xvfb_executable(override):
    """Allow only the explicit private extracted binary, never argv or a wrapper."""
    if override is None:
        return shutil.which("Xvfb", path="/usr/bin:/bin")
    candidate = Path(override)
    if (not candidate.is_absolute() or candidate != PRIVATE_XVFB
            or candidate.resolve() != PRIVATE_XVFB
            or not candidate.is_file() or not os.access(candidate, os.X_OK)):
        raise ValueError("DUO_TEST_XVFB must be the private absolute Xvfb executable")
    return str(candidate)


def sandbox(scratch, xvfb, evidence=None):
    # Build from an empty root. A read-only host root would still expose Unix
    # sockets under homes and other host paths: read-only is not IPC isolation.
    args = ["bwrap", "--unshare-all", "--die-with-parent"]
    for name in ("/usr", "/bin", "/lib", "/lib64"):
        source = Path(name)
        if source.is_symlink():
            args += ["--symlink", os.readlink(source), name]
        elif source.exists():
            args += ["--ro-bind", name, name]
    # Debian GL may resolve through this one alternatives file. Do not expose
    # all of /etc/alternatives (or any broader host directory) for that link.
    for name in ("/etc/alternatives/glx--libGL.so.1-x86_64-linux-gnu",
                 "/sbin/ldconfig", "/etc/ld.so.cache", "/etc/passwd", "/etc/group",
                 "/etc/nsswitch.conf", "/etc/localtime", "/etc/fonts", "/etc/X11"):
        if Path(name).exists():
            args += ["--ro-bind", name, name]
    if evidence is not None:
        args += ["--ro-bind", evidence, "/lab/evidence"]
    return args + [
        "--ro-bind", str(FIXTURE.resolve()), "/lab/touch_owner_lab.py",
        "--ro-bind", xvfb, "/lab/Xvfb",
        "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/sys",
        "--tmpfs", "/run", "--bind", scratch, "/tmp", "--remount-ro", "/",
        "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "HOME", "/tmp", "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "DUO_TEST_XVFB", "/lab/Xvfb",
        "--setenv", "TOUCH_OWNER_EVIDENCE", "1" if evidence else "0",
        "--setenv", "TOUCH_OWNER_SANDBOX", "1", "--chdir", "/tmp",
    ]


class TouchOwnerLabTests(unittest.TestCase):
    def test_cut_barrier_rejects_unexpected_data(self):
        lab = runpy.run_path(str(FIXTURE))
        for payload in (b'"continue"\n', b'{"continue":"first-write"}\n'):
            with self.subTest(payload=payload):
                peer, channel = socket.socketpair()
                with peer, channel:
                    peer.sendall(payload)
                    peer.shutdown(socket.SHUT_WR)
                    with self.assertRaisesRegex(RuntimeError, "unexpected cut continuation"):
                        lab["supervisor_cut"](channel, "first-write")

    def test_idle_worker_accepts_only_clean_eof(self):
        lab = runpy.run_path(str(FIXTURE))
        # These fixed invalid/empty frames cannot reach an XInput operation.
        cases = (("clean-eof", b"", True, 0),
                 ("truncated-eof", b"{", True, 42),
                 ("held-peer-timeout", b"{", False, 41),
                 ("unexpected-command", b'"status"\n', False, 42),
                 ("malformed-frame", b"invalid\n", False, 42))
        for label, payload, close_peer, expected in cases:
            with self.subTest(case=label):
                peer, channel = socket.socketpair()
                process = lab["CTX"].Process(
                    target=lab["worker"], args=(channel, "protocol-regression", None, (peer,)))
                try:
                    process.start()
                    channel.close()
                    if payload:
                        peer.sendall(payload)
                    if close_peer:
                        peer.close()
                    process.join(3)
                    self.assertEqual(process.exitcode, expected,
                                     "only observed clean EOF may exit successfully")
                finally:
                    try:
                        lab["stop"](process)
                    finally:
                        lab["cleanup"](peer.close, channel.close)

    def test_cleanup_does_not_short_circuit(self):
        cleanup = runpy.run_path(str(FIXTURE))["cleanup"]
        attempts = []

        def fail():
            attempts.append("failed")
            raise RuntimeError("injected cleanup failure")

        with self.assertRaisesRegex(RuntimeError, "injected cleanup failure"):
            cleanup(fail, lambda: attempts.append("later"),
                    lambda: attempts.append("last"))
        self.assertEqual(attempts, ["failed", "later", "last"])

    def test_override_rejects_other_paths_and_arguments(self):
        for value in ("Xvfb", "", "/bin/sh", str(PRIVATE_XVFB) + " -ac"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    xvfb_executable(value)

    def test_disposable_recovery_owner(self):
        tools = ("bwrap", "xinput", "xauth")
        missing = [tool for tool in tools if shutil.which(tool, path="/usr/bin:/bin") is None]
        xvfb = xvfb_executable(os.environ.get("DUO_TEST_XVFB"))
        if xvfb is None:
            missing.append("Xvfb")
        if missing:
            self.skipTest("missing disposable lab tools: " + ", ".join(missing))
        evidence = None
        if os.environ.get("DUO_TEST_TOUCH_EVIDENCE") is not None:
            self.assertEqual(os.environ["DUO_TEST_TOUCH_EVIDENCE"], "1")
            self.assertTrue(EVIDENCE.is_file() and os.access(EVIDENCE, os.X_OK)
                            and EVIDENCE.resolve() == EVIDENCE,
                            "build the fixed touch-owner-evidence example first")
            evidence = str(EVIDENCE)
        if os.geteuid() == 0:
            self.skipTest("run the disposable owner lab as an unprivileged user")
        with (tempfile.TemporaryDirectory(prefix="touch-owner-lab-") as scratch,
              tempfile.TemporaryDirectory(prefix="touch-owner-host-sentinel-") as host,
              socket.socket(socket.AF_UNIX) as sentinel):
            sentinel_path = str(Path(host) / "never-connect.sock")
            sentinel.bind(sentinel_path)
            sentinel.listen(1)
            sentinel.set_inheritable(True)  # Explicitly challenge close_fds.
            # First separate namespace availability from sandbox assertions:
            # an isolation regression must fail, never become a prerequisite skip.
            probe = subprocess.run(
                sandbox(scratch, xvfb, evidence) + ["/usr/bin/python3", "-c", "pass"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                check=False, close_fds=True,
            )
            if probe.returncode:
                self.skipTest("bubblewrap allowlist setup unavailable (probe failed)")
            isolation = subprocess.run(
                sandbox(scratch, xvfb, evidence) + ["/usr/bin/python3", "-c",
                    "import os,runpy; "
                    "runpy.run_path('/lab/touch_owner_lab.py')['verify_sandbox'](); "
                    "assert not os.path.exists(" + repr(sentinel_path) + ")"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                check=False, close_fds=True,
            )
            self.assertEqual(isolation.returncode, 0, "allowlist/socket isolation failed")
            result = subprocess.run(
                sandbox(scratch, xvfb, evidence) + ["/usr/bin/python3", "/lab/touch_owner_lab.py"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=52, check=False, close_fds=True,
            )
            sentinel.setblocking(False)
            with self.assertRaises(BlockingIOError):
                connection, _ = sentinel.accept()
                connection.close()
            # Do not expose subprocess argv, Xauthority contents, cookies, or
            # X server diagnostics even when the fixture fails.
            self.assertEqual(result.returncode, 0,
                             "owned-session lab failed; raw diagnostics suppressed")
            expected = MARKERS
            if evidence:
                expected = MARKERS | {"owner-lab:" + name + ":OK" for name in EVIDENCE_CASES}
            self.assertEqual(set(result.stdout.splitlines()), expected)
            self.assertFalse(bool(result.stderr), "unexpected private lab diagnostics")
            self.assertFalse(list(Path(scratch).glob("*/Xauthority*")))
            self.assertFalse(list(Path(scratch).glob("*/owner.sock")))


if __name__ == "__main__":
    unittest.main()
