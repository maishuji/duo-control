"""Opt-in disposable live guardian acceptance; never host or sole-owner recovery."""

import os
import importlib.util
import sys
import types
from unittest.mock import patch
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

from tests.test_touch_owner_lab import EVIDENCE, sandbox, xvfb_executable


FIXTURE = Path(__file__).parent / "fixtures/touch_owner_guardian_lab.py"
CASES = ("recover", "drift", "revoke", "apply-first-cut", "apply-second-cut",
         "return-partial", "return-final", "return-reply-nonzero", "server-death",
         "guardian-loss", "guardian-inflight-loss", "return-late-reply")


def guardian_sandbox(scratch, xvfb):
    args = sandbox(scratch, xvfb, str(EVIDENCE))
    # Add exactly one fixture before the empty root is remounted read-only.
    index = args.index("--remount-ro")
    args[index:index] = ["--ro-bind", str(FIXTURE.resolve()), "/lab/touch_owner_guardian_lab.py"]
    return args


def parked_executor(channel, case, counts, parent, inherited):
    for resource in inherited:
        resource.close()
    channel.recv(1)  # Wait for the actual recovery_step command, without setters.
    channel.sendall(b'{"parked":true}\n')
    __import__('signal').pause()


class LiveGuardianLabTests(unittest.TestCase):
    def test_recovery_fork_closes_active_client_while_alive(self):
        fixtures = str(FIXTURE.parent)
        sys.path.insert(0, fixtures)
        try:
            spec = importlib.util.spec_from_file_location("guardian_descriptor_probe", FIXTURE)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(fixtures)
        resources = [socket.socketpair() for _ in range(7)]
        owner = module.Guardian.__new__(module.Guardian)
        owner.channel, owner.control, owner.endpoint = [pair[0] for pair in resources[:3]]
        owner.server = types.SimpleNamespace(stdout=resources[3][0])
        owner.evidence = types.SimpleNamespace(stdin=resources[4][0], stdout=resources[5][0])
        owner.active_client = resources[6][0]
        owner.case, owner.counts, owner.parent = "descriptor-only", None, None
        owner.recovery_pids = []

        def check_reply(channel):
            self.assertEqual(channel.recv(1024), b'{"parked":true}\n')
            owner.active_client.close()
            peer = resources[6][1]
            peer.settimeout(.3)
            self.assertEqual(peer.recv(1), b'')
            os.kill(owner.recovery_pids[0], 0)  # EOF must precede child teardown.
            raise RuntimeError("probe complete")

        try:
            with patch.object(module, "recovery_executor", parked_executor), patch.object(
                    module.lab, "receive", check_reply):
                with self.assertRaisesRegex(RuntimeError, "probe complete"):
                    owner.recovery_step("return-calibration")
        finally:
            for pair in resources:
                for resource in pair:
                    resource.close()
    def test_live_owner_survives_subordinate_supervisor_loss(self):
        if os.environ.get("DUO_TEST_TOUCH_EVIDENCE") != "1":
            self.skipTest("set DUO_TEST_TOUCH_EVIDENCE=1 for the live guardian experiment")
        missing = [tool for tool in ("bwrap", "xinput", "xauth")
                   if shutil.which(tool, path="/usr/bin:/bin") is None]
        xvfb = xvfb_executable(os.environ.get("DUO_TEST_XVFB"))
        if xvfb is None:
            missing.append("Xvfb")
        if missing:
            self.skipTest("missing disposable guardian tools: " + ", ".join(missing))
        if os.geteuid() == 0:
            self.skipTest("run as an unprivileged user")
        self.assertTrue(EVIDENCE.is_file() and os.access(EVIDENCE, os.X_OK)
                        and EVIDENCE.resolve() == EVIDENCE,
                        "build the fixed touch-owner-evidence example first")
        with (tempfile.TemporaryDirectory(prefix="touch-guardian-") as scratch,
              tempfile.TemporaryDirectory(prefix="touch-guardian-host-") as host,
              socket.socket(socket.AF_UNIX) as sentinel):
            sentinel_path = str(Path(host) / "never-connect.sock")
            sentinel.bind(sentinel_path)
            sentinel.listen(1)
            sentinel.set_inheritable(True)
            probe = subprocess.run(
                guardian_sandbox(scratch, xvfb) + ["/usr/bin/python3", "-c", "pass"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                check=False, close_fds=True)
            if probe.returncode:
                self.skipTest("bubblewrap allowlist setup unavailable (probe failed)")
            isolated = subprocess.run(
                guardian_sandbox(scratch, xvfb) + ["/usr/bin/python3", "-c",
                    "import os,runpy; "
                    "runpy.run_path('/lab/touch_owner_lab.py')['verify_sandbox'](); "
                    "assert not os.path.exists(" + repr(sentinel_path) + ")"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=3,
                check=False, close_fds=True)
            self.assertEqual(isolated.returncode, 0, "guardian isolation failed")
            result = subprocess.run(
                guardian_sandbox(scratch, xvfb) + ["/usr/bin/python3", "/lab/touch_owner_guardian_lab.py"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=52, check=False, close_fds=True)
            sentinel.setblocking(False)
            with self.assertRaises(BlockingIOError):
                connection, _ = sentinel.accept()
                connection.close()
            # No cookie/argv/private X server diagnostics escape on failure.
            self.assertEqual(result.returncode, 0, "live guardian lab failed; diagnostics suppressed")
            self.assertFalse(bool(result.stderr), "unexpected private guardian diagnostics")
            self.assertEqual(set(result.stdout.splitlines()),
                             {"guardian-lab:" + case + ":OK" for case in CASES})
            self.assertFalse(list(Path(scratch).glob("*/Xauthority*")))
            self.assertFalse(list(Path(scratch).glob("*/owner.sock")))


if __name__ == "__main__":
    unittest.main()
