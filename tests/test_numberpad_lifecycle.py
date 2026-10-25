"""Ordered selected-runtime retirement with explicit owned-key recovery."""

from threading import Event
import unittest

import test_numberpad_controlled_driver as fixtures

from integrations.numberpad.lifecycle import LifecycleStatus, SelectedLifecycleOwner


class SelectedLifecycleOwnerTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime
    numeric_runtime = fixtures.ControlledDriverTests.numeric_runtime
    run_stream = fixtures.ControlledDriverTests.run_stream

    def owner(self):
        driver, namespace, uinput, _, _ = self.numeric_runtime()
        retired = []
        owner = SelectedLifecycleOwner(driver, retire_input=lambda value: retired.append(value))
        return owner, driver, namespace, uinput, retired

    def test_shutdown_releases_owned_keys_then_retires_input(self):
        owner, driver, namespace, uinput, retired = self.owner()
        self.run_stream(driver, namespace, [
            fixtures.event(3, 57, 100), fixtures.event(0, 0, 0),
            fixtures.event(1, 325, 1),
        ])
        self.assertEqual(driver.ledger.owned_keys, {79})

        result = owner.shutdown(timeout=1)

        self.assertIs(result.status, LifecycleStatus.COMPLETE)
        self.assertFalse(driver.ledger.owned_keys)
        self.assertEqual(retired, [uinput])
        self.assertEqual(uinput.batches[-1][-2], (1, 79, 0))
        self.assertTrue(owner.shutdown(timeout=0).complete)
        self.assertEqual(retired, [uinput])

    def test_pending_dispatcher_preserves_input_resource_and_owned_keys(self):
        owner, driver, _, uinput, retired = self.owner()
        driver.ledger.emit((fixtures.KeyChange(79, 1),))
        entered, finish = Event(), Event()
        driver.submit(False, driver.dispatcher.instance, 0,
                      lambda result: (entered.set(), finish.wait(2)))
        self.assertTrue(entered.wait(1))
        try:
            result = owner.shutdown(timeout=0)
            self.assertIs(result.status, LifecycleStatus.QUIESCING)
            self.assertEqual(driver.ledger.owned_keys, {79})
            self.assertEqual(retired, [])
            self.assertIs(driver._uinput, uinput)
        finally:
            finish.set()
        with driver.dispatcher._condition:
            self.assertTrue(driver.dispatcher._condition.wait_for(
                lambda: driver.dispatcher._job is None, 2))
        self.assertTrue(owner.shutdown(timeout=1).complete)
        self.assertEqual(retired, [uinput])

    def test_failed_release_requires_explicit_recovery_and_retains_resource(self):
        owner, driver, _, uinput, retired = self.owner()
        driver.ledger.emit((fixtures.KeyChange(79, 1),))
        uinput.fail = True

        result = owner.shutdown(timeout=1)

        self.assertIs(result.status, LifecycleStatus.KEYS_UNRESOLVED)
        self.assertEqual(driver.ledger.owned_keys, {79})
        self.assertEqual(retired, [])
        uinput.fail = False
        self.assertIs(owner.shutdown(timeout=1).status, LifecycleStatus.KEYS_UNRESOLVED)
        self.assertTrue(owner.recover_owned_keys())
        self.assertTrue(owner.shutdown(timeout=1).complete)
        self.assertEqual(retired, [uinput])

    def test_hotplug_signal_only_closes_admission_until_shutdown_progresses(self):
        owner, driver, namespace, _, retired = self.owner()
        self.assertTrue(owner.begin_retirement())
        self.assertFalse(owner.begin_retirement())
        with self.assertRaises(fixtures.SliceRefused):
            namespace["pressed_numpad_key"]()
        self.assertEqual(retired, [])
        self.assertTrue(owner.shutdown(timeout=1).complete)


if __name__ == "__main__":
    unittest.main()
