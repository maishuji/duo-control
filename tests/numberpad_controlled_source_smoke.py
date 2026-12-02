"""Optional exact-source acceptance, memory-only dependencies; never full import.

PYTHONPATH=.:tests python3 -B tests/numberpad_controlled_source_smoke.py

Reads only numberpad.py through the existing bounded SHA-256 reader. No config,
.env, live settings, services, devices, local upstream tree or candidate access.
Executes ONLY fifteen selected definitions and an opt-in 24-definition numeric
recognizer derivative after AST structural checks. Both stay in memory, GPL-v2
and NONDEPLOYABLE. Remaining icon/slide/layout inputs still use explicit stand-ins;
only the nine pinned numeric movement/memory lookup helpers are additionally adopted.
"""

import ast
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import mock

from integrations.numberpad import controlled_source, prepare_driver as prep, source_transport
from integrations.numberpad.controller import Controller, Outcome, State, TappingPolicy
from integrations.numberpad.driver_adapter import Mode3DriverAdapter
from test_numberpad_controlled_driver import ControlledDriverTests, Code, event


class SlotArray(list):
    """Enough numpy-like scalar slice assignment for source reset definitions."""

    def __setitem__(self, index, value):
        if isinstance(index, slice) and not isinstance(value, (tuple, list)):
            value = [value] * len(self[index])
        super().__setitem__(index, value)


def dependencies(ns):
    """Memory/fake recognizer dependencies for ONLY the selected listener path."""
    ns.update(
        time=lambda: 100.0, is_idled=False, key_pointer_button_is_touched=False,
        unsupported_abs_mt_slot=False, support_for_maximum_abs_mt_slots=2,
        press_key_when_is_done_untouch=0, multitouch=True,
        is_key_pointer_button=lambda code: False,
        get_touched_key=lambda: None,
        is_pressed_touchpad_top_right_icon=lambda: True,
        get_evdev_key_for_char=lambda name: Code(1, 69),
        takes_numlock_longer_then_set_up_activation_time=lambda: True,
        set_tracking_id=lambda value: None,
        isEventList=lambda value: isinstance(value, list),
        isEvent=lambda value: isinstance(value, Code),
        EV_ABS=SimpleNamespace(ABS_MT_SLOT=Code(3, 47), ABS_MT_POSITION_X=Code(3, 53),
                               ABS_MT_POSITION_Y=Code(3, 54), ABS_MT_TRACKING_ID=Code(3, 57)),
        EV_MSC=SimpleNamespace(MSC_TIMESTAMP=Code(4, 5)),
        EV_KEY=SimpleNamespace(**{name: Code(1, number) for name, number in (
            ("BTN_LEFT", 272), ("BTN_TOOL_FINGER", 325), ("BTN_TOOL_DOUBLETAP", 333),
            ("BTN_TOOL_TRIPLETAP", 334), ("BTN_TOOL_QUADTAP", 335), ("BTN_TOOL_QUINTTAP", 328))}),
    )
    for name in ("abs_mt_slot_x_init_values", "abs_mt_slot_x_values", "abs_mt_slot_x_previous_values",
                 "abs_mt_slot_y_init_values", "abs_mt_slot_y_values", "abs_mt_slot_y_previous_values"):
        ns[name] = SlotArray([0, 0])
    ns["abs_mt_slot_numpad_key"] = SlotArray(ns["abs_mt_slot_numpad_key"])


