"""Pure fixtures/fakes only: never run xinput or touch driver/device/service state."""

import builtins
import io
import signal
import subprocess
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from integrations.numberpad import x11_tapping as tapping

HEADER = "Device 'Synthetic pad':\n"
PROPERTY = "libinput Tapping Enabled"


def inventory(value="1", *, default="0", header=HEADER):
    return (header + f"\t{PROPERTY} Default (301):\t{default}\n"
            + f"\t{PROPERTY} (300):\t{value}\n").encode()


def device_inventory(*, enabled="1", node='"/dev/input/event8"', product="1267, 12791",
                     header=HEADER):
    return (header + f"\tDevice Enabled (195):\t{enabled}\n"
            + f"\tDevice Node (321):\t{node}\n"
            + f"\tDevice Product ID (322):\t{product}\n").encode()


class FakeRunner:
    def __init__(self, stdout: Any = b"", stderr: Any = b"", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.calls = []
        self.failure: BaseException | None = None

    def __call__(self, argv, **limits):
        self.calls.append((argv, limits))
        if self.failure is not None:
            raise self.failure
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


def adapter(runner=None, **kwargs):
    return tapping.X11TappingAdapter(
        kwargs.pop("device_id", 17), device_name=kwargs.pop("device_name", "Synthetic pad"),
        lifetime_id=kwargs.pop("lifetime_id", "owner-lifetime-1"),
        runner=runner if runner is not None else FakeRunner(), **kwargs,
    )


class X11TappingTests(unittest.TestCase):
    def test_current_property_not_default_is_read_as_exact_boolean(self):
        for value, default, expected in (("0", "1", False), ("1", "0", True)):
            with self.subTest(value=value):
                runner = FakeRunner(inventory(value, default=default))
                self.assertIs(adapter(runner).read_tapping_enabled(), expected)
                self.assertEqual(runner.calls, [(
                    ("/usr/bin/xinput", "list-props", "17"),
                    {"timeout": 2.0, "max_output_bytes": 65536},
                )])

    def test_selected_device_snapshot_checks_node_product_and_enabled_state(self):
        for enabled, expected in (("0", False), ("1", True)):
            runner = FakeRunner(device_inventory(enabled=enabled))
            snapshot = adapter(runner).read_device_snapshot(timeout=0.25)
            self.assertEqual((snapshot.name, snapshot.event_path, snapshot.vendor,
                              snapshot.product, snapshot.enabled),
                             ("Synthetic pad", "/dev/input/event8", 1267, 12791, expected))
            self.assertEqual(runner.calls, [(
                ("/usr/bin/xinput", "list-props", "17"),
                {"timeout": 0.25, "max_output_bytes": 65536},
            )])

    def test_device_snapshot_rejects_mismatch_duplicate_unknown_and_malformed_identity(self):
        valid = device_inventory()
        invalid = (
            device_inventory(header="Device 'Other pad':\n"),
            device_inventory(enabled="2"),
            valid + b"\tDevice Enabled (196):\t1\n",
            valid.replace(b"/dev/input/event8", b"/dev/input/event08"),
            valid.replace(b"1267, 12791", b"1267, nope"),
            valid + b"garbage\n",
        )
        for output in invalid:
            with self.subTest(output=output), self.assertRaises(tapping.TappingError):
                adapter(FakeRunner(output)).read_device_snapshot(timeout=0.25)

    def test_device_snapshot_timeout_is_positive_and_bounded(self):
        runner = FakeRunner(device_inventory())
        api = adapter(runner)
        for timeout in (0, -1, 2.1, float("inf"), True, "1"):
            with self.subTest(timeout=timeout), self.assertRaises((TypeError, ValueError)):
                api.read_device_snapshot(timeout=timeout)
        self.assertEqual(runner.calls, [])

    def test_strict_inventory_rejects_missing_duplicate_malformed_and_wrong_device(self):
        invalid = [
            b"", HEADER.encode(),
            (HEADER + f"\t{PROPERTY} Default (301): 1\n").encode(),
            inventory() + f"\t{PROPERTY} (302): 0\n".encode(),
            inventory() + f"\t{PROPERTY} (302): invalid\n".encode(),
            inventory(header="Device 'Other pad':\n"),
            inventory(header="Device 'Synthetic pad' (17):\n"),
            inventory(header=""), inventory() + HEADER.encode(),
            inventory() + b"garbage\n", inventory() + b"\xff\n",
            inventory().replace(b"(300):", b"(bad):"),
            inventory().replace(b"(300):", b"(-1):"),
            inventory().replace(b"(300):", b"(300)"),
            inventory().replace(b"Enabled (300)", b"Enabled Extra (300)"),
        ]
        for output in invalid:
            with self.subTest(output=output), self.assertRaises(tapping.TappingError):
                adapter(FakeRunner(output)).read_tapping_enabled()

    def test_invalid_boolean_property_values_fail_closed(self):
        for value in ("", "2", "-1", "+1", "01", "true", "False", "1.0", "1, 0",
                      "1 0", "0x1", "１", "1\x00", "1\r"):
            with self.subTest(value=value), self.assertRaises(tapping.TappingError):
                adapter(FakeRunner(inventory(value))).read_tapping_enabled()

    def test_set_is_one_explicit_integer_property_request_without_readback(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                runner = FakeRunner()
                self.assertIsNone(adapter(runner).set_tapping_enabled(enabled))
                self.assertEqual(runner.calls, [(
                    ("/usr/bin/xinput", "set-prop", "17", "--type=int", "--format=8",
                     PROPERTY, "1" if enabled else "0"),
                    {"timeout": 2.0, "max_output_bytes": 65536},
                )])

    def test_set_requires_actual_bool_before_any_invocation(self):
        runner = FakeRunner()
        api = adapter(runner)
        for enabled in (0, 1, None, "1", [], object()):
            with self.subTest(value=enabled), self.assertRaises(TypeError):
                api.set_tapping_enabled(cast(Any, enabled))
        self.assertEqual(runner.calls, [])

    def test_exit_errors_are_checked_for_both_methods_without_retry_or_fallback(self):
        for method in ("set_tapping_enabled", "read_tapping_enabled"):
            for code in (1, -9):
                runner = FakeRunner(inventory(), b"synthetic failure", code)
                with self.subTest(method=method, code=code):
                    with self.assertRaises(subprocess.CalledProcessError) as caught:
                        getattr(adapter(runner), method)(*([False] if method.startswith("set") else []))
                    self.assertEqual(caught.exception.returncode, code)
                    self.assertEqual(len(runner.calls), 1)

    def test_runner_errors_and_interrupts_propagate_even_after_a_possible_write(self):
        for failure in (FileNotFoundError("missing pinned tool"), PermissionError("denied"),
                        subprocess.TimeoutExpired("xinput", 2),
                        tapping.OutputLimitExceeded("overflow"), RuntimeError("after mutation"),
                        KeyboardInterrupt()):
            for method in ("set_tapping_enabled", "read_tapping_enabled"):
                runner = FakeRunner()
                runner.failure = failure
                with self.subTest(error=type(failure), method=method):
                    with self.assertRaises(type(failure)) as caught:
                        getattr(adapter(runner), method)(*([True] if method.startswith("set") else []))
                    self.assertIs(caught.exception, failure)
                    self.assertEqual(len(runner.calls), 1)

    def test_failure_after_applied_mutation_propagates_without_retry_or_rollback(self):
        state = {"enabled": True}
        failure = RuntimeError("lost acknowledgment")

        def mutate_then_fail(argv, **limits):
            state["enabled"] = argv[-1] == "1"
            raise failure

        runner = mock.Mock(side_effect=mutate_then_fail)
        with self.assertRaises(RuntimeError) as caught:
            adapter(runner).set_tapping_enabled(False)
        self.assertIs(caught.exception, failure)
        self.assertIs(state["enabled"], False)
        runner.assert_called_once()

    def test_readback_is_separate_and_does_not_claim_setter_establishes_value(self):
        runner = FakeRunner(inventory("0"))
        api = adapter(runner)
        self.assertIsNone(api.set_tapping_enabled(True))
        self.assertEqual(len(runner.calls), 1)
        self.assertIs(api.read_tapping_enabled(), False)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(runner.calls[1][0][1], "list-props")

    def test_injected_runner_output_must_also_be_bounded_bytes(self):
        for stdout, stderr in ((b"x" * 65537, b""), (b"", b"x" * 65537),
                               (b"x" * 32768, b"y" * 32769)):
            for method in ("set_tapping_enabled", "read_tapping_enabled"):
                runner = FakeRunner(stdout, stderr)
                with self.subTest(method=method), self.assertRaises(tapping.OutputLimitExceeded):
                    getattr(adapter(runner), method)(*([True] if method.startswith("set") else []))
                self.assertEqual(len(runner.calls), 1)
        for stdout, stderr in (("text", b""), (b"", None)):
            with self.subTest(stdout=stdout, stderr=stderr), self.assertRaises(tapping.TappingError):
                adapter(FakeRunner(stdout, stderr)).set_tapping_enabled(False)

    def test_runner_completion_identity_and_exit_status_are_validated(self):
        for result in (None, False,
                       subprocess.CompletedProcess(("other",), 0, b"", b""),
                       subprocess.CompletedProcess((), True, b"", b"")):
            runner = mock.Mock(return_value=result)
            with self.subTest(result=result), self.assertRaises(tapping.TappingError):
                adapter(runner).set_tapping_enabled(True)
            runner.assert_called_once()

    def test_constructor_requires_numeric_id_and_coherent_explicit_identity(self):
        for device_id in (None, True, False, "17", "Synthetic pad", 1.0, -1):
            with self.subTest(device_id=device_id), self.assertRaises((TypeError, ValueError)):
                adapter(device_id=device_id)
        for field in ("device_name", "lifetime_id"):
            for value in (None, 1, "", " ", " pad", "pad ", "a\nb", "a\rb", "a\x00b", "a\tb"):
                with self.subTest(field=field, value=value), self.assertRaises((TypeError, ValueError)):
                    adapter(**{field: value})
        with self.assertRaises(TypeError):
            cast(Any, tapping.X11TappingAdapter)(17)
        with self.assertRaises(TypeError):
            adapter(runner=object())
        for device_id in (0, 17):
            runner = FakeRunner()
            api = adapter(runner, device_id=device_id)
            self.assertEqual((api.device_id, api.device_name, api.lifetime_id),
                             (device_id, "Synthetic pad", "owner-lifetime-1"))
            self.assertEqual(runner.calls, [])
            with self.assertRaises(AttributeError):
                cast(Any, api).device_id = 21

    def test_exact_supplied_name_is_not_used_for_device_selection(self):
        name = "Synthetic 'quoted' pad; $(not-a-command)"
        runner = FakeRunner(inventory(header=f"Device '{name}':\n"))
        self.assertTrue(adapter(runner, device_id=0, device_name=name).read_tapping_enabled())
        self.assertEqual(runner.calls[0][0], ("/usr/bin/xinput", "list-props", "0"))

    def test_import_and_default_construction_do_not_probe_or_start_anything(self):
        # Execute the module afresh from already-read source; forbid runtime I/O.
        source = Path(tapping.__file__).read_text()
        namespace: dict[str, Any] = {"__name__": tapping.__name__}
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawn")), \
             mock.patch.object(builtins, "open", side_effect=AssertionError("open")), \
             mock.patch.object(tapping.os, "stat", side_effect=AssertionError("stat")), \
             mock.patch.object(tapping.os, "listdir", side_effect=AssertionError("discovery")):
            # Use the existing module name so dataclasses can resolve annotations.
            exec(compile(source, tapping.__file__, "exec"), namespace)  # noqa: S102 -- Owned source, no driver.
            namespace["X11TappingAdapter"](
                17, device_name="Synthetic pad", lifetime_id="owner-lifetime-1",
            )


class FakePipe(io.BytesIO):
    def fileno(self):
        return id(self)  # Opaque fake descriptor, consumed only by mocked OS calls.


class TimeoutWithoutAddNote(subprocess.TimeoutExpired):
    """Simulate Python 3.10 attribute absence, not a present noncallable API."""

    def __getattribute__(self, name):
        if name == "add_note":
            raise AttributeError("add_note is unavailable on Python 3.10")
        return super().__getattribute__(name)


class FakeProcess:
    def __init__(self, *, returncode=0, wait_failure=None, reap_failure=None):
        self.stdout = FakePipe()
        self.stderr = FakePipe()
        self.pid = 12345
        self.returncode = returncode
        self.wait_failure = wait_failure
        self.reap_failure = reap_failure
        self.waits = []

    def wait(self, *, timeout):
        self.waits.append(timeout)
        if self.wait_failure is not None and len(self.waits) == 1:
            raise self.wait_failure
        if self.reap_failure is not None:
            raise self.reap_failure
        return self.returncode


class FakeSelector:
    def __init__(self):
        self.streams = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def register(self, stream, events, data):
        self.streams[stream] = data

    def unregister(self, stream):
        del self.streams[stream]

    def get_map(self):
        return self.streams

    def select(self, timeout):
        return [(type("Key", (), {"fileobj": stream, "fd": stream.fileno(), "data": name})(), 1)
                for stream, name in self.streams.items()]


class BoundedRunnerTests(unittest.TestCase):
    """Exercise the default runner without spawning even a synthetic subprocess."""

    def run_fake(self, chunks, *, timeout=2.0, limit=32, clock=None, process=None,
                 read_failure=None, kill_failure=None):
        process = process or FakeProcess()
        streams = {process.stdout.fileno(): list(chunks[0]),
                           process.stderr.fileno(): list(chunks[1])}
        self.read_sizes = []

        def read(fd, size):
            self.read_sizes.append(size)
            if read_failure is not None:
                raise read_failure
            data = streams[fd].pop(0) if streams[fd] else b""
            self.assertLessEqual(len(data), size, "invalid fake read")
            return data

        with mock.patch.object(tapping.subprocess, "Popen", return_value=process) as spawn, \
             mock.patch.object(tapping.selectors, "DefaultSelector", side_effect=FakeSelector), \
             mock.patch.object(tapping.os, "set_blocking"), \
             mock.patch.object(tapping.os, "read", side_effect=read), \
             mock.patch.object(tapping.os, "killpg", side_effect=kill_failure) as kill, \
             mock.patch.object(tapping.time, "monotonic", side_effect=clock or (lambda: 0.0)):
            self.spawn, self.kill, self.process = spawn, kill, process
            return tapping._run_xinput(
                ("/usr/bin/xinput", "list-props", "17"),
                timeout=timeout, max_output_bytes=limit,
            )

    def assert_cleaned(self):
        self.kill.assert_called_once_with(self.process.pid, signal.SIGKILL)
        self.assertTrue(self.process.stdout.closed)
        self.assertTrue(self.process.stderr.closed)
        self.assertGreaterEqual(len(self.process.waits), 1)
        self.assertLessEqual(self.process.waits[-1], 1.0)

    def test_pinned_argv_no_shell_detached_group_and_session_environment(self):
        with mock.patch.dict(tapping.os.environ, {"DISPLAY": ":synthetic", "LC_ALL": "other"}):
            result = self.run_fake(([b"ok"], [b"warning"]))
        self.assertEqual((result.stdout, result.stderr, result.returncode), (b"ok", b"warning", 0))
        args, options = self.spawn.call_args
        self.assertEqual(args, (("/usr/bin/xinput", "list-props", "17"),))
        self.assertIs(options["shell"], False)
        self.assertIs(options["start_new_session"], True)
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertEqual(options["stdout"], subprocess.PIPE)
        self.assertEqual(options["stderr"], subprocess.PIPE)
        self.assertEqual(options["env"]["LC_ALL"], "C")
        self.assertEqual(options["env"]["DISPLAY"], ":synthetic")
        self.kill.assert_not_called()
        self.assertTrue(self.process.stdout.closed)
        self.assertTrue(self.process.stderr.closed)
        self.assertLessEqual(self.process.waits[0], 2.0)

    def test_exact_combined_output_limit_is_accepted(self):
        result = self.run_fake(([b"a" * 16], [b"b" * 16]))
        self.assertEqual(len(result.stdout) + len(result.stderr), 32)
        self.kill.assert_not_called()

    def test_either_pipe_and_combined_overflow_kill_group_without_draining(self):
        for chunks in (([b"a" * 33], []), ([], [b"b" * 33]),
                       ([b"a" * 16], [b"b" * 17])):
            with self.subTest(chunks=chunks), self.assertRaises(tapping.OutputLimitExceeded):
                self.run_fake(chunks)
            self.assert_cleaned()
            self.assertLessEqual(sum(self.read_sizes), 66)

    def test_deadline_applies_during_output_and_wait_after_eof(self):
        for clock in ([0.0, 3.0], [0.0, 0.0, 3.0]):
            with self.subTest(clock=clock), self.assertRaises(subprocess.TimeoutExpired):
                self.run_fake(([b"a"], []), clock=clock)
            self.assert_cleaned()
        failure = subprocess.TimeoutExpired("synthetic", 2)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_fake(([], []), process=FakeProcess(wait_failure=failure))
        self.assertIs(caught.exception, failure)
        self.assert_cleaned()
        self.assertEqual(len(self.process.waits), 2)

    def test_io_errors_and_interrupts_kill_and_reap_without_swallowing_error(self):
        for failure in (OSError("read failed"), KeyboardInterrupt()):
            with self.subTest(failure=type(failure)), self.assertRaises(type(failure)) as caught:
                self.run_fake(([], []), read_failure=failure)
            self.assertIs(caught.exception, failure)
            self.assert_cleaned()

    def test_already_exited_group_does_not_mask_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_fake(([], []), clock=[0.0, 3.0], kill_failure=ProcessLookupError())
        self.assert_cleaned()

    def test_cleanup_failure_preserves_primary_error_and_bounded_reap(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_fake(([], []), clock=[0.0, 3.0], kill_failure=PermissionError())
        self.assert_cleaned()
        if hasattr(caught.exception, "add_note"):
            self.assertIn("process-group cleanup failed", caught.exception.__notes__[0])

    def test_missing_add_note_and_failed_kill_preserve_timeout_and_still_reap(self):
        failure = TimeoutWithoutAddNote("synthetic", 2)
        self.assertFalse(hasattr(failure, "add_note"))
        with self.assertRaises(TimeoutWithoutAddNote) as caught:
            self.run_fake(([], []), process=FakeProcess(wait_failure=failure),
                          kill_failure=PermissionError("kill denied"))
        self.assertIs(caught.exception, failure)
        self.assert_cleaned()
        self.assertEqual(self.process.waits, [2.0, 1.0])

    def test_missing_add_note_and_failed_reap_preserve_original_timeout(self):
        for reap_failure in (OSError("reap failed"), subprocess.TimeoutExpired("cleanup", 1)):
            failure = TimeoutWithoutAddNote("synthetic", 2)
            self.assertFalse(hasattr(failure, "add_note"))
            with self.subTest(reap_failure=type(reap_failure)):
                with self.assertRaises(TimeoutWithoutAddNote) as caught:
                    self.run_fake(([], []), process=FakeProcess(
                        wait_failure=failure, reap_failure=reap_failure,
                    ))
                self.assertIs(caught.exception, failure)
                self.assert_cleaned()
                self.assertEqual(self.process.waits, [2.0, 1.0])

    def test_raising_note_callback_never_interrupts_cleanup_or_masks_timeout(self):
        for note_failure in (RuntimeError("annotation failed"), KeyboardInterrupt()):
            for fail_kill in (True, False):
                failure = subprocess.TimeoutExpired("synthetic", 2)
                note = mock.Mock(side_effect=note_failure)
                # create=True also exercises the callback contract on Python 3.10.
                with self.subTest(note_failure=type(note_failure), fail_kill=fail_kill), \
                     mock.patch.object(failure, "add_note", note, create=True):
                    with self.assertRaises(subprocess.TimeoutExpired) as caught:
                        self.run_fake(
                            ([], []), process=FakeProcess(
                                wait_failure=failure,
                                reap_failure=None if fail_kill else OSError("reap failed"),
                            ), kill_failure=PermissionError() if fail_kill else None,
                        )
                    self.assertIs(caught.exception, failure)
                    note.assert_called_once()
                    self.assert_cleaned()
                    self.assertEqual(self.process.waits, [2.0, 1.0])

    def test_raising_note_lookup_never_interrupts_cleanup_or_masks_timeout(self):
        class TimeoutWithBrokenLookup(subprocess.TimeoutExpired):
            def __getattribute__(self, name):
                if name == "add_note":
                    raise RuntimeError("annotation lookup failed")
                return super().__getattribute__(name)

        failure = TimeoutWithBrokenLookup("synthetic", 2)
        with self.assertRaises(TimeoutWithBrokenLookup) as caught:
            self.run_fake(([], []), process=FakeProcess(wait_failure=failure),
                          kill_failure=PermissionError())
        self.assertIs(caught.exception, failure)
        self.assert_cleaned()
        self.assertEqual(self.process.waits, [2.0, 1.0])

    def test_missing_pinned_executable_has_no_lookup_or_fallback(self):
        failure = FileNotFoundError("/usr/bin/xinput")
        with mock.patch.object(tapping.subprocess, "Popen", side_effect=failure) as spawn, \
             self.assertRaises(FileNotFoundError) as caught:
            tapping.X11TappingAdapter(
                17, device_name="Synthetic pad", lifetime_id="owner-lifetime-1",
            ).set_tapping_enabled(True)
        self.assertIs(caught.exception, failure)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0][0], "/usr/bin/xinput")


if __name__ == "__main__":
    unittest.main()
