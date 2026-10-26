"""Typed endpoint tests for the selected runtime owner."""

import unittest
from threading import Event

import test_numberpad_controlled_driver as fixtures

from integrations.numberpad.bootstrap import SelectedRuntimeBootstrap
from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.controller import Outcome, State
from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.linux_lifetime import LinuxInputLifetimeMonitor
from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings
from integrations.numberpad.controlled_driver import SliceRefused


class NumberPadEndpointTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime
    selected_layout_runtime = fixtures.ControlledDriverTests.selected_layout_runtime

    def start(self):
        driver, namespace, _, _, _ = self.runtime(enabled=True, trusted_fixture_mode=False)
        layout, _ = self.selected_layout_runtime(driver)
        monitor = LinuxInputLifetimeMonitor(
            (driver.selection.keyboard_device, driver.selection.touchpad_device),
            driver.retire_observations,
        )
        monitor.start = lambda: True
        contact = TypeBContactSnapshot(
            driver.dispatcher.instance, driver.selection.lifetime,
            driver.selection.touchpad_device, (-1, -1), 0, None, 10.0,
        )
        reader = lambda epoch, *, timeout: SourceReadings(
            Reading.ON, Reading.ON, 10.0, conflicting_keys_down=0)
        bootstrap = SelectedRuntimeBootstrap(driver, retire_input=lambda value: None)
        bootstrap.start(
            DriverConfiguration(), contact_provider=lambda *, timeout: contact,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace=namespace,
        )
        return bootstrap, driver

    def test_snapshot_and_request_are_bound_to_admitted_runtime(self):
        bootstrap, driver = self.start()
        endpoint = bootstrap.endpoint
        snapshot = endpoint.snapshot()
        self.assertEqual(snapshot.version, 1)
        self.assertEqual(snapshot.instance, driver.dispatcher.instance)
        self.assertEqual(snapshot.state, State.DISABLED.value)
        completed = Event()
        results = []
        def callback(value):
            results.append(value)
            completed.set()

        result = endpoint.set_enabled(
            False, snapshot.instance, snapshot.generation, callback)
        if result is None:
            self.assertTrue(completed.wait(2))
            result = results[0]
        else:
            self.assertTrue(completed.wait(2))
        self.assertEqual(result.outcome, Outcome.UNCHANGED)
        self.assertEqual(results[0], result)
        self.assertEqual(result.snapshot.state, State.DISABLED)
        bootstrap.lifecycle.begin_retirement()
        self.assertTrue(driver.dispatcher.close(2))
        with self.assertRaisesRegex(SliceRefused, "unavailable"):
            endpoint.snapshot()

    def test_stale_instance_and_generation_are_rejected_without_backend_call(self):
        bootstrap, _driver = self.start()
        endpoint = bootstrap.endpoint
        snapshot = endpoint.snapshot()
        callbacks = []
        result = endpoint.set_enabled(
            True, "retired-instance", snapshot.generation, callbacks.append)
        if result is None:
            self.fail("stale request was unexpectedly admitted")
        self.assertEqual(result.outcome, Outcome.CONFLICT)
        self.assertEqual(callbacks[0], result)
        self.assertFalse(snapshot.busy)
        bootstrap.lifecycle.begin_retirement()


if __name__ == "__main__":
    unittest.main()
