"""Complete selected-runtime candidate acceptance with synthetic resources."""

import unittest
from unittest import mock

import test_numberpad_bootstrap as bootstrap_fixtures

from integrations.numberpad.configuration import DriverConfiguration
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
