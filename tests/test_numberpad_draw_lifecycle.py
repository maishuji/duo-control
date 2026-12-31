"""One exact selected driver, fake external resources, no desktop or pad."""
from dataclasses import replace
import unittest
import time
from threading import Event
from unittest.mock import patch

import test_numberpad_bootstrap as bootstrap_fixture
import test_numberpad_controlled_driver as fixture
from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.controlled_driver import ControlledDriver, SliceRefused
from integrations.numberpad.controller import Outcome
from integrations.numberpad.observation_policy import Reading


class DrawingLifecycleTests(unittest.TestCase):
    acceptance_artifact = acceptance_transport = None
    runtime = fixture.ControlledDriverTests.runtime
    selected_layout_runtime = fixture.ControlledDriverTests.selected_layout_runtime
    resources = bootstrap_fixture.SelectedRuntimeBootstrapTests.resources

    def setUp(self):
        fixture.ControlledDriverTests.setUp(self)
        (self.bootstrap, self.driver, self.ns, self.uinput, self.layout, self.monitor,
         self.contacts, self.reader, self.retired) = self.resources()
        self.now = 10.0
        self.driver._clock = lambda: self.now
        self.ns['abs_mt_slot_numpad_key'] = fixture.SlotArray([None, None])

    def start(self, configuration=DriverConfiguration()):
        self.producer = self.bootstrap.start(
            configuration, contact_provider=self.contacts, layout_runtime=self.layout,
            observation_reader=self.reader, lifetime_monitor=self.monitor, namespace={}, interval=60)
        self.assertIs(type(self.driver), ControlledDriver)
        self.draw = self.bootstrap.bind_synthetic_drawing()

    def enter(self):
        return self.draw.start_draw(self.contacts(timeout=1), suppressed=True,
                                    grant=(1, 10_500_000_000))

    def restore(self, token):
        self.now += 0.1
        snapshot = replace(self.contacts(timeout=1), captured_at=self.now)
        self.draw.restore_pointer(token, snapshot, drained=True, restored=True)

    def shutdown(self):
        lifecycle = self.bootstrap.lifecycle
        if not lifecycle.shutdown(timeout=1).complete:
            self.assertTrue(self.producer._quiescent.wait(2))
        self.assertTrue(lifecycle.shutdown(timeout=1).complete)
        self.assertEqual(self.retired, [self.uinput])

    def test_binding_requires_ready_bootstrap_and_is_single_use(self):
        with self.assertRaises(SliceRefused):
            self.bootstrap.bind_synthetic_drawing()
        self.start()
        with self.assertRaises(SliceRefused):
            self.bootstrap.bind_synthetic_drawing()
        with self.assertRaises(SliceRefused):
            self.draw.start_draw(self.contacts(timeout=1), suppressed=True)
        self.shutdown()
        with self.assertRaises(SliceRefused):
            self.enter()

    def test_restored_session_cannot_replay_unexpired_grant(self):
        self.start()
        token = self.enter()
        self.draw.stop_draw(token)
        self.restore(token)
        snapshot = replace(self.contacts(timeout=1), captured_at=self.now)
        with self.assertRaises(SliceRefused):
            self.draw.start_draw(snapshot, suppressed=True, grant=(1, 10_500_000_000))
        token = self.draw.start_draw(snapshot, suppressed=True, grant=(2, 10_500_000_000))
        self.draw.stop_draw(token)
        self.restore(token)
        self.shutdown()

    def test_occupied_startup_cannot_publish_drawing(self):
        snapshot = replace(self.contacts(timeout=1), tracking_ids=(8, -1))
        self.contacts = lambda *, timeout: snapshot
        with self.assertRaises(SliceRefused):
            self.start()
        with self.assertRaises(SliceRefused):
            self.bootstrap.bind_synthetic_drawing()
        self.assertIsNone(self.driver._drawing)

    def test_reload_and_numeric_endpoint_share_draw_lifetime(self):
        self.start()
        endpoint = self.bootstrap.endpoint
        original = endpoint.snapshot()
        reload = self.bootstrap.configuration_reload.reload

        def delayed_read(*args, **kwargs):
            token = self.enter()
            for recovering in (False, True):
                if recovering:
                    self.draw.stop_draw(token)
                current = endpoint.snapshot()
                result = endpoint.set_enabled(True, current.instance, current.generation, lambda _: None)
                self.assertEqual(result.outcome, Outcome.BUSY)
                self.assertFalse(self.driver.observe().input_ready)
            self.restore(token)
            return DriverConfiguration(activation_time=0.25)

        with patch('integrations.numberpad.configuration_reload.read_configuration', delayed_read):
            with self.assertRaisesRegex(SliceRefused, 'stale configuration'):
                reload('synthetic')
        self.assertEqual(self.driver.configuration, DriverConfiguration())
        self.assertTrue(self.driver.observe().input_ready)
        self.assertEqual(endpoint.snapshot().instance, original.instance)
        result = endpoint.set_enabled(True, original.instance, original.generation, lambda _: None)
        self.assertEqual(result.outcome, Outcome.CONFLICT)
        with patch('integrations.numberpad.configuration_reload.read_configuration',
                   return_value=DriverConfiguration(activation_time=0.25)):
            reload('synthetic')
        self.assertEqual(self.driver.configuration.activation_time, 0.25)
        self.shutdown()

    def start_with_numlock(self):
        reader = self.reader
        self.reader = lambda epoch, *, timeout: replace(
            reader(epoch, timeout=timeout), system_numlock=Reading.ON)
        self.start(DriverConfiguration(sys_numlock_enables_numpad=False))
        end = time.monotonic() + 2
        while self.driver.observe().system_numlock is not True:
            self.assertLess(time.monotonic(), end, self.producer.metrics)
            time.sleep(0.005)

    def test_failed_transport_keeps_ownership_and_drawing_blocked(self):
        self.start_with_numlock()
        with patch.object(self.driver.adapter, '_enable_transport', side_effect=OSError):
            with self.assertRaises(OSError):
                self.driver.set_device_enabled(True)
        self.assertTrue(self.driver.adapter.uncertain)
        self.assertFalse(self.driver.observe().ownership_ready)
        with self.assertRaises(SliceRefused):
            self.enter()
        self.shutdown()

    def test_numeric_must_return_to_pointer_before_drawing(self):
        self.start_with_numlock()
        endpoint = self.bootstrap.endpoint

        def request(enabled):
            snapshot = endpoint.snapshot()
            done = Event()
            results = []

            def completed(result):
                results.append(result)
                done.set()

            endpoint.set_enabled(enabled, snapshot.instance, snapshot.generation, completed)
            self.assertTrue(done.wait(2))
            self.assertEqual(results[0].outcome, Outcome.APPLIED_UNVERIFIED, results)
            end = time.monotonic() + 2
            while endpoint.snapshot().busy:
                self.assertLess(time.monotonic(), end)
                time.sleep(0.005)

        request(True)
        with self.assertRaises(SliceRefused):
            self.enter()
        self.assertTrue(self.ns['numlock'])
        request(False)
        token = self.enter()
        self.draw.stop_draw(token)
        self.restore(token)
        self.assertFalse(self.ns['numlock'])
        self.shutdown()

    def test_shutdown_mid_contact_discards_queued_ink_without_pointer_claim(self):
        self.start()
        token = self.enter()
        for fields in ((3, 57, 8), (3, 53, 12), (3, 54, 35), (0, 0, 0)):
            with self.driver.event(fixture.event(*fields)) as legacy:
                self.assertFalse(legacy)
        self.assertTrue(self.bootstrap.lifecycle.begin_retirement())
        with self.assertRaises(SliceRefused):
            self.draw.take_frames(token)
        self.shutdown()
        self.assertTrue(self.draw.recovering)
        self.assertFalse(self.bootstrap.endpoint.admitted)
        self.assertFalse(self.bootstrap.configuration_reload.admitted)
        with self.assertRaises(SliceRefused):
            self.draw.take_frames(token)
        with self.assertRaises(SliceRefused):
            self.restore(token)
