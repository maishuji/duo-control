"""Complete selected-runtime candidate acceptance with synthetic resources."""

import unittest
from types import SimpleNamespace
from unittest import mock

import test_numberpad_bootstrap as bootstrap_fixtures

from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.controlled_driver import SliceRefused
from integrations.numberpad.isolated_candidate import IsolatedRuntimeCandidate


class IsolatedRuntimeCandidateTests(bootstrap_fixtures.SelectedRuntimeBootstrapTests):
    def test_nominal_candidate_runs_endpoint_and_ordered_shutdown(self):
        (bootstrap, driver, namespace, _, layout, monitor,
         contacts, reader, retired) = self.resources()
        candidate = IsolatedRuntimeCandidate(bootstrap)
        producer = candidate.start(
            DriverConfiguration(), contact_provider=contacts,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace=namespace,
        )
        self.assertTrue(candidate.ready)
        self.assertIs(candidate.producer, producer)
        snapshot = candidate.endpoint.snapshot()
        self.assertEqual(snapshot.state, "Disabled")
        self.assertEqual(snapshot.instance, driver.dispatcher.instance)
        result = candidate.shutdown(timeout=1)
        self.assertTrue(result.complete, result)
        self.assertFalse(candidate.ready)
        self.assertEqual(retired, [driver._uinput])

    def test_candidate_executes_selected_gesture_path_without_legacy_writer(self):
        (bootstrap, _driver, namespace, uinput, layout, monitor,
         contacts, reader, _) = self.resources()
        bootstrap_fixtures.fixtures.listener_dependencies(namespace)
        candidate = IsolatedRuntimeCandidate(bootstrap)
        candidate.start(
            DriverConfiguration(), contact_provider=contacts,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace=namespace,
        )
        events = [
            bootstrap_fixtures.fixtures.event(3, 57, 101),
            bootstrap_fixtures.fixtures.event(0, 0, 0),
            bootstrap_fixtures.fixtures.event(1, 325, 1),
            bootstrap_fixtures.fixtures.event(0, 0, 0),
            bootstrap_fixtures.fixtures.event(3, 57, -1),
            bootstrap_fixtures.fixtures.event(0, 0, 0),
        ]
        namespace["d_t"] = SimpleNamespace(events=lambda: iter(events))
        with self.assertRaises(SliceRefused):
            namespace["listen_touchpad_events"]()
        self.assertTrue(candidate.ready)
        self.assertEqual(uinput.batches, [((0, 0, 0),)])
        self.assertTrue(candidate.shutdown(timeout=1).complete)

    def test_stream_loss_requires_complete_drain_before_snapshot_recovery(self):
        (bootstrap, _, _, _, layout, monitor,
         contacts, reader, _) = self.resources()
        candidate = IsolatedRuntimeCandidate(bootstrap)
        candidate.start(
            DriverConfiguration(), contact_provider=contacts,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace={},
        )
        provider_calls = []

        def provider(*, timeout):
            provider_calls.append(timeout)
            return contacts(timeout=timeout)

        with self.assertRaisesRegex(SliceRefused, "completely drained"):
            candidate.recover_after_stream_loss(lambda *, timeout: False, provider)
        self.assertEqual(provider_calls, [])
        snapshot = candidate.recover_after_stream_loss(
            lambda *, timeout: True, provider)
        self.assertEqual(snapshot.tracking_ids, (-1, -1))
        self.assertEqual(len(provider_calls), 1)
        self.assertTrue(candidate.shutdown(timeout=1).complete)

    def test_hotplug_retirement_stops_endpoint_admission_before_shutdown(self):
        (bootstrap, _, _, _, layout, monitor,
         contacts, reader, _) = self.resources()
        candidate = IsolatedRuntimeCandidate(bootstrap)
        candidate.start(
            DriverConfiguration(), contact_provider=contacts,
            layout_runtime=layout, observation_reader=reader,
            lifetime_monitor=monitor, namespace={},
        )
        self.assertTrue(candidate.retire_from_hotplug())
        self.assertFalse(candidate.ready)
        with self.assertRaisesRegex(SliceRefused, "unavailable"):
            candidate.endpoint.snapshot()
        self.assertTrue(candidate.shutdown(timeout=1).complete)

    def test_candidate_failure_is_terminal_and_cannot_restart(self):
        (bootstrap, driver, _, _, layout, monitor,
         contacts, reader, retired) = self.resources()
        candidate = IsolatedRuntimeCandidate(bootstrap)
        with mock.patch.object(
                driver, "bind_layout_runtime",
                side_effect=bootstrap_fixtures.fixtures.SliceRefused("candidate layout failure")), \
                self.assertRaises(bootstrap_fixtures.fixtures.SliceRefused):
            candidate.start(
                DriverConfiguration(), contact_provider=contacts,
                layout_runtime=layout, observation_reader=reader,
                lifetime_monitor=monitor, namespace={}, timeout=1,
            )
        self.assertFalse(candidate.ready)
        self.assertEqual(retired, [driver._uinput])
        with self.assertRaises(bootstrap_fixtures.fixtures.SliceRefused):
            candidate.start(
                DriverConfiguration(), contact_provider=contacts,
                layout_runtime=layout, observation_reader=reader,
                lifetime_monitor=monitor, namespace={}, timeout=1,
            )


if __name__ == "__main__":
    unittest.main()
