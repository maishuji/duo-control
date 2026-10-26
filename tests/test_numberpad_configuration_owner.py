import tempfile
import unittest
from pathlib import Path

import test_numberpad_controlled_driver as fixtures

from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.configuration_reload import ConfigurationReloadOwner
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.controller import State
from integrations.numberpad.lifecycle import LifecycleStatus
from integrations.numberpad.bootstrap import SelectedRuntimeBootstrap


LEVELS = ("0x01", "0x08", "0x10", "0x18")


class ConfigurationReloadOwnerTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime
    selected_layout_runtime = fixtures.ControlledDriverTests.selected_layout_runtime

    def resources(self):
        driver, namespace, uinput, _, _ = self.runtime(enabled=True, trusted_fixture_mode=False)
        layout, _ = self.selected_layout_runtime(driver)
        from integrations.numberpad.linux_contacts import TypeBContactSnapshot
        from integrations.numberpad.linux_lifetime import LinuxInputLifetimeMonitor
        from integrations.numberpad.observation_policy import Reading
        from integrations.numberpad.observation_producer import SourceReadings

        monitor = LinuxInputLifetimeMonitor(
            (driver.selection.keyboard_device, driver.selection.touchpad_device),
            driver.retire_observations,
        )
        monitor.start = lambda: True
        snapshot = TypeBContactSnapshot(
            driver.dispatcher.instance, driver.selection.lifetime,
            driver.selection.touchpad_device, (-1, -1), 0, None, 10.0,
        )
        reader = lambda epoch, *, timeout: SourceReadings(
            Reading.OFF, Reading.ON, 10.0, conflicting_keys_down=0)
        bootstrap = SelectedRuntimeBootstrap(driver, retire_input=lambda value: None)
        return bootstrap, driver, namespace, uinput, layout, monitor, lambda *, timeout: snapshot, reader

    def start(self):
        bootstrap, driver, namespace, _, layout, monitor, contacts, reader = self.resources()
        bootstrap.start(
            DriverConfiguration(), contact_provider=contacts, layout_runtime=layout,
            observation_reader=reader, lifetime_monitor=monitor, namespace=namespace,
        )
        return bootstrap, driver

    def test_reload_is_not_admitted_before_complete_bootstrap(self):
        bootstrap, driver, *_ = self.resources()
        with self.assertRaisesRegex(SliceRefused, "not active"):
            bootstrap.configuration_reload.reload("/no/such/file")
        self.assertFalse(bootstrap.configuration_reload.admitted)
        self.assertIsNone(driver.configuration)

    def test_explicit_reload_applies_only_through_admitted_owner(self):
        bootstrap, driver = self.start()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "numberpad.conf"
            path.write_text("[main]\nactivation_time = 0.25\n", encoding="utf-8")
            revision = bootstrap.configuration_reload.reload(
                path, model_backlight_levels=LEVELS)
        self.assertEqual(revision, 2)
        self.assertEqual(driver.configuration.activation_time, 0.25)
        self.assertEqual(driver.dispatcher.query().state, State.DISABLED)

    def test_retirement_rejects_reload_and_never_reads_path(self):
        bootstrap, driver = self.start()
        self.assertTrue(bootstrap.lifecycle.begin_retirement())
        self.assertEqual(bootstrap.lifecycle.result.status, LifecycleStatus.QUIESCING)
        with self.assertRaisesRegex(SliceRefused, "not active"):
            bootstrap.configuration_reload.reload("/path/must/not/be/read")
        self.assertEqual(driver.configuration_revision, 1)

    def test_owner_has_no_implicit_persistence_or_watcher(self):
        bootstrap, _ = self.start()
        owner = bootstrap.configuration_reload
        self.assertFalse(hasattr(owner, "save"))
        self.assertFalse(hasattr(owner, "watch"))
        self.assertEqual(owner.binding, (
            owner._driver.dispatcher.instance, owner._driver.selection.lifetime))


if __name__ == "__main__":
    unittest.main()