def recognizer_checks(original, transport):
    from test_numberpad_source_recognizers import memory_dependencies

    artifact = controlled_source.rewrite_recognizers(original)
    tree = ast.parse(artifact.source_bytes)
    expected = {"_send_transport", "enable_transport", "disable_transport",
                *dict(controlled_source.SELECTED_SHAPES), *dict(controlled_source.AUXILIARY_SHAPES),
                *dict(controlled_source.RECOGNIZER_SHAPES),
                *(f"_{name}_transport" for name, _ in controlled_source.AUXILIARY_SHAPES)}
    assert len(tree.body) == 24 and {n.name for n in tree.body} == expected
    assert all(type(n) is ast.FunctionDef and not n.decorator_list for n in tree.body)
    assert not any(isinstance(n, (ast.Import, ast.ImportFrom, ast.ClassDef)) for n in ast.walk(tree))
    assert not artifact.deployable
    harness = ControlledDriverTests()
    try:
        for deferred in (0, 1):
            binding, ns, ui, bus, settings = harness.runtime(
                artifact=artifact, transport_artifact=transport)
            memory_dependencies(binding, ns)
            # Reinstall the pinned helpers AFTER fake resource/memory setup so
            # no lookup/movement/tracking stand-in can satisfy these assertions.
            exec(compile(tree, "<24 exact definitions; fake resources only>", "exec"), ns)
            binding.resynchronize((-1, -1), current_slot=0)
            ns["press_key_when_is_done_untouch"] = deferred
            ns["abs_mt_slot_numpad_key"][0] = None
            before = tuple(ns["abs_mt_slot_x_values"])
            ns["set_tracking_id"](0)
            assert tuple(ns["abs_mt_slot_x_values"]) == before
            ns["abs_mt_slot_numpad_key"][0] = binding._codes[79]
            if not deferred:
                ns["pressed_numpad_key"]()
            ns["abs_mt_slot_x_values"][0] = 150
            ns["is_not_finger_moved_to_another_key"]()
            assert binding.ledger.owned_keys == {80}
            ns["unpressed_numpad_key"]()
            assert not binding.ledger.owned_keys
            assert [batch[0] for batch in ui.batches] == [
                (1, 79, 1), (1, 79, 0), (1, 80, 1), (1, 80, 0)]
            assert not bus.values and not settings

        binding, ns, ui, bus, settings = harness.runtime(
            artifact=artifact, transport_artifact=transport)
        memory_dependencies(binding, ns)
        exec(compile(tree, "<24 exact definitions; fake resources only>", "exec"), ns)
        binding.resynchronize((-1, -1), current_slot=0)
        harness.run_stream(binding, ns, [
            event(3, 57, 0), event(3, 53, 50), event(3, 54, 50), event(0, 0, 0),
            event(1, 325, 1), event(3, 53, 150), event(3, 54, 60),
            event(1, 325, 0), event(3, 57, -1), event(0, 0, 0),
        ])
        assert [batch[0] for batch in ui.batches] == [
            (1, 79, 1), (1, 79, 0), (1, 80, 1), (1, 80, 0)]
        assert not binding.ledger.owned_keys
        assert not binding.observe().ownership_ready and not binding.observe().mode3_profile_ready
        assert not bus.values and not settings
    finally:
        harness.doCleanups()
    print("PASS: 24 exact definitions; real numeric lookup, tracking-zero, rotation and X/Y listener path")
    print(f"recognizers_sha256={artifact.sha256}")


def observation_checks(artifact, transport):
    from test_numberpad_observation_runtime import ObservationRuntimeTests

    harness = ObservationRuntimeTests()
    harness.acceptance_artifact = artifact
    harness.acceptance_transport = transport
    tests = sorted(name for name in dir(harness) if name.startswith("test_"))
    try:
        for name in tests:
            getattr(harness, name)()
    finally:
        harness.doCleanups()
    print(f"PASS: {len(tests)} selected-owner observation/runtime cases with exact-source auxiliaries")


