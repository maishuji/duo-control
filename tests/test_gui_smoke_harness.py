"""Pure unit tests for the optional GUI harness; no GTK or desktop required."""

import json
import os
from pathlib import Path
import signal
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import gui_numberpad_smoke as smoke


class HarnessTests(unittest.TestCase):
    def artifact(self, executable, features=None):
        return json.dumps({
            "reason": "compiler-artifact",
            "target": {"name": "duo-control-gui"},
            "features": features if features is not None else ["gui"],
            "executable": str(executable),
        })

    def test_build_uses_cargo_artifact_not_default_target_path(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom-target" / "duo-control-gui"
            executable.parent.mkdir()
            executable.touch()
            result = SimpleNamespace(stdout=self.artifact(executable))
            with mock.patch.object(smoke.subprocess, "run", return_value=result) as build:
                self.assertEqual(smoke.built_executable("fixture-cargo"), str(executable))
            args = build.call_args.args[0]
            self.assertIn("--no-default-features", args)
            self.assertEqual(args[args.index("--features") + 1], "gui")
            self.assertIn("--message-format=json", args)

    def test_build_rejects_packaged_or_write_features(self):
        for feature in ("packaged-helper-paths", "experimental-writes"):
            with self.subTest(feature=feature):
                result = SimpleNamespace(stdout=self.artifact("/unused", ["gui", feature]))
                with mock.patch.object(smoke.subprocess, "run", return_value=result):
                    with self.assertRaisesRegex(AssertionError, "gui-only"):
                        smoke.built_executable("fixture-cargo")

    def test_cleanup_escalates_group_even_if_leader_already_exited(self):
        child = mock.Mock(pid=424242, returncode=0)
        with mock.patch.object(smoke.os, "killpg") as kill:
            with mock.patch.object(smoke.time, "monotonic", side_effect=[0, 3]):
                smoke.cleanup_group(child)
        self.assertEqual(kill.call_args_list, [
            mock.call(child.pid, signal.SIGTERM),
            mock.call(child.pid, signal.SIGKILL),
        ])
        child.wait.assert_called_once_with(timeout=3)

    def test_missing_group_still_reaps_child(self):
        child = mock.Mock(pid=424242)
        with mock.patch.object(smoke.os, "killpg", side_effect=ProcessLookupError):
            smoke.cleanup_group(child)
        child.wait.assert_called_once_with()

    def test_late_queued_duplicate_is_rejected_at_completion(self):
        manager = SimpleNamespace(calls=1, pending=None)
        context = mock.Mock()
        context.pending.side_effect = [True, False, False]

        def late_callback(_blocking):
            manager.calls += 1
            manager.pending = object()

        context.iteration.side_effect = late_callback
        self.assertEqual(manager.calls, 1)
        with self.assertRaisesRegex(AssertionError, "late duplicate"):
            smoke.verify_service_completion(manager, 1, context)

    def test_completion_rejects_an_undrained_callback_queue(self):
        manager = SimpleNamespace(calls=1, pending=None)
        context = mock.Mock()
        context.pending.return_value = True
        with self.assertRaisesRegex(AssertionError, "did not quiesce"):
            smoke.verify_service_completion(manager, 1, context)
        self.assertEqual(context.iteration.call_count, 64)

    def test_interrupt_runs_owned_group_cleanup(self):
        child = mock.Mock()
        child.wait.side_effect = KeyboardInterrupt
        with mock.patch.object(smoke.sys, "argv", ["gui_numberpad_smoke.py"]):
            with mock.patch.dict(os.environ, {"DISPLAY": ":fixture"}):
                with mock.patch.object(smoke, "built_executable", return_value="/unused"):
                    with mock.patch.object(smoke.subprocess, "Popen", return_value=child):
                        with mock.patch.object(smoke, "cleanup_group") as cleanup:
                            self.assertEqual(smoke.main(), 130)
                            cleanup.assert_called_once_with(child)


if __name__ == "__main__":
    unittest.main()
