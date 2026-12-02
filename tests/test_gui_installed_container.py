"""Pure installed-container safety regressions: no Docker, GTK, apt, or display."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import gui_installed_container_smoke as smoke


CID = "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
TOKEN = "c" * 32


def result(stdout="", returncode=0):
    return SimpleNamespace(stdout=stdout, returncode=returncode)


def image(tags=None, identity=IMAGE_ID, digests=None):
    return {"Id": identity, "RepoTags": tags or [], "RepoDigests": digests or [smoke.IMAGE],
            "Architecture": "amd64", "Os": "linux"}


class CommandSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.package = self.root / "duo-control-gui.deb"
        self.package.write_bytes(b"package sentinel")
        self.scripts = {}
        for name in smoke.SCRIPTS:
            path = self.root / name
            path.touch()
            self.scripts[name] = path

    def create(self, **changes):
        args = dict(docker="/usr/bin/docker", package=self.package, scripts=self.scripts,
                    cidfile=self.root / "container.cid", token=TOKEN)
        args.update(changes)
        return smoke.create_command(**args)

    def test_only_four_explicit_regular_readonly_file_mounts(self):
        command = self.create()
        mounts = [command[index + 1] for index, item in enumerate(command) if item == "--mount"]
        self.assertEqual(len(mounts), 4)
        sources = {str(self.package), *map(str, self.scripts.values())}
        for value in mounts:
            fields = value.split(",")
            self.assertEqual(len(fields), 5)
            self.assertEqual(fields[0], "type=bind")
            self.assertIn(fields[1].removeprefix("source="), sources)
            self.assertTrue(fields[2].startswith("destination=/duo-input/"))
            self.assertEqual(fields[3:], ["readonly", "bind-propagation=rprivate"])
        for option in ("--privileged", "--device", "--volume", "-v", "--pid=host", "--ipc=host",
                       "--network=host", "--userns=host", "--gpus", "--volumes-from"):
            self.assertNotIn(option, command)
        for variable in ("DISPLAY=", "DBUS_SESSION_BUS_ADDRESS=", "AT_SPI_BUS_ADDRESS=", "HOME="):
            self.assertFalse(any(item.startswith("--env=" + variable) for item in command))

    def test_limits_no_new_privileges_and_digest_are_mandatory(self):
        command = self.create()
        for option in ("--security-opt=no-new-privileges:true", "--cap-drop=ALL", "--memory=2g",
                       "--memory-swap=2g", "--cpus=2", "--pids-limit=256", "--pull=never",
                       "--platform=linux/amd64", "--network=bridge", "--log-opt=max-size=1m"):
            self.assertIn(option, command)
        self.assertEqual(smoke.IMAGE, "debian@sha256:2c037a04925515fdd6ea85ea14a682d0e79931f5e9f5d07b6dbfc6ba12f9e858")
        self.assertEqual(command[-4:], [smoke.IMAGE, "-eu", "-c", smoke.INIT])

    def test_mount_rejects_directories_links_missing_and_delimiter_injection(self):
        link = self.root / "link"
        link.symlink_to(self.package)
        comma = self.root / "bad,readonly=false"
        comma.touch()
        for source in (self.root, link, self.root / "missing", comma, Path("relative.deb")):
            with self.subTest(source=source):
                with self.assertRaises(smoke.archive.Failure):
                    smoke.mount(source, "/duo-input/package")

    def test_extra_or_missing_script_is_rejected(self):
        for scripts in ({}, dict(self.scripts, extra=self.package)):
            with self.assertRaises(smoke.archive.Failure):
                self.create(scripts=scripts)

    def test_injected_ownership_token_is_rejected(self):
        with self.assertRaises(smoke.archive.Failure):
            self.create(token="--privileged")

    def test_fixed_installed_path_and_no_arbitrary_binary_cli(self):
        self.assertEqual(smoke.BINARY, "/usr/bin/duo-control-gui")
        self.assertEqual(smoke.PACKAGE, smoke.ROOT / ".private/debian-validation/duo-control-gui.deb")
        with mock.patch.object(smoke.sys, "argv", ["smoke", "--binary", "/untrusted"]):
            with self.assertRaises(SystemExit) as error:
                smoke.main()
        self.assertEqual(error.exception.code, 2)

    def test_internal_modes_fail_closed_on_host(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            for mode in (smoke.container_root, smoke.container_run, smoke.desktop_run):
                with self.subTest(mode=mode.__name__):
                    with self.assertRaisesRegex(smoke.archive.Failure, "isolated container"):
                        mode()

    def test_init_denies_service_starts_before_any_install(self):
        self.assertLess(smoke.INIT.index("exit 101"), smoke.INIT.index("apt-get"))
        self.assertIn("test -f /.dockerenv", smoke.INIT)
        self.assertIn("--no-install-recommends /duo-input/duo-control-gui.deb", smoke.INIT)
        for package in ("python3-pyatspi", "python3-gi", "xvfb", "xauth", "at-spi2-core", "dbus-daemon"):
            self.assertIn(package, smoke.INIT)

    def test_container_wrapper_requires_fixture_and_execs_only_it(self):
        self.assertIn('${DUO_GUI_SMOKE_KSCREEN_FIXTURE:?', smoke.WRAPPER)
        self.assertIn('exec "$DUO_GUI_SMOKE_KSCREEN_FIXTURE" "$@"', smoke.WRAPPER)
        self.assertNotIn("/usr/bin/kscreen-doctor", smoke.WRAPPER)
        self.assertNotIn("eval", smoke.WRAPPER)

    def test_unavailable_docker_does_not_inspect_or_install_package(self):
        with mock.patch.object(smoke.os, "geteuid", return_value=1000):
            with mock.patch.object(smoke.shutil, "which", return_value=None):
                with mock.patch.object(smoke, "inspect_package") as inspect:
                    with self.assertRaises(smoke.archive.UnsafeEnvironment):
                        smoke.host_run()
                    inspect.assert_not_called()

    def test_host_preflight_rejects_bad_archive_before_docker_lifecycle(self):
        with mock.patch.object(smoke, "PACKAGE", self.package):
            with mock.patch.object(smoke.os, "geteuid", return_value=1000):
                with mock.patch.object(smoke.shutil, "which", return_value="/usr/bin/docker"):
                    with mock.patch.object(smoke, "command", return_value=result()):
                        with mock.patch.object(smoke, "inspect_package", side_effect=smoke.archive.Failure("bad archive")):
                            with mock.patch.object(smoke, "Supervisor") as supervisor:
                                with self.assertRaisesRegex(smoke.archive.Failure, "bad archive"):
                                    smoke.host_run()
                                supervisor.assert_not_called()
        self.assertEqual(self.package.read_bytes(), b"package sentinel")

    def test_shared_default_still_builds_gui_only_before_private_run(self):
        with mock.patch.object(smoke.shared.sys, "argv", ["smoke", "--cargo", "fixture-cargo"]):
            with mock.patch.dict(os.environ, {"DISPLAY": ":fixture"}):
                with mock.patch.object(smoke.shared, "built_executable", return_value="/known") as build:
                    with mock.patch.object(smoke.shared, "run_private", return_value=0) as run:
                        self.assertEqual(smoke.shared.main(), 0)
        build.assert_called_once_with("fixture-cargo")
        run.assert_called_once_with("/known")


class X11ReadinessTests(unittest.TestCase):
    def setUp(self):
        guard = mock.patch.object(smoke, "require_container")
        guard.start()
        self.addCleanup(guard.stop)

    def test_unprivileged_xvfb_keeps_stderr_without_disabling_authentication(self):
        command = smoke.gui_user_command(Path("/tmp/duo-runtime"))
        self.assertIn("--reuid=1000", command)
        self.assertIn("--regid=1000", command)
        self.assertIn("--no-new-privs", command)
        self.assertIn("-i", command)
        self.assertIn("TMPDIR=/home/duo-smoke", command)
        self.assertEqual(command[command.index("-e") + 1], str(smoke.XVFB_LOG))
        self.assertIn("-nolisten tcp", command[command.index("-s") + 1])
        self.assertNotIn("-ac", command[command.index("-s") + 1])
        self.assertIn("x11-utils", smoke.INIT)

    def test_socket_directory_is_sticky_world_writable_and_chowned_before_drop(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".X11-unix"
            with mock.patch.object(smoke.os, "chown") as chown:
                smoke.prepare_x11_socket_directory(path)
            self.assertTrue(path.is_dir())
            self.assertEqual(path.stat().st_mode & 0o7777, 0o1777)
            chown.assert_called_once_with(path, 0, 0)
            smoke.require_container.assert_called_once_with(root=True)

    def test_socket_directory_rejects_links_without_changing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.mkdir(mode=0o700)
            link = Path(directory) / ".X11-unix"
            link.symlink_to(target, target_is_directory=True)
            with mock.patch.object(smoke.os, "chown") as chown:
                with self.assertRaisesRegex(smoke.archive.Failure, "symlink"):
                    smoke.prepare_x11_socket_directory(link)
            self.assertEqual(target.stat().st_mode & 0o7777, 0o700)
            chown.assert_not_called()

    def test_readiness_failure_never_launches_gui_and_still_reports(self):
        with mock.patch.object(smoke, "wait_for_x11", side_effect=smoke.archive.Failure("not ready")):
            with mock.patch.object(smoke.shared, "run_private") as gui:
                with mock.patch.object(smoke, "report_x11") as report:
                    with self.assertRaisesRegex(smoke.archive.Failure, "not ready"):
                        smoke.run_gui_checks()
        gui.assert_not_called()
        report.assert_called_once_with()

    def test_gui_failure_is_not_retried_or_hidden_by_diagnostic_failure(self):
        with mock.patch.object(smoke, "wait_for_x11") as ready:
            with mock.patch.object(smoke.shared, "run_private", return_value=1) as gui:
                with mock.patch.object(smoke, "report_x11", side_effect=OSError("server disappeared")):
                    with mock.patch.object(smoke.subprocess, "run") as desktop:
                        self.assertEqual(smoke.run_gui_checks(), 1)
        ready.assert_called_once_with()
        gui.assert_called_once_with(smoke.BINARY)
        desktop.assert_not_called()

    def test_normal_checks_probe_before_each_launch_and_always_report(self):
        events = []
        with mock.patch.object(smoke, "wait_for_x11", side_effect=lambda: events.append("ready")):
            with mock.patch.object(smoke.shared, "run_private", side_effect=lambda binary: events.append("shared") or 0):
                with mock.patch.object(smoke, "report_x11", side_effect=lambda: events.append("diagnostics")):
                    with mock.patch.object(smoke.subprocess, "run", side_effect=lambda *a, **k: events.append("desktop") or result()) as desktop:
                        self.assertEqual(smoke.run_gui_checks(), 0)
        self.assertEqual(events, ["ready", "shared", "ready", "desktop", "diagnostics"])
        self.assertEqual(desktop.call_args.args[0][:2], ["dbus-run-session", "--"])
        self.assertEqual(desktop.call_args.kwargs["timeout"], 45)

    def test_probe_uses_same_local_display_and_inherited_auth_as_gui(self):
        with mock.patch.dict(os.environ, {"DISPLAY": ":99", "XAUTHORITY": "/private/auth"}):
            with mock.patch.object(smoke.subprocess, "run", return_value=result()) as run:
                smoke.probe_x11()
        run.assert_called_once_with(["xdpyinfo", "-display", ":99"], capture_output=True, text=True, timeout=3)

    def test_probe_rejects_network_and_missing_displays_before_execution(self):
        for display in ("", "host:0", "localhost:99", ":99;bad"):
            with self.subTest(display=display):
                with mock.patch.dict(os.environ, {"DISPLAY": display}):
                    with mock.patch.object(smoke.subprocess, "run") as run:
                        with self.assertRaises(smoke.archive.Failure):
                            smoke.probe_x11()
                        run.assert_not_called()

    def test_readiness_retries_transient_failure_until_authenticated_connection(self):
        failed = SimpleNamespace(returncode=1, stderr="cannot open display")
        with mock.patch.dict(os.environ, {"DISPLAY": ":99"}):
            with mock.patch.object(smoke, "probe_x11", side_effect=[failed, result()]) as probe:
                with mock.patch.object(smoke.time, "sleep"):
                    smoke.wait_for_x11()
        self.assertEqual(probe.call_count, 2)

    def test_readiness_timeout_retains_x11_error(self):
        failed = SimpleNamespace(returncode=1, stderr="Authorization required")
        with mock.patch.object(smoke, "probe_x11", return_value=failed):
            with mock.patch.object(smoke.time, "monotonic", side_effect=[0, 0, 11]):
                with mock.patch.object(smoke.time, "sleep"):
                    with self.assertRaisesRegex(smoke.archive.Failure, "Authorization required"):
                        smoke.wait_for_x11()

    def test_hung_probe_is_bounded_and_not_treated_as_readiness(self):
        with mock.patch.object(smoke, "probe_x11", side_effect=subprocess.TimeoutExpired("xdpyinfo", 3)):
            with mock.patch.object(smoke.time, "monotonic", side_effect=[0, 0, 11]):
                with mock.patch.object(smoke.time, "sleep"):
                    with self.assertRaisesRegex(smoke.archive.Failure, "xdpyinfo timed out"):
                        smoke.wait_for_x11()

    def test_diagnostics_do_not_disclose_xauthority_cookie_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            authority = Path(directory) / "auth"
            authority.write_text("secret-cookie-sentinel")
            with mock.patch.dict(os.environ, {"DISPLAY": ":99999", "XAUTHORITY": str(authority)}):
                with mock.patch.object(smoke, "probe_x11", return_value=SimpleNamespace(returncode=1, stderr="cannot open display")):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        smoke.report_x11()
            self.assertIn("XAUTHORITY metadata", output.getvalue())
            self.assertIn("cannot open display", output.getvalue())
            self.assertNotIn("secret-cookie-sentinel", output.getvalue())


class CommandBoundsTests(unittest.TestCase):
    def test_cli_timeout_cleans_only_its_owned_process_group(self):
        process = mock.Mock()
        process.poll.return_value = None
        with mock.patch.object(smoke.subprocess, "Popen", return_value=process):
            with mock.patch.object(smoke.time, "monotonic", side_effect=[0, 2]):
                with mock.patch.object(smoke.shared, "cleanup_group") as cleanup:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        smoke.command(["docker", "wait", CID], timeout=1)
        cleanup.assert_called_once_with(process)

    def test_output_overflow_is_rejected_even_after_cli_exits(self):
        process = mock.Mock(returncode=0)
        process.poll.return_value = 0

        def spawn(args, **kwargs):
            kwargs["stdout"].write(b"x" * 9)
            kwargs["stdout"].flush()
            return process

        with mock.patch.object(smoke.subprocess, "Popen", side_effect=spawn):
            with mock.patch.object(smoke, "MAX_OUTPUT", 8):
                with self.assertRaisesRegex(smoke.archive.Failure, "output exceeds"):
                    smoke.command(["docker", "logs", CID])

    def test_host_session_environment_never_reaches_docker_cli(self):
        process = mock.Mock(returncode=0)
        process.poll.return_value = 0
        with mock.patch.dict(os.environ, {"DISPLAY": ":host", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/host"}):
            with mock.patch.object(smoke.subprocess, "Popen", return_value=process) as spawn:
                smoke.command(["docker", "version"])
        env = spawn.call_args.kwargs["env"]
        self.assertNotIn("DISPLAY", env)
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cidfile = Path(self.temporary.name) / "container.cid"
        self.run = mock.Mock(return_value=result())
        self.supervisor = smoke.Supervisor("docker", self.run)
        self.supervisor.token = TOKEN

    def owned(self, token=TOKEN, identity=CID):
        return result(json.dumps([{"Id": identity, "Config": {"Labels": {smoke.LABEL: token}}}]))

    def calls(self):
        return [call.args[0][1:] for call in self.run.call_args_list]

    def test_only_full_container_id_is_accepted(self):
        self.assertEqual(smoke.container_id(CID + "\n"), CID)
        for value in ("duo", "a" * 12, "--all", CID + "\n" + CID, "", "g" * 64):
            with self.subTest(value=value):
                with self.assertRaises(smoke.archive.Failure):
                    smoke.container_id(value)

    def test_interrupted_create_recovers_exact_owned_cidfile(self):
        self.cidfile.write_text(CID)
        self.run.side_effect = [self.owned(), result(), result()]
        self.supervisor.cleanup(self.cidfile)
        self.assertEqual(self.calls(), [["inspect", "--type=container", CID],
                                       ["stop", "--time=3", CID], ["rm", CID]])

    def test_ownership_mismatch_never_stops_or_removes(self):
        self.supervisor.cid = CID
        for reply in (self.owned(token="foreign"), self.owned(identity="d" * 64)):
            self.run.reset_mock()
            self.run.side_effect = None
            self.run.return_value = reply
            with self.assertRaisesRegex(smoke.archive.Failure, "ownership mismatch"):
                self.supervisor.cleanup(self.cidfile)
            self.assertEqual(self.calls(), [["inspect", "--type=container", CID]])

    def test_no_owned_container_never_uses_broad_prune(self):
        self.supervisor.cleanup(self.cidfile)
        self.run.assert_not_called()

    def test_preexisting_image_is_not_pulled_or_removed(self):
        self.run.side_effect = [result(IMAGE_ID), result(json.dumps([image()])), result(json.dumps([image()]))]
        self.supervisor.acquire_image()
        self.supervisor.cleanup(self.cidfile)
        self.assertFalse(self.supervisor.pull_attempted)
        self.assertFalse(any("pull" in call or "rm" in call for call in self.calls()))

    def test_new_unreferenced_image_removed_by_digest_without_force(self):
        self.supervisor.preexisting = set()
        self.supervisor.pull_attempted = True
        self.run.side_effect = [result(json.dumps([image()])), result(), result()]
        self.supervisor.cleanup(self.cidfile)
        self.assertEqual(self.calls(), [["image", "inspect", smoke.IMAGE],
                                       ["ps", "--all", "--quiet", "--filter", "ancestor=" + IMAGE_ID],
                                       ["image", "rm", smoke.IMAGE]])

    def test_preexisting_id_tags_other_digests_and_containers_preserve_image(self):
        for before, info, users in (({IMAGE_ID}, image(), ""), (set(), image(tags=["debian:12"]), ""),
                                    (set(), image(digests=[smoke.IMAGE, "other@sha256:foo"]), ""),
                                    (set(), image(), "another-container")):
            with self.subTest(before=before, info=info, users=users):
                self.run.reset_mock()
                self.supervisor.preexisting = before
                self.supervisor.pull_attempted = True
                self.run.side_effect = [result(json.dumps([info])), result(users)]
                self.supervisor.cleanup(self.cidfile)
                self.assertFalse(any("rm" in call for call in self.calls()))

    def test_failed_or_interrupted_pull_still_attempts_safe_cleanup(self):
        for failure in (subprocess.TimeoutExpired("pull", 300), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                self.run.reset_mock()
                self.run.side_effect = [result(""), result(returncode=1), failure,
                                        result(json.dumps([image()])), result(), result()]
                with self.assertRaises(type(failure)):
                    self.supervisor.execute(None, None, Path(self.temporary.name))
                self.assertEqual(self.calls()[-1], ["image", "rm", smoke.IMAGE])

    def execute_failure(self, failure):
        self.supervisor.cid = CID
        with mock.patch.object(self.supervisor, "acquire_image"):
            with mock.patch.object(smoke, "create_command", return_value=["docker", "create"]):
                self.cidfile.write_text(CID)
                # execute uses container.cid in the supplied working directory.
                self.run.side_effect = [result(CID), self.owned(), result(), failure,
                                        result("bounded container logs"), self.owned(), result(), result()]
                with self.assertRaises(type(failure)):
                    self.supervisor.execute(None, None, Path(self.temporary.name))
        self.assertEqual(self.calls()[-2:], [["stop", "--time=3", CID], ["rm", CID]])
        self.assertIn(["logs", CID], self.calls())

    def test_runtime_timeout_logs_and_removes_only_owned_container(self):
        self.execute_failure(subprocess.TimeoutExpired("wait", 900))

    def test_runtime_interrupt_logs_and_removes_only_owned_container(self):
        self.execute_failure(KeyboardInterrupt())

    def test_failed_create_still_cleans_cidfile_container(self):
        def create(*args, **kwargs):
            self.cidfile.write_text(CID)
            raise subprocess.TimeoutExpired("create", 30)
        with mock.patch.object(self.supervisor, "acquire_image"):
            with mock.patch.object(smoke, "create_command", return_value=["docker", "create"]):
                def dispatch(args, **kwargs):
                    if args == ["docker", "create"]:
                        return create()
                    if "inspect" in args:
                        return self.owned()
                    return result()
                self.run.side_effect = dispatch
                with self.assertRaises(subprocess.TimeoutExpired):
                    self.supervisor.execute(None, None, Path(self.temporary.name))
        self.assertEqual(self.calls()[-2:], [["stop", "--time=3", CID], ["rm", CID]])


if __name__ == "__main__":
    unittest.main()