def main():
    original = prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES,
                                 controlled_source.SOURCE_SHA256)
    artifact = controlled_source.rewrite_selected(original)
    transport = source_transport.extract_transport(original)
    tree = ast.parse(artifact.source_bytes)
    expected = {"_send_transport", "enable_transport", "disable_transport",
                *dict(controlled_source.SELECTED_SHAPES), *dict(controlled_source.AUXILIARY_SHAPES),
                *(f"_{name}_transport" for name, _ in controlled_source.AUXILIARY_SHAPES)}
    assert len(tree.body) == 15 and {n.name for n in tree.body if isinstance(n, ast.FunctionDef)} == expected
    assert all(type(n) is ast.FunctionDef and not n.decorator_list for n in tree.body)
    assert not any(isinstance(n, (ast.Import, ast.ImportFrom, ast.ClassDef)) for n in ast.walk(tree))
    assert not artifact.deployable
    assert artifact.selected_original_shapes == (*controlled_source.SELECTED_SHAPES, *controlled_source.AUXILIARY_SHAPES)
    auxiliary_names = {f"_{name}_transport" for name, _ in controlled_source.AUXILIARY_SHAPES}
    assert dict(artifact.auxiliary_transport_shapes) == {
        n.name: prep._shape_sha256(n) for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name in auxiliary_names}
    for function in tree.body:
        if isinstance(function, ast.FunctionDef) and function.name in auxiliary_names:
            assert not any(isinstance(n, ast.Global) for n in ast.walk(function))
            assert not any(isinstance(n, ast.Name) and n.id == "config_set" for n in ast.walk(function))

    # Reuse ONLY the fake dependency builder, not synthetic pin patches or setUp.
    harness = ControlledDriverTests()
    harness.acceptance_artifact = artifact
    harness.acceptance_transport = transport
    try:
        # These same behavioral cases run on independently authored source in the
        # normal suite and on the EXACT rewritten listener here, with no pin mocks.
        failures = []
        regressions = (
            "test_listener_numeric_repetition_down_up_does_not_inject_an_extra_release",
            "test_listener_chord_fingerup_preserves_ownership_until_reverse_order_unpress",
            "test_listener_cross_slot_reset_preserves_surviving_key_and_legitimate_unpress",
            "test_listener_chord_partial_send_retains_actual_slot_and_all_potential_keys",
            "test_listener_lost_slot_or_tracking_skips_legacy_body_before_next_syn",
            "test_interrupted_dispatcher_condition_wait_closes_source_producers_and_retains_recovery",
            "test_close_does_not_wait_for_a_blocked_producer_lock_and_can_finalize_later",
            "test_close_does_not_abort_an_accepted_mode3_transition_mid_transport",
            "test_producer_waiting_before_close_rechecks_admission_after_acquiring_lock",
            "test_cross_slot_shared_chord_ownership_is_refused_before_io",
            "test_reset_all_partial_release_preserves_every_slot_bookkeeping",
            "test_wait_interruption_remains_primary_if_internal_gate_also_raises",
            "test_aux_listener_failed_wake_preserves_idled_and_legacy_state",
            "test_aux_idle_refuses_owned_downs_until_source_release_acknowledges",
            "test_aux_idle_refuses_active_contacts_and_pending_up_until_real_report",
            "test_aux_idle_refuses_dirty_or_lost_contacts_without_fault_or_stale_commit",
            "test_aux_idle_does_not_write_while_key_release_ack_is_pending",
            "test_aux_wake_and_brightness_do_not_require_all_up_or_empty_ledger",
            "test_aux_empty_table_idle_then_listener_event_wakes_with_pre_io_default",
            "test_aux_empty_table_wake_failures_never_retry_or_process_numeric",
            "test_aux_empty_table_wake_rejects_unsafe_indices_without_callbacks",
            "test_aux_successful_helpers_select_then_commit_runtime_only",
            "test_aux_invalid_parameters_refuse_without_io_or_terminal_fault",
            "test_aux_transport_failures_have_no_fallback_or_stale_commit",
            "test_aux_listener_failed_wake_blocks_numeric_at_every_transport_phase",
            "test_aux_real_listener_wakes_before_numeric_and_adopts_brightness_site",
            "test_aux_reserved_command_is_harmless_refusal_and_listener_does_not_continue",
            "test_aux_active_transport_prevents_command_reservation_and_keeps_queries_responsive",
            "test_aux_idle_percentage_boundaries_preserve_the_source_policy",
            "test_aux_running_mode3_command_does_not_queue_auxiliary_io",
            "test_aux_closing_keeps_inflight_ack_and_release_only_recovery",
            "test_aux_command_immediate_callback_runs_unlocked_and_can_use_auxiliary",
        )
        for name in regressions:
            try:
                getattr(harness, name)()
            except Exception as error:
                failures.append(f"{name}: {type(error).__name__}: {error}")
        if failures:
            raise AssertionError("exact rewritten-listener regressions:\n" + "\n".join(failures))
        binding, ns, ui, bus, settings = harness.runtime(
            enabled=False, artifact=artifact, transport_artifact=transport)
        dependencies(ns)
        done, results = Event(), []
        def completed(result):
            results.append(result)
            done.set()
        binding._discard_result = completed

        def stream():
            # current_slot=1 came from the explicit owner snapshot, never a default.
            yield from [event(3, 57, 100), event(0, 0, 0),
                        event(4, 5, 0), event(4, 5, 0), event(3, 57, -1)]
            assert not results
            yield event(0, 0, 0)
            # No lock during iterator advancement: worker can refuse the partial
            # binding while the coherent all-up baseline is still valid.
            assert done.wait(1), "real dispatcher callback did not complete"

        ns["d_t"] = SimpleNamespace(events=stream)
        with mock.patch.object(binding, "submit", wraps=binding.submit) as submit:
            ns["listen_touchpad_events"]()
        assert submit.call_count == 1
        assert submit.call_args.args[:3] == (True, binding.dispatcher.instance, 0)
        assert len(results) == 1 and results[0].outcome is Outcome.REFUSED
        assert results[0].snapshot.state is State.DISABLED
        assert not ui.batches and not bus.values and not settings
        assert binding.contacts.active_contacts is None  # Stream ended, not resync.

        # Actual original single-key branch, rewritten uinput path, original
        # release/reset definitions, all using the same real binding/ledger.
        binding, ns, ui, bus, settings = harness.runtime(
            enabled=True, artifact=artifact, transport_artifact=transport)
        dependencies(ns)
        ns["pressed_numpad_key"]()
        assert binding.ledger.owned_keys == {79}
        ns["unpressed_numpad_key"]()
        assert not binding.ledger.owned_keys
        assert ns["abs_mt_slot_numpad_key"][0] is None
        assert ui.batches[:2] == [((1, 79, 1), (0, 0, 0)), ((1, 79, 0), (0, 0, 0))]
        assert not bus.values and not settings
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ns["pressed_numpad_key"]()
        ui.fail = True
        try:
            ns["set_none_to_all_mt_slots"]()
        except OSError:
            pass
        else:
            raise AssertionError("source reset swallowed failed owned release")
        assert binding.ledger.owned_keys == {79}
        assert ns["abs_mt_slot_numpad_key"][0] is not None

        # Separately exercise the actual source transport and concrete XInput
        # binding through MODE3. Only this test-owned observer claims readiness;
        # the production runtime above has no switch to do so and remains refused.
        binding, ns, ui, bus, settings = harness.runtime(
            enabled=False, artifact=artifact, transport_artifact=transport)
        def complete_test_observer():
            return replace(binding.observe(), ownership_ready=True, mode3_profile_ready=True)
        adapter = Mode3DriverAdapter(replace(binding.hooks(), observe=complete_test_observer),
                                     mutation_lock=binding._lock)
        controller = Controller(adapter, State.DISABLED, tapping_policy=TappingPolicy.DRIVER_MODE3)
        assert controller.set_enabled(True, 0).outcome is Outcome.APPLIED_UNVERIFIED
        assert ns["numlock"] is True and bus.values == [96, 1, 3]
        assert settings[0][1:3] == ("set-prop", "17") and settings[0][-1] == "0"
        assert bus.events.index(("xinput", "set-prop", "0")) < bus.events.index(("open", 1))
        assert controller.set_enabled(False, 2).outcome is Outcome.APPLIED_UNVERIFIED
        assert ns["numlock"] is False and bus.values == [96, 1, 3, 0]
        assert settings[-2][-1] == "1"
        assert bus.events.index(("exit", 4)) < bus.events.index(("xinput", "set-prop", "1"))
    finally:
        harness.doCleanups()
    recognizer_checks(original, transport)
    observation_checks(artifact, transport)
    assert original == prep._read_pinned(prep.DEFAULT_SOURCE, prep.MAX_SOURCE_BYTES,
                                        controlled_source.SOURCE_SHA256)
    print(f"PASS: {len(regressions)} exact rewritten-listener/auxiliary/ownership/shutdown regression groups")
    print("PASS: exact-source AST, listener/gesture/dispatcher refusal, key/release/reset and MODE3 hooks")
    print(f"original_sha256={artifact.provenance.source_sha256}")
    print(f"selected_sha256={artifact.sha256}")
    print("GPL-v2 derivative stays in memory. NOT whole adoption; NOT deployable.")
    print("No full-driver import/execution, settings/services/device operations or hardware validation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
