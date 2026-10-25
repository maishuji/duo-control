"""Complete selected-runtime bootstrap sequencing with fake external resources."""

import unittest
from unittest import mock

import test_numberpad_controlled_driver as fixtures

from integrations.numberpad.bootstrap import SelectedRuntimeBootstrap
from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.linux_lifetime import LinuxInputLifetimeMonitor
from integrations.numberpad.observation_policy import Reading
from integrations.numberpad.observation_producer import SourceReadings
from integrations.numberpad.observation_poller_gate import OWNER_HOOK_NAME


class SelectedRuntimeBootstrapTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime
    selected_layout_runtime = fixtures.ControlledDriverTests.selected_layout_runtime

    def resources(self, *, tracking=(-1, -1)):
        driver, namespace, uinput, _, _ = self.runtime(
            enabled=True, trusted_fixture_mode=False)
        layout, _ = self.selected_layout_runtime(driver)
        monitor = LinuxInputLifetimeMonitor(
            (driver.selection.keyboard_device, driver.selection.touchpad_device),
            driver.retire_observations,
        )
        monitor.start = lambda: True
        snapshot = TypeBContactSnapshot(
            driver.dispatcher.instance, driver.selection.lifetime,
            driver.selection.touchpad_device, tracking, 0, None, 10.0,
        )
        contact_provider = lambda *, timeout: snapshot
        readings = SourceReadings(Reading.OFF, Reading.ON, 10.0, conflicting_keys_down=0)
        observation_reader = lambda epoch, *, timeout: readings
        retired = []
        bootstrap = SelectedRuntimeBootstrap(
            driver, retire_input=lambda value: retired.append(value))
        return (bootstrap, driver, namespace, uinput, layout, monitor,
                contact_provider, observation_reader, retired)

    def test_complete_bootstrap_publishes_derived_readiness_after_all_stages(self):
        (bootstrap, driver, namespace, _, layout, monitor,
         contact_provider, observation_reader, retired) = self.resources()
        source_namespace = {}

        producer = bootstrap.start(
            DriverConfiguration(), contact_provider=contact_provider,
            layout_runtime=layout, observation_reader=observation_reader,
            lifetime_monitor=monitor, namespace=source_namespace,
        )

        self.assertTrue(bootstrap.ready)
        self.assertTrue(producer.started)
        self.assertIn(OWNER_HOOK_NAME, source_namespace)
        observation = driver.observe()
        self.assertTrue(observation.ownership_ready)
        self.assertTrue(observation.mode3_profile_ready)
        self.assertTrue(observation.input_ready)
        self.assertFalse(namespace["numlock"])
        self.assertEqual(retired, [])

        self.assertTrue(bootstrap.lifecycle.begin_retirement())
        self.assertFalse(driver.observe().ownership_ready)
        first = bootstrap.lifecycle.shutdown(timeout=1)
        if not first.complete:
            self.assertTrue(producer._quiescent.wait(2))
        self.assertTrue(bootstrap.lifecycle.shutdown(timeout=1).complete)

    def test_each_post_mode_bootstrap_failure_retires_input_and_blocks_restart(self):
        for stage in ("layout", "observations", "producer"):
            with self.subTest(stage=stage):
                (bootstrap, driver, _, uinput, layout, monitor,
                 contact_provider, observation_reader, retired) = self.resources()
                if stage == "layout":
                    patch = mock.patch.object(
                        driver, "bind_layout_runtime",
                        side_effect=fixtures.SliceRefused("layout failure"))
                elif stage == "observations":
                    patch = mock.patch.object(
                        driver, "bind_observations",
                        side_effect=fixtures.SliceRefused("observation failure"))
                else:
                    patch = mock.patch.object(driver, "start_observations", return_value=False)
                with patch, self.assertRaises(fixtures.SliceRefused):
                    bootstrap.start(
                        DriverConfiguration(), contact_provider=contact_provider,
                        layout_runtime=layout, observation_reader=observation_reader,
                        lifetime_monitor=monitor, namespace={},
                    )
                self.assertFalse(bootstrap.ready)
                self.assertEqual(retired, [uinput])
                with self.assertRaises(fixtures.SliceRefused):
                    bootstrap.start(
                        DriverConfiguration(), contact_provider=contact_provider,
                        layout_runtime=layout, observation_reader=observation_reader,
                        lifetime_monitor=monitor, namespace={},
                    )

    def test_replacement_uses_a_new_driver_and_bootstrap_identity(self):
        first = self.resources()
        bootstrap, driver, _, _, layout, monitor, contacts, reader, retired = first
        producer = bootstrap.start(
            DriverConfiguration(), contact_provider=contacts,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace={},
        )
        self.assertTrue(bootstrap.ready)
        self.assertTrue(bootstrap.lifecycle.begin_retirement())
        result = bootstrap.lifecycle.shutdown(timeout=1)
        if not result.complete:
            self.assertTrue(producer._quiescent.wait(2))
            self.assertTrue(bootstrap.lifecycle.shutdown(timeout=1).complete)
        replacement = self.resources()
        replacement_bootstrap, replacement_driver, _, _, replacement_layout, replacement_monitor, replacement_contacts, replacement_reader, _ = replacement
        replacement_producer = replacement_bootstrap.start(
            DriverConfiguration(), contact_provider=replacement_contacts,
            layout_runtime=replacement_layout, observation_reader=replacement_reader,
            lifetime_monitor=replacement_monitor, namespace={},
        )
        self.assertTrue(replacement_bootstrap.ready)
        self.assertNotEqual(driver.dispatcher.instance, replacement_driver.dispatcher.instance)
        replacement_bootstrap.lifecycle.begin_retirement()
        replacement_result = replacement_bootstrap.lifecycle.shutdown(timeout=1)
        if not replacement_result.complete:
            self.assertTrue(replacement_producer._quiescent.wait(2))
            self.assertTrue(replacement_bootstrap.lifecycle.shutdown(timeout=1).complete)

    def test_active_startup_snapshot_fails_closed_and_retires_input(self):
        (bootstrap, driver, _, uinput, layout, monitor,
         contact_provider, observation_reader, retired) = self.resources(tracking=(7, -1))

        with self.assertRaisesRegex(fixtures.SliceRefused, "all-up"):
            bootstrap.start(
                DriverConfiguration(), contact_provider=contact_provider,
                layout_runtime=layout, observation_reader=observation_reader,
                lifetime_monitor=monitor, namespace={},
            )

        self.assertFalse(bootstrap.ready)
        self.assertFalse(driver.observe().ownership_ready)
        self.assertEqual(retired, [uinput])
        with self.assertRaises(fixtures.SliceRefused):
            bootstrap.start(
                DriverConfiguration(), contact_provider=contact_provider,
                layout_runtime=layout, observation_reader=observation_reader,
                lifetime_monitor=monitor, namespace={},
            )


if __name__ == "__main__":
    unittest.main()
