"""Pure subprocess regressions for the optional smoke test; no dpkg required."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import gui_deb_package_smoke as smoke


@unittest.skipIf(os.geteuid() == 0, "run helper-process tests as an ordinary user")
class SmokeOutputLimitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        # Bypass installed-tool discovery: these tests run only our Python helpers.
        self.runner = smoke.Runner.__new__(smoke.Runner)
        self.runner.working = self.root
        self.runner.env = {"PATH": smoke.SYSTEM_PATH, "LC_ALL": "C"}
        self.processes = []
        self.streams = {}
        self.collected = {"stdout": 0, "stderr": 0}
        self.real_popen = subprocess.Popen
        self.real_read = os.read
        self.addCleanup(self.cleanup_processes)

    def cleanup_processes(self):
        for process in self.processes:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            for stream in (process.stdout, process.stderr):
                stream.close()

    def spawn(self, *args, **kwargs):
        process = self.real_popen(*args, **kwargs)
        self.processes.append(process)
        self.streams[process.stdout.fileno()] = "stdout"
        self.streams[process.stderr.fileno()] = "stderr"
        return process

    def read(self, descriptor, size):
        data = self.real_read(descriptor, size)
        if descriptor in self.streams:
            self.collected[self.streams[descriptor]] += len(data)
        return data

    def assert_stopped_and_reaped(self, killpg):
        self.assertEqual(len(self.processes), 1)
        process = self.processes[0]
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertIsNotNone(process.returncode, "the helper leader was not reaped")
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

    def test_stdout_overflow_stops_after_budget_plus_one_detection_byte(self):
        # Finite output keeps even the old broken implementation safe to test.
        code = "import os,time; os.write(1,b'x'*12288); time.sleep(5)"
        with mock.patch.object(smoke, "MAX_TAR_BYTES", 4096):
            with mock.patch.object(smoke, "TIMEOUT", 1):
                with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                    with mock.patch.object(smoke.os, "read", side_effect=self.read):
                        with mock.patch.object(smoke.os, "killpg", wraps=os.killpg) as killpg:
                            with self.assertRaisesRegex(smoke.Failure, "stdout.*limit"):
                                self.runner.run([sys.executable, "-c", code])
        self.assertEqual(self.collected["stdout"], 4097)
        self.assert_stopped_and_reaped(killpg)

    def test_stderr_overflow_is_bounded_even_when_exit_check_is_disabled(self):
        code = "import os,time; os.write(2,b'e'*131072); time.sleep(5)"
        with mock.patch.object(smoke, "TIMEOUT", 1):
            with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                with mock.patch.object(smoke.os, "read", side_effect=self.read):
                    with mock.patch.object(smoke.os, "killpg", wraps=os.killpg) as killpg:
                        with self.assertRaisesRegex(smoke.Failure, "stderr.*limit"):
                            self.runner.run([sys.executable, "-c", code], check=False)
        self.assertEqual(self.collected["stderr"], 65537)
        self.assert_stopped_and_reaped(killpg)

    def test_exact_limits_preserve_binary_output_without_communicate(self):
        code = "import os; os.write(1,bytes(range(256))*16); os.write(2,b'e'*65536)"
        with mock.patch.object(smoke, "MAX_TAR_BYTES", 4096):
            with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                with mock.patch.object(self.real_popen, "communicate", side_effect=AssertionError("unbounded communicate")):
                    result = self.runner.run([sys.executable, "-c", code])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, bytes(range(256)) * 16)
        self.assertEqual(result.stderr, b"e" * 65536)
        self.assertTrue(all(stream.closed for stream in (self.processes[0].stdout, self.processes[0].stderr)))

    def test_monotonic_deadline_is_not_reset_by_continuing_output(self):
        code = "import os,time\nwhile True:\n os.write(1,b'x'*32)\n time.sleep(0.01)"
        started = time.monotonic()
        with mock.patch.object(smoke, "TIMEOUT", 0.2):
            with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                with mock.patch.object(smoke.os, "killpg", wraps=os.killpg) as killpg:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.runner.run([sys.executable, "-c", code])
        self.assertLess(time.monotonic() - started, 2)
        self.assert_stopped_and_reaped(killpg)

    def test_deadline_also_bounds_process_wait_after_both_pipes_close(self):
        code = "import os,time; os.close(1); os.close(2); time.sleep(5)"
        with mock.patch.object(smoke, "TIMEOUT", 0.2):
            with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                with mock.patch.object(smoke.os, "killpg", wraps=os.killpg) as killpg:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        self.runner.run([sys.executable, "-c", code])
        self.assert_stopped_and_reaped(killpg)

    def test_nonzero_exit_keeps_bounded_output_and_check_behavior(self):
        code = "import os; os.write(1,b'out'); os.write(2,b'error'); raise SystemExit(7)"
        result = self.runner.run([sys.executable, "-c", code], check=False)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (7, b"out", b"error"))
        with self.assertRaisesRegex(smoke.Failure, "command exited 7: error"):
            self.runner.run([sys.executable, "-c", code])

    def test_oversized_preflight_never_reaches_fake_root_and_cleans_snapshot(self):
        helper = self.root / "oversized-archive-tool"
        helper.write_text(f"#!{sys.executable}\nimport os,time\nos.write(1,b'x'*12288)\ntime.sleep(5)\n")
        helper.chmod(0o755)
        package = self.root / "fixture.deb"
        package.write_bytes(b"artifact sentinel: must remain unchanged")
        package.with_name("fixture.manifest.json").write_text(json.dumps({
            "manifest_format": 1,
            "artifacts": [{"filename": package.name, "size_bytes": package.stat().st_size,
                           "sha256": smoke.sha256(package)}],
            "safety": {"writer": False},
            "provenance": {"numberpad_upstream_commit": "fixture"},
        }), encoding="utf-8")
        original_hash = smoke.sha256(package)
        real_runner = smoke.Runner
        working_directories = []

        def isolated_runner(working):
            runner = real_runner.__new__(real_runner)
            runner.working = working
            runner.env = self.runner.env
            runner.deb = str(helper)
            runner.dpkg = "/must-not-execute-dpkg"
            working_directories.append(working)
            return runner

        with mock.patch.object(smoke, "Runner", side_effect=isolated_runner):
            with mock.patch.object(smoke, "lifecycle") as lifecycle:
                with mock.patch.object(smoke, "MAX_TAR_BYTES", 4096):
                    with mock.patch.object(smoke, "TIMEOUT", 1):
                        with mock.patch.object(smoke.subprocess, "Popen", side_effect=self.spawn):
                            with mock.patch.object(smoke.os, "read", side_effect=self.read):
                                with self.assertRaisesRegex(smoke.Failure, "stdout.*limit"):
                                    smoke.smoke(package)
        lifecycle.assert_not_called()
        self.assertEqual(len(self.processes), 1)
        self.assertIsNotNone(self.processes[0].returncode)
        self.assertEqual(self.collected["stdout"], 4097)
        self.assertTrue(working_directories)
        self.assertTrue(all(not working.exists() for working in working_directories))
        self.assertEqual(smoke.sha256(package), original_hash)


if __name__ == "__main__":
    unittest.main()
