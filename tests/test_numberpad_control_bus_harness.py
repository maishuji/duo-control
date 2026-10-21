"""Private-bus supervisor checks without GI, a bus, hardware, or subprocesses."""

import os
import subprocess
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import numberpad_control_bus_smoke as smoke


class PrivateBusHarnessTests(unittest.TestCase):
    def test_fixture_refuses_missing_marker_empty_bus_and_inherited_bus(self):
        for env in ({}, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/desktop"},
                    {smoke.MARKER: "", "DBUS_SESSION_BUS_ADDRESS": ""},
                    {smoke.MARKER: "unix:path=/desktop", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/desktop"}):
            with self.subTest(env=env):
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaisesRegex(RuntimeError, "fresh private"):
                        smoke.require_private()

    def test_fixture_accepts_only_distinct_nonempty_bus_address(self):
        with mock.patch.dict(os.environ, {smoke.MARKER: "unix:path=/outer", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/private"}, clear=True):
            self.assertEqual(smoke.require_private(), "unix:path=/private")

    def test_draft_schema_has_explicit_instance_generation_and_no_toggle(self):
        interface, = ET.fromstring(smoke.XML).findall("interface")
        self.assertEqual(interface.attrib["name"], smoke.INTERFACE)
        methods = {method.attrib["name"]: method for method in interface.findall("method")}
        self.assertEqual(set(methods), {"GetSnapshot", "SetEnabled"})
        self.assertEqual([arg.attrib["type"] for arg in methods["SetEnabled"].findall("arg") if arg.attrib["direction"] == "in"], ["b", "s", "t"])
        self.assertTrue(smoke.NAME.endswith("ContractTest"))

    def run_main(self, *, failure=None):
        process = mock.Mock()
        process.wait.side_effect = failure
        process.wait.return_value = 0
        with mock.patch.object(smoke.sys, "argv", ["smoke"]):
            with mock.patch.object(smoke.shutil, "which", return_value="/usr/bin/dbus-run-session"):
                with mock.patch.object(smoke.importlib.util, "find_spec", return_value=object()):
                    with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/owner"}):
                        with mock.patch.object(smoke.subprocess, "Popen", return_value=process) as spawn:
                            with mock.patch.object(smoke.supervisor, "cleanup_group") as cleanup:
                                with mock.patch.object(smoke.signal, "signal", return_value=object()) as signals:
                                    if failure is None:
                                        self.assertEqual(smoke.main(), 0)
                                    else:
                                        with self.assertRaises(type(failure)):
                                            smoke.main()
        cleanup.assert_called_once_with(process)
        process.wait.assert_called_once_with(timeout=30)
        self.assertEqual(signals.call_count, 2)
        command = spawn.call_args.args[0]
        self.assertEqual(command[:2], ["dbus-run-session", "--"])
        self.assertEqual(command[-1], "--private")
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])
        self.assertEqual(spawn.call_args.kwargs["env"][smoke.MARKER], "unix:path=/owner")

    def test_supervisor_owns_private_process_group_and_cleans_normal_exit(self):
        self.run_main()

    def test_timeout_still_cleans_owned_process_group(self):
        self.run_main(failure=subprocess.TimeoutExpired("private fixture", 30))

    def test_interrupt_still_cleans_owned_process_group(self):
        self.run_main(failure=KeyboardInterrupt())

    def test_missing_dependencies_never_spawn_or_install_anything(self):
        with mock.patch.object(smoke.sys, "argv", ["smoke"]):
            with mock.patch.object(smoke.shutil, "which", return_value=None):
                with mock.patch.object(smoke.subprocess, "Popen") as spawn:
                    self.assertEqual(smoke.main(), 77)
        spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
