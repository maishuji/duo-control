"""Runtime reload on synthetic selected definitions only; no installed driver."""

from dataclasses import replace
from threading import Event, Thread
import unittest
from unittest import mock

from integrations.numberpad import configuration as cfg, controlled_driver as driver
from integrations.numberpad.controller import Outcome, Result, State
from integrations.numberpad.dispatcher import MAX_GENERATION
from integrations.numberpad.owned_keys import KeyChange
import test_numberpad_controlled_driver as fixtures


LEVELS = ("0x01", "0x08", "0x10", "0x18")


class ConfigurationReloadTests(unittest.TestCase):
    # Reuse only the synthetic fixture, not its 54 inherited test methods.
    acceptance_artifact = acceptance_transport = None
    setUp = fixtures.ControlledDriverTests.setUp
    runtime = fixtures.ControlledDriverTests.runtime

    def ready(self):
        runtime = self.runtime(enabled=False)
        b, ns, _, _, _ = runtime
        fixtures.listener_dependencies(ns)
        b.resynchronize((-1, -1), current_slot=0)
        return runtime

    def configuration(self, **changes):
        return cfg.DriverConfiguration(**{"model_backlight_levels": LEVELS, **changes})

    def state(self, runtime):
        b, ns, ui, bus, commands = runtime
        arrays = {name: tuple(value) for name, value in ns.items()
                  if isinstance(value, fixtures.SlotArray)}
        return (ns.copy(), arrays, b.configuration, b.configuration_revision,
                b.dispatcher.query(), b.contacts.active_contacts,
                b.contacts.requires_resynchronization, b.contacts.closing,
                b.contacts._intent, b._baseline, b._dirty, b._faulted,
                b.ledger.owned_keys, b.ledger.faulted, b.slot_owned_keys,
                tuple(ui.batches), tuple(bus.events), tuple(commands))

    def refused(self, runtime, configuration=None, *, revision=0,
                error=driver.SliceRefused):
        b = runtime[0]
        before = self.state(runtime)
        with self.assertRaises(error):
            b.apply_configuration(configuration if configuration is not None else self.configuration(),
                                  expected_revision=revision)
        self.assertEqual(self.state(runtime), before)

    def test_initial_properties_and_detached_success(self):
        runtime = self.ready()
        b, ns, ui, bus, commands = runtime
        self.assertEqual(b.configuration_revision, 0)
        self.assertIsNone(b.configuration)
        c = self.configuration(activation_time=0.25, key_repetitions=True)
        self.assertEqual(b.apply_configuration(c, expected_revision=0), 1)
        self.assertEqual(b.configuration_revision, 1)
        self.assertEqual(b.configuration, c)
        self.assertIsNot(b.configuration, c)
        self.assertEqual(ns["activation_time"], 0.25)
        self.assertTrue(ns["key_repetitions"])
        self.assertEqual(ns["press_key_when_is_done_untouch"], 1)
        self.assertIs(type(ns["press_key_when_is_done_untouch"]), int)
        object.__setattr__(c, "activation_time", 99)
        self.assertEqual(b.configuration.activation_time, 0.25)
        self.assertFalse(ui.batches or bus.events or commands)
        with self.assertRaises(AttributeError):
            b.configuration_revision = 8
        with self.assertRaises(AttributeError):
            b.configuration = c

    def test_invalid_and_tampered_snapshots_are_atomic(self):
        class Untrusted(cfg.DriverConfiguration):
            def __post_init__(self):
                pass

            def source_namespace(self):
                raise AssertionError("untrusted mapper called")

        runtime = self.ready()
        for value in (object(), {}, Untrusted(enabled_touchpad_pointer=1)):
            with self.subTest(value=type(value)):
                self.refused(runtime, value, error=cfg.ConfigurationError)
        for name, value in (("enabled_touchpad_pointer", 1), ("activation_time", float("nan")),
                            ("multitouch", 1), ("model_backlight_levels", ["0x08"])):
            c = self.configuration()
            object.__setattr__(c, name, value)
            with self.subTest(field=name):
                self.refused(runtime, c, error=cfg.ConfigurationError)

    def test_tampering_between_validation_and_copy_is_revalidated(self):
        runtime = self.ready()
        c = self.configuration()
        validate = cfg.validate_configuration
        validated, changed = Event(), Event()
        failures = []

        def caller_tamper():
            if not validated.wait(2):
                failures.append("validation barrier timed out")
                return
            object.__setattr__(c, "activation_time", -1)
            changed.set()

        def tamper(value):
            validate(value)
            if value is c:
                validated.set()
                self.assertTrue(changed.wait(2))

        caller = Thread(target=caller_tamper)
        caller.start()
        try:
            with mock.patch.object(driver, "validate_configuration", side_effect=tamper):
                self.refused(runtime, c, error=cfg.ConfigurationError)
        finally:
            validated.set()
            caller.join(2)
        self.assertFalse(caller.is_alive())
        self.assertFalse(failures)

    def test_original_tampering_during_mapping_cannot_change_publication(self):
        runtime = self.ready()
        b, ns, _, _, _ = runtime
        c = self.configuration(activation_time=0.5)
        source_namespace = cfg.DriverConfiguration.source_namespace

        def mapper(detached):
            self.assertIsNot(detached, c)
            object.__setattr__(c, "activation_time", -1)
            return source_namespace(detached)

        with mock.patch.object(cfg.DriverConfiguration, "source_namespace", mapper):
            b.apply_configuration(c, expected_revision=0)
        self.assertEqual(ns["activation_time"], 0.5)
        self.assertEqual(b.configuration.activation_time, 0.5)

    def test_validation_and_mapping_are_outside_lock_and_parser_is_caller_owned(self):
        runtime = self.ready()
        b = runtime[0]
        validate = cfg.validate_configuration
        source_namespace = cfg.DriverConfiguration.source_namespace
        validations, mappings = [], []

        def checked_validate(value):
            self.assertFalse(b._owns_lock())
            validations.append(value)
            return validate(value)

        def checked_mapper(value):
            self.assertFalse(b._owns_lock())
            mappings.append(value)
            return source_namespace(value)

        c = self.configuration()
        with mock.patch.object(driver, "validate_configuration", side_effect=checked_validate), \
                mock.patch.object(cfg.DriverConfiguration, "source_namespace", checked_mapper), \
                mock.patch.object(cfg, "parse_configuration", side_effect=AssertionError("runtime parser")), \
                mock.patch.object(cfg, "read_configuration", side_effect=AssertionError("runtime reader")):
            b.apply_configuration(c, expected_revision=0)
        self.assertGreaterEqual(len(validations), 2)
        self.assertIs(validations[0], c)
        self.assertIsNot(validations[-1], c)
        self.assertEqual(len(mappings), 1)

    def test_mapping_failure_is_atomic(self):
        runtime = self.ready()
        with mock.patch.object(cfg.DriverConfiguration, "source_namespace", side_effect=ValueError("mapping")):
            self.refused(runtime, error=ValueError)

    def test_expected_revision_is_exact_uint64_and_stale_is_atomic(self):
        class IntSubclass(int):
            pass

        runtime = self.ready()
        for revision in (True, False, -1, 1 << 64, 0.0, "0", IntSubclass(0), 1):
            with self.subTest(revision=revision):
                self.refused(runtime, revision=revision)
        b = runtime[0]
        b.apply_configuration(self.configuration(), expected_revision=0)
        b.resynchronize((-1, -1), current_slot=0)
        self.refused(runtime, revision=0)
        self.assertEqual(b.apply_configuration(self.configuration(), expected_revision=1), 2)

    def test_revision_exhaustion_refuses_without_generation_change(self):
        runtime = self.ready()
        b = runtime[0]
        b._configuration_revision = MAX_GENERATION - 1
        self.assertEqual(b.apply_configuration(self.configuration(), expected_revision=MAX_GENERATION - 1),
                         MAX_GENERATION)
        b.resynchronize((-1, -1), current_slot=0)
        self.refused(runtime, revision=MAX_GENERATION)

    def test_generation_exhaustion_is_atomic(self):
        runtime = self.ready()
        b = runtime[0]
        # Keep Controller and Dispatcher coherent at the boundary.
        controller = b.dispatcher._controller
        controller._snapshot = replace(controller.snapshot(), generation=MAX_GENERATION - 1)
        b.dispatcher._snapshot = controller.snapshot()
        b.apply_configuration(self.configuration(), expected_revision=0)
        self.assertEqual(b.dispatcher.query().generation, MAX_GENERATION)
        b.resynchronize((-1, -1), current_slot=0)
        self.refused(runtime, revision=1)

    def test_disabled_memory_and_dispatcher_must_agree(self):
        for enabled in (True, None, 0, 1):
            runtime = self.ready()
            runtime[1]["numlock"] = enabled
            with self.subTest(memory=enabled):
                self.refused(runtime)
        for state in (State.ENABLED,):
            runtime = self.ready()
            b = runtime[0]
            controller = b.dispatcher._controller
            controller._snapshot = replace(controller.snapshot(), state=state)
            b.dispatcher._snapshot = controller.snapshot()
            with self.subTest(dispatcher=state):
                self.refused(runtime)
        self.refused(self.runtime(enabled=True))

    def test_initial_unknown_accepts_preferences_without_inventing_disabled_mode(self):
        runtime = self.ready()
        b = runtime[0]
        controller = b.dispatcher._controller
        controller._snapshot = replace(controller.snapshot(), state=State.UNKNOWN)
        b.dispatcher._snapshot = controller.snapshot()

        self.assertEqual(b.apply_configuration(self.configuration(), expected_revision=0), 1)

        self.assertIs(b.dispatcher.query().state, State.UNKNOWN)
        self.assertTrue(b.contacts.requires_resynchronization)

    def test_active_dirty_unknown_or_closing_contacts_refuse(self):
        for condition in ("active", "dirty", "lost", "pending_up", "closing", "owner_dirty"):
            runtime = self.ready()
            b = runtime[0]
            if condition in ("active", "pending_up"):
                b.resynchronize((41, -1), current_slot=0)
            if condition == "pending_up":
                with b.event(fixtures.event(3, 57, -1)):
                    pass
            elif condition == "dirty":
                with b.event(fixtures.event(3, 53, 50)):
                    pass
            elif condition == "lost":
                b.contacts.invalidate()
            elif condition == "closing":
                b.contacts.close_admission()
            elif condition == "owner_dirty":
                b._dirty = True
            with self.subTest(condition=condition):
                self.refused(runtime)

    def test_owned_downs_and_unhealthy_ledger_refuse_without_release(self):
        for condition in ("down", "faulted", "closing"):
            runtime = self.ready()
            b = runtime[0]
            if condition == "down":
                b.ledger.emit((KeyChange(79, 1),))
            elif condition == "faulted":
                b.ledger._faulted = True
            else:
                b.ledger.close_admission()
            with self.subTest(condition=condition):
                self.refused(runtime)

    def test_lifetime_fault_closing_identity_command_and_auxiliary_gates(self):
        for condition in ("_faulted", "_closing", "_command_active", "_auxiliary_active",
                          "producer_closing", "adapter_closing", "adapter_uncertain", "identity", "profile"):
            runtime = self.ready()
            b, ns, _, _, _ = runtime
            if condition.startswith("_"):
                setattr(b, condition, True)
            elif condition == "producer_closing":
                b._producer_closing.set()
            elif condition == "adapter_closing":
                b.adapter.close()
            elif condition == "adapter_uncertain":
                b.adapter._uncertain = True
            elif condition == "identity":
                ns["_controlled_selection"] = replace(b.selection, lifetime="new")
            else:
                ns["enabled_touchpad_pointer"] = 1
            with self.subTest(condition=condition):
                self.refused(runtime)

    def test_reserved_command_during_callback_refuses_reload(self):
        runtime = self.ready()
        b = runtime[0]
        entered, resume = Event(), Event()
        failures = []

        def callback(result):
            entered.set()
            if not resume.wait(3):
                failures.append("callback timed out")

        self.assertIsNone(b.dispatcher.submit(True, b.dispatcher.instance, 0, callback))
        try:
            self.assertTrue(entered.wait(2))
            self.assertTrue(b.dispatcher.query().busy)
            self.refused(runtime)
        finally:
            resume.set()
            with b.dispatcher._condition:
                self.assertTrue(b.dispatcher._condition.wait_for(lambda: b.dispatcher._job is None, 2))
        self.assertFalse(failures)

    def test_lock_contention_refuses_without_waiting_or_fault(self):
        runtime = self.ready()
        b = runtime[0]
        before = self.state(runtime)
        held, resume, done = Event(), Event(), Event()
        errors = []

        def holder():
            with b._lock:
                held.set()
                resume.wait(3)

        def reload():
            try:
                b.apply_configuration(self.configuration(), expected_revision=0)
            except BaseException as error:
                errors.append(error)
            finally:
                done.set()

        owner = Thread(target=holder)
        caller = Thread(target=reload)
        owner.start()
        try:
            self.assertTrue(held.wait(1))
            caller.start()
            self.assertTrue(done.wait(0.5), "reload queued behind the owner lock")
        finally:
            resume.set()
            owner.join(2)
            if caller.ident is not None:
                caller.join(2)
        self.assertFalse(owner.is_alive() or caller.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], driver.SliceRefused)
        self.assertEqual(self.state(runtime), before)

    def test_reconcile_failure_never_publishes(self):
        runtime = self.ready()
        b = runtime[0]
        for outcome in (Outcome.REFUSED, Outcome.CONFLICT, Outcome.BUSY):
            result = Result(outcome, "test refusal", b.dispatcher.query())
            with mock.patch.object(b.dispatcher, "reconcile_from_trusted_driver", return_value=result):
                self.refused(runtime)
        with mock.patch.object(b.dispatcher, "reconcile_from_trusted_driver", side_effect=RuntimeError("reconcile")):
            self.refused(runtime, error=RuntimeError)

    def test_generation_is_invalidated_before_publication_under_shared_gate(self):
        runtime = self.ready()
        b, ns, _, _, _ = runtime
        before = self.state(runtime)
        reconcile = b.dispatcher.reconcile_from_trusted_driver
        observed = []

        def checked(state, generation):
            self.assertTrue(b._owns_lock())
            self.assertEqual(self.state(runtime), before)
            self.assertIs(state, State.DISABLED)
            result = reconcile(state, generation)
            self.assertEqual(ns, before[0])
            self.assertIsNone(b.configuration)
            self.assertEqual(b.configuration_revision, 0)
            observed.append(result.snapshot.generation)
            return result

        with mock.patch.object(b.dispatcher, "reconcile_from_trusted_driver", side_effect=checked):
            b.apply_configuration(self.configuration(), expected_revision=0)
        self.assertEqual(observed, [1])
        self.assertEqual(b.dispatcher.query().generation, 1)

    def test_dispatcher_submit_cannot_reserve_during_reload(self):
        runtime = self.ready()
        b = runtime[0]
        reconcile = b.dispatcher.reconcile_from_trusted_driver
        results, errors = [], []

        def checked(state, generation):
            def command():
                try:
                    b.dispatcher.submit(True, b.dispatcher.instance, generation, results.append)
                except BaseException as error:
                    errors.append(error)
            thread = Thread(target=command)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive(), "submit waited on the reload gate")
            self.assertEqual(results[0].outcome, Outcome.BUSY)
            self.assertFalse(b.dispatcher.query().busy)
            return reconcile(state, generation)

        with mock.patch.object(b.dispatcher, "reconcile_from_trusted_driver", side_effect=checked):
            b.apply_configuration(self.configuration(), expected_revision=0)
        self.assertFalse(errors)
        self.assertEqual(b.dispatcher.query().generation, 1)

    def test_saved_flags_and_unknown_options_never_publish_or_touch_runtime(self):
        runtime = self.ready()
        b, ns, ui, bus, commands = runtime
        ns.update(is_idled=True, last_event_time=123.5)
        c = cfg.parse_configuration(b"[main]\nenabled=1\nidled=0\nbrightness=0x08\nunknown=42\n",
                                    model_backlight_levels=LEVELS)
        b.apply_configuration(c, expected_revision=0)
        self.assertIs(ns["numlock"], False)
        self.assertIs(ns["is_idled"], True)
        self.assertEqual(ns["last_event_time"], 123.5)
        for name in ("enabled", "idled", "unknown", "main.unknown", "ignored_metadata_names"):
            self.assertNotIn(name, ns)
        self.assertEqual(ns["brightness"], 1)  # Requested index only, no transport ack.
        self.assertFalse(ui.batches or bus.events or commands)

    def test_brightness_table_and_requested_index_are_installed_only_disabled(self):
        for changes, levels, index in (
            ({}, LEVELS, 3),
            ({"last_backlight_level": "0x08"}, LEVELS, 1),
            ({"default_backlight_level": "0x2f"}, LEVELS, None),
            ({"top_left_icon_brightness_func_max_min_only": True}, ("0x01", "0x18"), 1),
            ({"model_backlight_levels": ()}, (), None),
        ):
            runtime = self.ready()
            b, ns, ui, bus, commands = runtime
            values = {"model_backlight_levels": LEVELS, **changes}
            c = cfg.DriverConfiguration(**values)
            b.apply_configuration(c, expected_revision=0)
            self.assertEqual(ns["backlight_levels"], levels)
            self.assertEqual(ns["brightness"], index)
            self.assertEqual(c.requested_brightness_index, index)
            self.assertFalse(ui.batches or bus.events or commands)
            if not levels:
                self.assertTrue(ns["top_left_icon_brightness_func_disabled"])
        runtime = self.ready()
        runtime[1]["numlock"] = True
        self.refused(runtime, self.configuration(model_backlight_levels=()))

    def test_physical_slot_capacity_and_all_arrays_survive_both_preferences(self):
        runtime = self.ready()
        b, ns, _, _, _ = runtime
        arrays = {name: (value, tuple(value)) for name, value in ns.items()
                  if isinstance(value, fixtures.SlotArray)}
        contacts, ledger, uinput = b.contacts, b.ledger, ns["udev"]
        for revision, multitouch in enumerate((False, True, False)):
            b.apply_configuration(self.configuration(multitouch=multitouch), expected_revision=revision)
            self.assertEqual(ns["support_for_maximum_abs_mt_slots"], 2)
            self.assertEqual(b.selection.slot_count, 2)
            self.assertEqual(len(b._slot_keys), 2)
            self.assertIs(b.contacts, contacts)
            self.assertIs(b.ledger, ledger)
            self.assertIs(ns["udev"], uinput)
            for name, (array, values) in arrays.items():
                self.assertIs(ns[name], array)
                self.assertEqual(tuple(array), values)
            b.resynchronize((-1, -1), current_slot=0)

    def test_multitouch_requires_two_real_slots_and_never_fabricates_them(self):
        runtime = self.ready()
        b, ns, _, _, _ = runtime
        # A separate owner lifetime with actual one-slot metadata, not a mutated Selection.
        b.close(1)
        selection = replace(b.selection, slot_count=1)
        ns["_controlled_selection"] = selection
        ns["support_for_maximum_abs_mt_slots"] = 1
        ns["abs_mt_slot_numpad_key"] = fixtures.SlotArray([None])
        b = driver.ControlledDriver(ns, mutation_lock=b._lock, selection=selection,
                                    key_codes=b._codes, syn_report=b._syn,
                                    input_event=fixtures.InputEvent, xinput_runner=b._tapping.runner)
        self.addCleanup(b.close, 1)
        ns["_controlled"] = b
        runtime = (b, *runtime[1:])
        b.resynchronize((-1,), current_slot=0)
        self.refused(runtime, self.configuration(multitouch=True))
        b.apply_configuration(self.configuration(multitouch=False), expected_revision=0)
        self.assertEqual(ns["support_for_maximum_abs_mt_slots"], 1)
        self.assertEqual(len(ns["abs_mt_slot_numpad_key"]), 1)

    def test_reload_cancels_intent_and_requires_explicit_resynchronization(self):
        runtime = self.ready()
        b = runtime[0]
        b.apply_configuration(self.configuration(), expected_revision=0)
        self.assertTrue(b.contacts.requires_resynchronization)
        self.assertIsNone(b.contacts.active_contacts)
        self.assertIsNone(b._baseline)
        self.assertIsNone(b.contacts._intent)
        self.assertFalse(b.capture_intent(True))
        with b.event(fixtures.event(0, 0, 0)) as runnable:
            self.assertFalse(runnable)
        self.assertTrue(b.contacts.requires_resynchronization)
        self.refused(runtime, revision=1)
        b.resynchronize((-1, -1), current_slot=0)
        with b.event(fixtures.event(3, 57, 41)):
            pass
        with b.event(fixtures.event(0, 0, 0)):
            pass
        self.assertTrue(b.capture_intent(True))
        self.assertEqual(b.contacts._intent.generation, 1)

    def test_old_captured_generation_is_refused_even_for_disabled_noop(self):
        runtime = self.ready()
        b = runtime[0]
        old = b.dispatcher.query()
        b.apply_configuration(self.configuration(), expected_revision=0)
        for enabled in (False, True):
            results = []
            result = b.dispatcher.submit(enabled, b.dispatcher.instance, old.generation, results.append)
            self.assertIsNotNone(result)
            self.assertEqual(result.outcome, Outcome.CONFLICT)
            self.assertEqual(results, [result])
        self.assertEqual(b.dispatcher.query().generation, old.generation + 1)


if __name__ == "__main__":
    unittest.main()
