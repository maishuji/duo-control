"""Independent synthetic originals; default tests never read installed source."""

import ast
from dataclasses import replace
import hashlib
import math
from threading import Event, RLock, Thread
from types import SimpleNamespace
import unittest
from unittest import mock

from integrations.numberpad import controlled_source as source
from integrations.numberpad.controlled_driver import ControlledDriver, Selection, SliceRefused
from integrations.numberpad.configuration import DriverConfiguration
from integrations.numberpad.layout_profile import GX650RX_GX551_PROFILE
from integrations.numberpad.layout_runtime import SelectedLayoutRuntime
from integrations.numberpad.linux_contacts import TypeBContactSnapshot
from integrations.numberpad.linux_geometry import AxisRange, TouchpadGeometrySnapshot
from integrations.numberpad import prepare_driver as prep, source_transport as transport
from integrations.numberpad.controller import Controller, Outcome, State, TappingPolicy
from integrations.numberpad.driver_adapter import Mode3DriverAdapter
from integrations.numberpad.source_identity import DeviceIdentity
from integrations.numberpad.owned_keys import KeyChange, OwnedKeysError
from integrations.numberpad.x11_keymap import X11KeymapSnapshot, X11RuntimeKeymapSnapshot
import numberpad_source_transport_smoke as transport_smoke
from test_numberpad_source_transport import SYNTHETIC as TRANSPORT, fixture_shapes


# Authored for rewriting invariants, not copied from the external driver.
SELECTED = b'''
def reset_mt_slot(index):
    abs_mt_slot_numpad_key[index] = None

def set_none_to_current_mt_slot():
    reset_mt_slot(abs_mt_slot_value)

def set_none_to_all_mt_slots():
    abs_mt_slot_numpad_key[:] = None

def pressed_numpad_key():
    field = abs_mt_slot_numpad_key[abs_mt_slot_value]
    chord = field if isEventList(field) else [field]
    events = []
    for key in chord:
        events.append(InputEvent(key, 1))
        events.append(InputEvent(EV_SYN.SYN_REPORT, 0))
    try:
        if enabled_touchpad_pointer == 1:
            grab_current_slot()
        udev.send_events(events)
        sleep(0.005)
    except OSError as e:
        log.warning("synthetic swallowed press", e)

def unpressed_numpad_key(replaced_by_key=None):
    field = abs_mt_slot_numpad_key[abs_mt_slot_value]
    chord = field if isEventList(field) else [field]
    events = []
    for key in reversed(chord):
        events.append(InputEvent(key, 0))
        events.append(InputEvent(EV_SYN.SYN_REPORT, 0))
    try:
        udev.send_events(events)
    except OSError as e:
        log.warning("synthetic swallowed release", e)
    if replaced_by_key:
        abs_mt_slot_numpad_key[abs_mt_slot_value] = replaced_by_key
    else:
        set_none_to_current_mt_slot()

def listen_touchpad_events():
    global abs_mt_slot_value, unsupported_abs_mt_slot, is_idled, last_event_time
    try:
        for e in d_t.events():
            last_event_time = time()
            if is_idled:
                is_idled = False
                cancel_idle_numpad()
            if e.type.value == 3 and e.code.value == 47:
                abs_mt_slot_value = e.value
            if e.type.value == 3 and e.code.value == 57:
                set_tracking_id(e.value)
            if e.type.value == 1 and e.code.value == 325:
                key = get_evdev_key_for_numpad_layout_key(keys[0][0])
                abs_mt_slot_numpad_key[abs_mt_slot_value] = key
                if e.value == 1:
                    pressed_numpad_key()
                elif e.value == 0:
                    unpressed_numpad_key()
            if e.code.value == 5 and is_pressed_touchpad_top_left_icon() and takes_top_left_icon_touch_longer_then_set_up_activation_time():
                increase_brightness()
                continue
            if e.code.value == 5:
                local_numlock_pressed()
                continue
            if e.code.value == 6:
                local_numlock_pressed(True)
                continue
            if e.code.value == 7:
                local_numlock_pressed()
                continue
            if e.code.value == 8:
                local_numlock_pressed()
                continue
            if e.code.value == 9:
                use_bindings_for_touchpad_left_icon_slide_function()
            if e.code.value == 10:
                pressed_numpad_key()
            if e.code.value == 11:
                unpressed_numpad_key()
            if e.code.value == 12:
                set_none_to_all_mt_slots()
            if e.code.value == 13:
                abs_mt_slot_numpad_key[abs_mt_slot_value] = None
            continue
    except device.EventsDroppedException:
        for e in dev.sync(True):
            pass
'''
# Independently authored policies for the additional source extraction. The wake
# original is already supplied by TRANSPORT; no upstream module is vendored.
AUXILIARY = b'''
def increase_brightness():
    global brightness
    if brightness + 1 >= len(backlight_levels):
        brightness = 0
    else:
        brightness += 1
    config_set(CONFIG_LAST_BRIGHTNESS, backlight_levels[brightness])
    send_value_to_touchpad_via_i2c(backlight_levels[brightness])

def idle_numpad():
    global brightness
    if len(backlight_levels):
        idle_brightness_level_index = int(idle_brightness / (100 / len(backlight_levels)))
        if idle_brightness_level_index > 0:
            send_value_to_touchpad_via_i2c(backlight_levels[idle_brightness_level_index - 1])
        else:
            send_value_to_touchpad_via_i2c("0x00")
    else:
        send_value_to_touchpad_via_i2c("0x00")
    config_set(CONFIG_IDLED, True)
'''
SYNTHETIC = TRANSPORT + AUXILIARY + SELECTED


class Code:
    def __init__(self, event_type, value):
        self.type = SimpleNamespace(value=event_type)
        self.value = value

    def __eq__(self, other):
        return isinstance(other, Code) and (self.type.value, self.value) == (other.type.value, other.value)


class InputEvent:
    def __init__(self, code, value):
        self.code, self.type, self.value = code, code.type, value

    def matches(self, code):
        return self.code == code


def event(event_type, code, value):
    return InputEvent(Code(event_type, code), value)


def record_result(results, done, result):
    results.append(result)
    done.set()


class SlotArray(list):
    """Fake scalar slice assignment used by the actual source reset-all path."""

    def __setitem__(self, index, value):
        if isinstance(index, slice) and not isinstance(value, (tuple, list)):
            value = [value] * len(self[index])
        super().__setitem__(index, value)


def listener_dependencies(ns):
    """Fake memory/pure helpers for numeric events in the real source listener.

    These helpers are NOT source adoption; only the pinned selected definitions
    execute in optional acceptance. Coordinates stay inside one numeric cell.
    """
    ns.update(
        math=SimpleNamespace(floor=math.floor), time=lambda: 100.0,
        is_idled=False, key_pointer_button_is_touched=False,
        unsupported_abs_mt_slot=False, support_for_maximum_abs_mt_slots=2,
        press_key_when_is_done_untouch=0, key_repetitions=True, multitouch=True,
        is_key_pointer_button=lambda code: False,
        get_touched_key=lambda: None,
        is_pressed_touchpad_top_right_icon=lambda: False,
        is_pressed_touchpad_top_left_icon=lambda: False,
        get_evdev_key_for_char=lambda name: Code(1, 69),
        takes_numlock_longer_then_set_up_activation_time=lambda: True,
        set_tracking_id=lambda value: None,
        stop_top_left_right_icon_slide_gestures=lambda: None,
        keys=[["one"]], keys_ignore_offset=[],
        minx_numpad=0, miny_numpad=0, maxx_numpad=100, maxy_numpad=100,
        col_width=100, row_height=100,
        get_evdev_key_for_numpad_layout_key=lambda layout: ns["_layout_key"],
        _layout_key=Code(1, 79), abs_mt_slot_value=0,
        EV_ABS=SimpleNamespace(ABS_MT_SLOT=Code(3, 47), ABS_MT_POSITION_X=Code(3, 53),
                               ABS_MT_POSITION_Y=Code(3, 54), ABS_MT_TRACKING_ID=Code(3, 57)),
        EV_MSC=SimpleNamespace(MSC_TIMESTAMP=Code(4, 5)),
        EV_KEY=SimpleNamespace(**{name: Code(1, number) for name, number in (
            ("BTN_LEFT", 272), ("BTN_TOOL_FINGER", 325), ("BTN_TOOL_DOUBLETAP", 333),
            ("BTN_TOOL_TRIPLETAP", 334), ("BTN_TOOL_QUADTAP", 335), ("BTN_TOOL_QUINTTAP", 328))}),
    )
    for name in ("abs_mt_slot_x_init_values", "abs_mt_slot_x_values", "abs_mt_slot_x_previous_values",
                 "abs_mt_slot_y_init_values", "abs_mt_slot_y_values", "abs_mt_slot_y_previous_values"):
        ns[name] = SlotArray([50, 50])
    ns["abs_mt_slot_numpad_key"] = SlotArray([None, None])


class Uinput:
    def __init__(self):
        self.batches = []
        self.fail = False
        self.started, self.resume = Event(), Event()
        self.block = False

    def send_events(self, events):
        self.batches.append(tuple((e.type.value, e.code.value, e.value) for e in events))
        self.started.set()
        if self.block and not self.resume.wait(2):
            raise AssertionError("test emission barrier timed out")
        if self.fail:
            raise OSError("partial fake uinput write")


class _LayoutGeometry:
    def __init__(self, identity, device):
        self.identity, self.device = identity, device
        self.closed = False

    def __call__(self, *, timeout):
        return TouchpadGeometrySnapshot(
            instance=self.identity[0], lifetime=self.identity[1], device=self.device,
            profile=GX650RX_GX551_PROFILE, x=AxisRange(0, 1000), y=AxisRange(0, 1000),
            min_x=20, max_x=980, min_y=0, max_y=1000, rows=5, columns=4,
            cell_width=240.0, cell_height=200.0, captured_at=1.0,
        )

    def close(self):
        self.closed = True


class _LayoutMonitor:
    def __init__(self, identity, keyboard, display):
        symbols = []
        for index, row in enumerate(GX650RX_GX551_PROFILE.keys):
            for name in row:
                if name is not None and not any(existing == name for existing, _ in symbols):
                    code = 69 if name == "Num_Lock" else 40 + len(symbols)
                    symbols.append((name, ((code + 8, 0),)))
        self.initial = X11RuntimeKeymapSnapshot(
            instance=identity[0], lifetime=identity[1], keyboard=keyboard, display=display,
            generation=1, fingerprint="a" * 64,
            keymap=X11KeymapSnapshot(tuple(symbols), tuple((name, ()) for name in (
                "shift", "lock", "control", "mod1", "mod2", "mod3", "mod4", "mod5"))),
            captured_at=1.0,
        )
        self.result = self.initial
        self.changed: X11RuntimeKeymapSnapshot | None = None
        self.closed = False

    @property
    def current(self):
        return self.result

    def start(self, *, timeout):
        return self.result

    def next_snapshot(self, *, timeout):
        self.result = self.changed if self.changed is not None else self.result
        changed, self.changed = self.changed, None
        return changed

    def close(self):
        self.closed = True


class ControlledDriverTests(unittest.TestCase):
    acceptance_artifact: source.SelectedArtifact | None = None
    acceptance_transport: transport.TransportArtifact | None = None

    def setUp(self):
        shapes = fixture_shapes(SYNTHETIC)
        for target, name, value in (
            (source, "SOURCE_SHA256", hashlib.sha256(SYNTHETIC).hexdigest()),
            (transport, "SOURCE_SHA256", hashlib.sha256(SYNTHETIC).hexdigest()),
            (transport, "ORIGINAL_SHAPES", shapes),
            (prep, "FUNCTION_SHAPES", {n: h for n, h in shapes if n != "deactivate_numpad"}),
            (source, "SELECTED_SHAPES", tuple((n.name, prep._shape_sha256(n))
                for n in ast.parse(SYNTHETIC).body if isinstance(n, ast.FunctionDef)
                and n.name in dict(source.SELECTED_SHAPES))),
            (source, "AUXILIARY_SHAPES", tuple((n.name, prep._shape_sha256(n))
                for n in ast.parse(SYNTHETIC).body if isinstance(n, ast.FunctionDef)
                and n.name in dict(source.AUXILIARY_SHAPES))),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(transport, "_PREPARED_SHAPES", fixture_shapes(prep.transform(SYNTHETIC)))
        patch.start()
        self.addCleanup(patch.stop)

    def runtime(self, *, enabled=True, artifact=None, transport_artifact=None,
                trusted_fixture_mode=True):
        artifact = artifact if artifact is not None else self.acceptance_artifact
        transport_artifact = transport_artifact if transport_artifact is not None else self.acceptance_transport
        artifact = source.rewrite_selected(SYNTHETIC) if artifact is None else artifact
        transport_artifact = transport.extract_transport(SYNTHETIC) if transport_artifact is None else transport_artifact
        ns, bus = transport_smoke.definitions(transport_artifact)
        ns["__builtins__"].update({"OSError": OSError, "range": range,
                                   "reversed": reversed, "max": max, "IndexError": IndexError})
        uinput = Uinput()
        keyboard = DeviceIdentity("/dev/input/event2", "/sys/devices/platform/keyboard",
                                  "Selected keyboard", 3, 0x0B05, 0x1234, 101, 13, 2)
        touchpad = DeviceIdentity("/dev/input/event3", "/sys/devices/platform/touchpad",
                                  "Selected touchpad", 3, 0x04F3, 0x31F7, 102, 13, 3)
        selection = Selection(xinput_id=17, name="Selected touchpad", lifetime="owner-life",
                              slot_count=2, reports_touch=False, numlock_codes=frozenset({69, 77}),
                              keyboard_device=keyboard, touchpad_device=touchpad,
                              xinput_device_node=touchpad.event_path)
        key, syn = Code(1, 79), Code(0, 0)
        commands = []
        tapping = [True]

        def xinput(argv, **bounds):
            import subprocess
            commands.append(argv)
            bus.events.append(("xinput", argv[1], argv[-1]))
            if argv[1] == "set-prop":
                tapping[0] = argv[-1] == "1"
                output = b""
            else:
                output = ("Device 'Selected touchpad':\n\tlibinput Tapping Enabled (9):\t"
                          + str(int(tapping[0])) + "\n").encode()
            return subprocess.CompletedProcess(argv, 0, output, b"")

        ns.update(numlock=enabled, enabled_touchpad_pointer=3, udev=uinput,
                  is_idled=False, idle_brightness=50, last_event_time=0, time=lambda: 100.0,
                  is_pressed_touchpad_top_left_icon=lambda: False,
                  takes_top_left_icon_touch_longer_then_set_up_activation_time=lambda: True,
                  abs_mt_slot_value=0, abs_mt_slot_numpad_key=SlotArray([key, None]),
                                    isEventList=lambda value: isinstance(value, list),
                                    isEvent=lambda value: isinstance(value, Code),
                  set_tracking_id=lambda value: None,
                  InputEvent=InputEvent, EV_SYN=SimpleNamespace(SYN_REPORT=syn),
                  _controlled_selection=selection, _controlled_system_numlock=True,
                  _controlled_conflicting_keys_down=0,
                  log=SimpleNamespace(warning=lambda *a: None, info=lambda *a: None,
                                                        debug=lambda *a: None, error=lambda *a: None),
                  grab_current_slot=transport_smoke.Tripwire(),
                  local_numlock_pressed=transport_smoke.Tripwire(),
                  cancel_idle_numpad=transport_smoke.Tripwire(),
                  sleep=transport_smoke.Tripwire())
        arguments = dict(
            mutation_lock=RLock(), selection=selection,
            key_codes={79: key, 80: Code(1, 80), 42: Code(1, 42)}, syn_report=syn,
            input_event=InputEvent, xinput_runner=xinput,
        )
        if trusted_fixture_mode:
            state = State.ENABLED if enabled else State.DISABLED
            def fixture_controller(backend, initial_state, *, tapping_policy):
                self.assertIs(initial_state, State.UNKNOWN)
                return Controller(backend, state, tapping_policy=tapping_policy)
            with mock.patch("integrations.numberpad.controlled_driver.Controller",
                            side_effect=fixture_controller):
                binding = ControlledDriver(ns, **arguments)
        else:
            binding = ControlledDriver(ns, **arguments)
        ns["_controlled"] = binding
        tree = ast.parse(artifact.source_bytes)
        self.assertTrue(all(type(node) is ast.FunctionDef for node in tree.body))
        exec(compile(tree, "<selected definitions only; fake dependencies>", "exec"), ns)
        self.addCleanup(binding.close, 1)
        binding.resynchronize((-1, -1), current_slot=1)
        return binding, ns, uinput, bus, commands

    def run_stream(self, binding, ns, events):
        ns["d_t"] = SimpleNamespace(events=lambda: iter(events))
        ns["listen_touchpad_events"]()

    def numeric_runtime(self):
        binding, ns, ui, bus, settings = self.runtime()
        listener_dependencies(ns)
        binding.resynchronize((-1, -1), current_slot=0)
        return binding, ns, ui, bus, settings

    def selected_layout_runtime(self, binding):
        identity = (binding.dispatcher.instance, binding.selection.lifetime)
        display = ":selected-test"
        monitor = _LayoutMonitor(identity, binding.selection.keyboard_device, display)
        runtime = SelectedLayoutRuntime(
            identity, binding.selection.keyboard_device, binding.selection.touchpad_device,
            GX650RX_GX551_PROFILE, display,
            geometry_provider=_LayoutGeometry(identity, binding.selection.touchpad_device),
            keymap_monitor=monitor,
        )
        return runtime, monitor

    def test_startup_mode_is_unknown_until_acknowledged_disable_establishes_it(self):
        binding, ns, _, bus, commands = self.runtime(
            enabled=True, trusted_fixture_mode=False)
        self.assertIs(binding.dispatcher.query().state, State.UNKNOWN)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        self.assertIs(binding.dispatcher.query().state, State.UNKNOWN)
        binding.resynchronize((-1, -1), current_slot=1)

        result = binding.establish_disabled_startup()

        self.assertIs(result.outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertIs(binding.dispatcher.query().state, State.DISABLED)
        self.assertFalse(ns["numlock"])
        self.assertEqual(bus.values[-1], 0)
        self.assertEqual(commands[-2][1:],
                         ("set-prop", "17", "--type=int", "--format=8",
                          "libinput Tapping Enabled", "1"))
        self.assertEqual(commands[-1][1:], ("list-props", "17"))

    def test_failed_startup_disable_remains_unknown_and_terminally_uncertain(self):
        binding, _, _, bus, _ = self.runtime(
            enabled=True, trusted_fixture_mode=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        bus.failure_at, bus.phase = 1, "write"

        with self.assertRaises(OSError):
            binding.establish_disabled_startup()

        self.assertIs(binding.dispatcher.query().state, State.UNKNOWN)
        self.assertTrue(binding.adapter.uncertain)
        self.assertTrue(binding.contacts.requires_resynchronization)

    def test_layout_binding_requires_disabled_and_authoritative_all_up(self):
        binding, _, _, _, _ = self.runtime(enabled=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        self.assertTrue(
            binding._configuration is not None
            and not binding._command_active
            and not binding.dispatcher.query().busy
            and binding.dispatcher.query().state is State.DISABLED
            and binding._pending is None
            and binding._memory.get("numlock") is False
            and not binding._dirty
            and binding._baseline == 0
            and not binding.contacts.requires_resynchronization
            and binding.contacts.active_contacts == 0
            and not binding.ledger.owned_keys,
            repr((binding.dispatcher.query(), binding._pending, binding._memory.get("numlock"),
                  binding._dirty, binding._baseline, binding.contacts.requires_resynchronization,
                  binding.contacts.active_contacts, binding.ledger.owned_keys)),
        )
        layout, monitor = self.selected_layout_runtime(binding)
        initial = binding.bind_layout_runtime(layout)
        self.assertIs(binding.layout_snapshot, initial)
        self.assertTrue(monitor.current is initial.keymap)
        self.assertFalse(monitor.closed)

        changed_symbols = tuple(
            (name, ((87, 0),) if name == "asterisk" else values)
            for name, values in monitor.current.keymap._symbols
        )
        changed_keymap = replace(monitor.current.keymap, _symbols=changed_symbols)
        monitor.changed = replace(monitor.current, generation=2, fingerprint="b" * 64,
                                   keymap=changed_keymap)
        with binding.event(event(3, 57, 100)):
            pass
        with binding.event(event(0, 0, 0)):
            pass
        with self.assertRaisesRegex(SliceRefused, "all-up"):
            binding.refresh_layout_runtime()
        self.assertIs(binding.layout_snapshot, initial)
        self.assertIs(layout.current, initial)
        self.assertIs(binding.resolve_layout_key("asterisk"), binding._codes[42])

        with binding.event(event(3, 57, -1)):
            pass
        with binding.event(event(0, 0, 0)):
            pass
        published = binding.refresh_layout_runtime()
        if published is None:
            self.fail("staged layout generation was not published")
        self.assertEqual(published.generation, 2)
        self.assertIs(binding.layout_snapshot, published)
        self.assertIs(binding.resolve_layout_key("asterisk"), binding._codes[79])

    def test_published_layout_resolver_returns_only_owned_codes(self):
        binding, _, _, _, _ = self.runtime(enabled=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        layout, _ = self.selected_layout_runtime(binding)
        initial = binding.bind_layout_runtime(layout)

        self.assertIs(binding.resolve_layout_key("asterisk"), binding._codes[42])
        with self.assertRaisesRegex(SliceRefused, "outside owned"):
            binding.resolve_layout_key("Num_Lock")
        with self.assertRaisesRegex(SliceRefused, "outside owned"):
            binding.resolve_layout_key("7")
        with self.assertRaisesRegex(SliceRefused, "stale"):
            binding.resolve_layout_key("asterisk", generation=initial.generation - 1)
        with self.assertRaisesRegex(SliceRefused, "not published"):
            binding.resolve_layout_key("not-a-profile-symbol")

    def test_published_layout_resolver_refuses_after_retirement(self):
        binding, _, _, _, _ = self.runtime(enabled=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        layout, _ = self.selected_layout_runtime(binding)
        binding.bind_layout_runtime(layout)
        binding.close(1)
        with self.assertRaisesRegex(SliceRefused, "unavailable or retired"):
            binding.resolve_layout_key("asterisk")

    def test_driver_close_retires_bound_layout_observer(self):
        binding, _, _, _, _ = self.runtime(enabled=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        layout, monitor = self.selected_layout_runtime(binding)
        binding.bind_layout_runtime(layout)
        self.assertTrue(binding.close(1))
        self.assertTrue(monitor.closed)
        with self.assertRaisesRegex(SliceRefused, "unavailable or retired"):
            _ = binding.layout_snapshot

    def test_owned_key_must_be_acknowledged_up_before_layout_publication(self):
        binding, _, _, _, _ = self.runtime(enabled=False)
        binding.apply_configuration(DriverConfiguration(), expected_revision=0)
        binding.resynchronize((-1, -1), current_slot=1)
        layout, monitor = self.selected_layout_runtime(binding)
        initial = binding.bind_layout_runtime(layout)
        monitor.changed = replace(monitor.current, generation=2, fingerprint="c" * 64)
        binding.ledger.emit((KeyChange(79, 1),))
        with self.assertRaisesRegex(SliceRefused, "acknowledged owned-key release"):
            binding.refresh_layout_runtime()
        self.assertIs(binding.layout_snapshot, initial)
        self.assertEqual(binding.ledger.owned_keys, frozenset({79}))
        binding.ledger.emit((KeyChange(79, 0),))
        published = binding.refresh_layout_runtime()
        if published is None:
            self.fail("staged layout generation was not published")
        self.assertEqual(published.keymap.fingerprint, "c" * 64)
        self.assertFalse(binding.ledger.owned_keys)

    def assert_idle_refused_without_mutation(self, binding, ns, ui, bus):
        before = (ns["brightness"], ns["is_idled"], ns["last_event_time"],
                  tuple(ns["abs_mt_slot_numpad_key"]), tuple(ns["abs_mt_slot_x_values"]),
                  binding.ledger.owned_keys, tuple(ui.batches))
        snapshot = binding.dispatcher.query()
        with self.assertRaises(SliceRefused):
            ns["idle_numpad"]()
        self.assertEqual((ns["brightness"], ns["is_idled"], ns["last_event_time"],
                          tuple(ns["abs_mt_slot_numpad_key"]), tuple(ns["abs_mt_slot_x_values"]),
                          binding.ledger.owned_keys, tuple(ui.batches)), before)
        self.assertFalse(bus.events)
        self.assertFalse(binding._faulted)
        self.assertFalse(binding.adapter.uncertain)
        self.assertEqual(binding.dispatcher.query(), snapshot)

    def test_aux_idle_refuses_owned_downs_until_source_release_acknowledges(self):
        b, ns, ui, bus, _ = self.numeric_runtime()
        self.assertEqual(b.contacts.active_contacts, 0)
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ns["pressed_numpad_key"]()
        self.assertEqual(b.ledger.owned_keys, {79})
        self.assert_idle_refused_without_mutation(b, ns, ui, bus)
        ns["unpressed_numpad_key"]()
        self.assertFalse(b.ledger.owned_keys)
        self.assertEqual(ui.batches[-1], ((1, 79, 0), (0, 0, 0)))
        ns["idle_numpad"]()
        self.assertTrue(ns["is_idled"])
        self.assertEqual(bus.values, [0])
        self.assertFalse(b._faulted)

    def test_aux_idle_refuses_active_contacts_and_pending_up_until_real_report(self):
        b, ns, ui, bus, _ = self.numeric_runtime()
        def events():
            yield from [event(3, 57, 100), event(0, 0, 0)]
            self.assertEqual(b.contacts.active_contacts, 1)
            self.assertFalse(b.ledger.owned_keys)
            self.assert_idle_refused_without_mutation(b, ns, ui, bus)
            yield event(3, 57, -1)
            self.assertIsNone(b.contacts.active_contacts)
            self.assertFalse(b.contacts.requires_resynchronization)
            self.assert_idle_refused_without_mutation(b, ns, ui, bus)
            yield event(0, 0, 0)
            self.assertEqual(b.contacts.active_contacts, 0)
            ns["idle_numpad"]()
            self.assertTrue(ns["is_idled"])
        self.run_stream(b, ns, events())
        self.assertEqual(bus.values, [0])
        self.assertFalse(b._faulted)

    def test_aux_idle_refuses_dirty_or_lost_contacts_without_fault_or_stale_commit(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                b, ns, ui, bus, _ = self.numeric_runtime()
                with b.event(event(3, 47, -1 if lost else 0)):
                    pass
                self.assertIsNone(b.contacts.active_contacts)
                self.assertEqual(b.contacts.requires_resynchronization, lost)
                self.assert_idle_refused_without_mutation(b, ns, ui, bus)
                with b.event(event(0, 0, 0)):
                    pass
                if lost:
                    self.assertIsNone(b.contacts.active_contacts)
                    self.assert_idle_refused_without_mutation(b, ns, ui, bus)
                    b.resynchronize((-1, -1), current_slot=0)
                self.assertEqual(b.contacts.active_contacts, 0)
                ns["idle_numpad"]()
                self.assertEqual(bus.values, [0])
                self.assertTrue(ns["is_idled"])
                self.assertFalse(b._faulted)

    def test_aux_idle_does_not_write_while_key_release_ack_is_pending(self):
        b, ns, ui, bus, _ = self.numeric_runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ns["pressed_numpad_key"]()
        ui.started.clear()
        ui.block = True
        failures = []
        def release():
            try:
                ns["unpressed_numpad_key"]()
            except BaseException as error:
                failures.append(error)
        worker = Thread(target=release)
        worker.start()
        try:
            self.assertTrue(ui.started.wait(1))
            with self.assertRaises(SliceRefused):
                ns["idle_numpad"]()
            self.assertFalse(bus.events)
            self.assertFalse(ns["is_idled"])
            self.assertFalse(b._faulted)
        finally:
            ui.resume.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(failures)
        self.assertFalse(b.ledger.owned_keys)
        ns["idle_numpad"]()
        self.assertEqual(bus.values, [0])
        self.assertTrue(ns["is_idled"])

    def test_aux_wake_and_brightness_do_not_require_all_up_or_empty_ledger(self):
        for contact_state in ("active", "dirty", "lost"):
            with self.subTest(contact_state=contact_state):
                b, ns, _, bus, _ = self.numeric_runtime()
                b.resynchronize((100, -1), current_slot=0)
                ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
                ns["pressed_numpad_key"]()
                if contact_state != "active":
                    with b.event(event(3, 47, -1 if contact_state == "lost" else 0)):
                        pass
                ns.update(backlight_levels=["0x03", "0x07"], brightness=0)
                ns["increase_brightness"]()
                self.assertEqual(ns["brightness"], 1)
                # Owner-supplied legacy idle state: wake must remain available
                # even when the newly guarded idle path could not create it.
                ns["is_idled"] = True
                ns["cancel_idle_numpad"]()
                self.assertFalse(ns["is_idled"])
                self.assertEqual(bus.values, [7, 7])
                self.assertEqual(b.ledger.owned_keys, {79})
                self.assertFalse(b._faulted)
                b.ledger.release_keys(frozenset({79}))

    def test_aux_listener_failed_wake_preserves_idled_and_legacy_state(self):
        b, ns, ui, bus, _ = self.numeric_runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ns["pressed_numpad_key"]()
        ns["is_idled"], ns["last_event_time"] = True, 73
        bus.failure_at, bus.phase = 1, "write"
        before = tuple(ns["abs_mt_slot_numpad_key"])
        with self.assertRaises(OSError):
            self.run_stream(b, ns, [event(1, 325, 0)])
        self.assertTrue(ns["is_idled"], "failed wake must not publish awake")
        self.assertEqual(ns["last_event_time"], 73)
        self.assertEqual(tuple(ns["abs_mt_slot_numpad_key"]), before)
        self.assertEqual(b.ledger.owned_keys, {79})
        self.assertEqual(len(ui.batches), 1)

    def test_aux_empty_table_idle_then_listener_event_wakes_with_pre_io_default(self):
        for levels in ([], ()):
            for index_kind, index in (("missing", None), ("value", None), ("value", 0),
                                      ("value", -1), ("value", 99), ("value", 1 << 200)):
                with self.subTest(levels=levels, index_kind=index_kind, index=index):
                    b, ns, ui, bus, settings = self.numeric_runtime()
                    ns["backlight_levels"] = levels
                    if index_kind == "missing":
                        ns.pop("brightness")
                    else:
                        ns["brightness"] = index
                    step = bus.step
                    def inspect(phase):
                        # Includes context exit: awake is published only AFTER
                        # all phases of the one wake write acknowledge.
                        self.assertIs(ns["is_idled"], bus.attempts == 2)
                        step(phase)
                    bus.step = inspect
                    send = ui.send_events
                    def numeric(events):
                        self.assertFalse(ns["is_idled"])
                        self.assertEqual(bus.values, [0, 1])
                        return send(events)
                    ui.send_events = numeric
                    ns["idle_numpad"]()
                    self.assertTrue(ns["is_idled"])
                    self.assertEqual(bus.values, [0])
                    self.run_stream(b, ns, [event(3, 57, 100), event(0, 0, 0),
                        event(1, 325, 1), event(3, 57, -1), event(1, 325, 0), event(0, 0, 0)])
                    self.assertEqual(bus.values, [0, 1])
                    self.assertEqual(bus.attempts, 2)
                    self.assertFalse(ns["is_idled"])
                    self.assertEqual(len(ui.batches), 2)
                    self.assertFalse(b.ledger.owned_keys)
                    self.assertFalse(b._faulted)
                    self.assertFalse(settings)
                    self.assertEqual("brightness" in ns, index_kind != "missing")
                    if index_kind != "missing":
                        self.assertEqual(ns["brightness"], index)
                    with self.assertRaises(SliceRefused):
                        ns["increase_brightness"]()
                    self.assertEqual(bus.attempts, 2)

    def test_aux_empty_table_wake_failures_never_retry_or_process_numeric(self):
        for phase in ("open", "enter", "encode", "write", "exit"):
            for absent_index in (False, True):
                with self.subTest(phase=phase, absent_index=absent_index):
                    b, ns, ui, bus, _ = self.numeric_runtime()
                    ns["backlight_levels"] = []
                    if absent_index:
                        ns.pop("brightness")
                    ns["idle_numpad"]()
                    ns["last_event_time"] = 73
                    fields = tuple(ns["abs_mt_slot_numpad_key"])
                    coordinates = tuple(ns["abs_mt_slot_x_values"])
                    bus.failure_at, bus.phase = 2, phase
                    with self.assertRaises(OSError) as raised:
                        self.run_stream(b, ns, [event(1, 325, 0)])
                    self.assertIs(raised.exception, bus.error)
                    self.assertEqual(bus.attempts, 2)
                    self.assertEqual(bus.values, [0, 1] if phase in ("write", "exit") else [0])
                    self.assertTrue(ns["is_idled"])
                    self.assertEqual(ns["last_event_time"], 73)
                    self.assertEqual(tuple(ns["abs_mt_slot_numpad_key"]), fields)
                    self.assertEqual(tuple(ns["abs_mt_slot_x_values"]), coordinates)
                    self.assertEqual("brightness" in ns, not absent_index)
                    self.assertFalse(ui.batches)
                    self.assertFalse(b.ledger.owned_keys)
                    self.assertTrue(b._faulted)
                    with self.assertRaises(SliceRefused):
                        ns["pressed_numpad_key"]()
                    self.assertFalse(ui.batches)

    def test_aux_empty_table_wake_rejects_unsafe_indices_without_callbacks(self):
        class IndexProbe:
            calls = 0
            def __index__(self):
                self.calls += 1
                raise AssertionError("index callback must never run")
        class IndexSubclass(int):
            pass
        probe = IndexProbe()
        for levels in ([], ["0x03"]):
            for index in (True, False, 0.0, "0", [], {}, IndexSubclass(0), probe):
                b, ns, _, bus, _ = self.numeric_runtime()
                ns.update(backlight_levels=levels, brightness=index, is_idled=True)
                with self.assertRaises(SliceRefused):
                    ns["cancel_idle_numpad"]()
                self.assertTrue(ns["is_idled"])
                self.assertFalse(bus.events)
                self.assertFalse(b._faulted)
        self.assertEqual(probe.calls, 0)

    def test_aux_successful_helpers_select_then_commit_runtime_only(self):
        b, ns, ui, bus, settings = self.numeric_runtime()
        ns.update(backlight_levels=["0x01", "0x03", "0x07", "0x0f"], brightness=1)
        expected_state = [1, False]
        step = bus.step
        def inspect(phase):
            self.assertEqual([ns["brightness"], ns["is_idled"]], expected_state)
            step(phase)
        bus.step = inspect
        ns["idle_numpad"]()
        self.assertTrue(ns["is_idled"])
        expected_state[:] = [1, True]
        ns["cancel_idle_numpad"]()
        self.assertFalse(ns["is_idled"])
        expected_state[:] = [1, False]
        ns["increase_brightness"]()
        self.assertEqual(ns["brightness"], 2)
        ns["brightness"] = 3
        expected_state[:] = [3, False]
        ns["increase_brightness"]()
        self.assertEqual(ns["brightness"], 0)
        self.assertEqual(bus.values, [3, 3, 7, 1])
        self.assertFalse(ui.batches)
        self.assertFalse(settings)
        self.assertFalse(b.observe().ownership_ready)
        self.assertFalse(b.observe().mode3_profile_ready)
        self.assertEqual(b.dispatcher.query().generation, 0)

    def test_aux_invalid_parameters_refuse_without_io_or_terminal_fault(self):
        cases = [(name, field, value) for name in ("increase_brightness", "cancel_idle_numpad")
                 for field, value in (("brightness", -1), ("brightness", True), ("brightness", 99),
                                      ("brightness", None))]
        cases.append(("increase_brightness", "backlight_levels", []))
        cases += [(name, field, value) for name in ("increase_brightness", "cancel_idle_numpad", "idle_numpad")
                  for field, value in (("backlight_levels", None), ("backlight_levels", "0x03"),
                                       ("backlight_levels", ["bad-byte"]), ("backlight_levels", ["0x100"]),
                                       ("is_idled", 1), ("numlock", False))]
        cases += [("idle_numpad", "idle_brightness", value)
                  for value in (-1, 101, 10 ** 1000, True, "50", float("nan"), float("inf"))]
        for name, field, value in cases:
            with self.subTest(name=name, field=field, value=value):
                b, ns, _, bus, _ = self.numeric_runtime()
                ns[field] = value
                before = ns["brightness"], ns["is_idled"]
                with self.assertRaises(SliceRefused):
                    ns[name]()
                self.assertEqual((ns["brightness"], ns["is_idled"]), before)
                self.assertFalse(bus.events)
                self.assertFalse(b._faulted)
                self.assertFalse(b.adapter.uncertain)

    def test_aux_transport_failures_have_no_fallback_or_stale_commit(self):
        for name in ("increase_brightness", "cancel_idle_numpad", "idle_numpad"):
            for phase in ("open", "enter", "encode", "write", "exit"):
                with self.subTest(name=name, phase=phase):
                    b, ns, ui, bus, _ = self.numeric_runtime()
                    ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
                    # Accepted idle can only have an empty ledger. Wake and
                    # brightness still exercise held-key recovery on failure.
                    owns_key = name != "idle_numpad"
                    if owns_key:
                        ns["pressed_numpad_key"]()
                    ns["is_idled"] = name == "cancel_idle_numpad"
                    before = ns["brightness"], ns["is_idled"]
                    bus.failure_at, bus.phase = 1, phase
                    with self.assertRaises(OSError) as raised:
                        ns[name]()
                    self.assertIs(raised.exception, bus.error)
                    self.assertEqual(bus.attempts, 1)
                    self.assertEqual((ns["brightness"], ns["is_idled"]), before)
                    self.assertEqual(b.ledger.owned_keys, {79} if owns_key else set())
                    self.assertEqual(len(ui.batches), int(owns_key))
                    self.assertTrue(b._faulted)
                    with self.assertRaises(SliceRefused):
                        ns["pressed_numpad_key"]()
                    b.ledger.release_keys(frozenset({79}) if owns_key else frozenset())
                    self.assertFalse(b.ledger.owned_keys)

    def test_aux_listener_failed_wake_blocks_numeric_at_every_transport_phase(self):
        for phase in ("open", "enter", "encode", "write", "exit"):
            b, ns, ui, bus, _ = self.numeric_runtime()
            ns["is_idled"], ns["last_event_time"] = True, 73
            before = tuple(ns["abs_mt_slot_numpad_key"])
            bus.failure_at, bus.phase = 1, phase
            with self.assertRaises(OSError):
                self.run_stream(b, ns, [event(1, 325, 1)])
            self.assertTrue(ns["is_idled"])
            self.assertEqual(ns["last_event_time"], 73)
            self.assertEqual(tuple(ns["abs_mt_slot_numpad_key"]), before)
            self.assertFalse(ui.batches)
            self.assertEqual(bus.attempts, 1)
            self.assertTrue(b._faulted)

    def test_aux_real_listener_wakes_before_numeric_and_adopts_brightness_site(self):
        b, ns, ui, bus, settings = self.numeric_runtime()
        ns.update(is_idled=True, backlight_levels=["0x03", "0x07"], brightness=0)
        send = ui.send_events
        def traced(events):
            self.assertFalse(ns["is_idled"])
            bus.events.append(("numeric",))
            return send(events)
        ui.send_events = traced
        self.run_stream(b, ns, [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1),
                               event(3, 57, -1), event(1, 325, 0), event(0, 0, 0)])
        self.assertLess(bus.events.index(("exit", 1)), bus.events.index(("numeric",)))
        self.assertEqual(bus.values, [3])
        b.resynchronize((-1, -1), current_slot=0)
        ns.update(is_pressed_touchpad_top_left_icon=lambda: True,
                  takes_top_left_icon_touch_longer_then_set_up_activation_time=lambda: True,
                  top_left_icon_brightness_func_disabled=False)
        self.run_stream(b, ns, [event(4, 5, 0)])
        self.assertEqual((ns["brightness"], bus.values), (1, [3, 7]))
        self.assertFalse(settings)

    def test_aux_reserved_command_is_harmless_refusal_and_listener_does_not_continue(self):
        b, ns, ui, bus, _ = self.numeric_runtime()
        entered, finish = Event(), Event()
        def callback(result):
            entered.set()
            finish.wait(2)
        b.submit(False, b.dispatcher.instance, 0, callback)
        self.assertTrue(entered.wait(1))
        ns["is_idled"], ns["last_event_time"] = True, 73
        try:
            generation = b.dispatcher.query().generation
            with self.assertRaises(SliceRefused):
                self.run_stream(b, ns, [event(1, 325, 1)])
            self.assertTrue(ns["is_idled"])
            self.assertEqual(ns["last_event_time"], 73)
            self.assertFalse(b._faulted)
            self.assertFalse(ui.batches)
            self.assertFalse(bus.events)
            self.assertEqual(b.dispatcher.query().generation, generation)
        finally:
            finish.set()
        with b.dispatcher._condition:
            self.assertTrue(b.dispatcher._condition.wait_for(lambda: b.dispatcher._job is None, 1))
        self.assertFalse(bus.events)  # No backlog/retry after the command finishes.
        ns["cancel_idle_numpad"]()
        self.assertFalse(ns["is_idled"])

    def test_aux_active_transport_prevents_command_reservation_and_keeps_queries_responsive(self):
        b, ns, _, bus, _ = self.numeric_runtime()
        started, resume = Event(), Event()
        failures = []
        step = bus.step
        def blocked(phase):
            step(phase)
            if phase == "write":
                started.set()
                if not resume.wait(2):
                    raise AssertionError("fake auxiliary barrier timed out")
        bus.step = blocked
        def auxiliary():
            try:
                ns["idle_numpad"]()
            except BaseException as error:
                failures.append(error)
        worker = Thread(target=auxiliary)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            for submit in (b.submit, b.dispatcher.submit):
                results = []
                def callback(result):
                    self.assertFalse(b._owns_lock())
                    results.append(result)
                result = submit(False, b.dispatcher.instance, 0, callback)
                self.assertIsNotNone(result)
                assert result is not None
                self.assertEqual(result.outcome, Outcome.BUSY)
                self.assertEqual(results, [result])
                self.assertEqual(b.dispatcher.query().generation, 0)
                self.assertFalse(b.dispatcher.query().busy)
        finally:
            resume.set()
            worker.join(2)
        self.assertFalse(failures)
        self.assertTrue(ns["is_idled"])

    def test_aux_idle_percentage_boundaries_preserve_the_source_policy(self):
        for levels, percent, expected in (
            (["0x01", "0x03", "0x07", "0x0f"], 0, 0),
            (["0x01", "0x03", "0x07", "0x0f"], 24.9, 0),
            (["0x01", "0x03", "0x07", "0x0f"], 25, 1),
            (["0x01", "0x03", "0x07", "0x0f"], 100, 15),
            (["0x03"], 99, 0), (["0x03"], 100, 3), ([], 50, 0),
        ):
            with self.subTest(levels=levels, percent=percent):
                _, ns, _, bus, _ = self.numeric_runtime()
                ns.update(backlight_levels=levels, idle_brightness=percent)
                ns["idle_numpad"]()
                self.assertEqual(bus.values, [expected])
                self.assertTrue(ns["is_idled"])
                self.assertEqual(ns["brightness"], 0)

    def test_aux_running_mode3_command_does_not_queue_auxiliary_io(self):
        b, ns, _, bus, _ = self.numeric_runtime()
        started, resume, done = Event(), Event(), Event()
        results = []
        step = bus.step
        def blocked(phase):
            step(phase)
            if phase == "write":
                started.set()
                if not resume.wait(2):
                    raise AssertionError("fake MODE3 barrier timed out")
        bus.step = blocked
        def complete_test_observer():
            return replace(b.observe(), ownership_ready=True, mode3_profile_ready=True)
        with mock.patch.object(b.adapter, "_hooks", replace(b.hooks(), observe=complete_test_observer)):
            b.submit(False, b.dispatcher.instance, 0, lambda result: record_result(results, done, result))
            try:
                self.assertTrue(started.wait(1))
                for name in ("idle_numpad", "cancel_idle_numpad", "increase_brightness"):
                    with self.assertRaises(SliceRefused):
                        ns[name]()
                self.assertEqual(bus.attempts, 1)
                self.assertFalse(b._faulted)
                self.assertTrue(b.dispatcher.query().busy)
            finally:
                resume.set()
            self.assertTrue(done.wait(1))
        self.assertEqual(results[0].outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertEqual(bus.values, [0])
        self.assertFalse(ns["numlock"])
        self.assertFalse(ns["is_idled"])
        self.assertFalse(b._faulted)

    def test_aux_closing_keeps_inflight_ack_and_release_only_recovery(self):
        b, ns, _, bus, _ = self.numeric_runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ns["pressed_numpad_key"]()
        # Imported legacy idle state may still need waking with a held key.
        # The selected idle path itself now refuses to create that situation.
        ns["is_idled"] = True
        started, resume = Event(), Event()
        errors = []
        step = bus.step
        def blocked(phase):
            step(phase)
            if phase == "write":
                started.set()
                if not resume.wait(2):
                    raise AssertionError("fake closing auxiliary barrier timed out")
        bus.step = blocked
        def auxiliary():
            try:
                ns["cancel_idle_numpad"]()
            except BaseException as error:
                errors.append(error)
        worker = Thread(target=auxiliary)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            self.assertFalse(b.close(0))
            for name in ("idle_numpad", "cancel_idle_numpad", "increase_brightness"):
                with self.assertRaises(SliceRefused):
                    ns[name]()
            self.assertEqual(bus.attempts, 1)
            self.assertFalse(b.dispatcher.query().busy)
        finally:
            resume.set()
            worker.join(2)
        self.assertFalse(errors)
        self.assertFalse(ns["is_idled"])  # Reflect the in-flight acknowledged wake.
        self.assertTrue(b.close(1))
        self.assertEqual(b.ledger.owned_keys, {79})
        b.ledger.release_keys(frozenset({79}))
        self.assertFalse(b.slot_owned_keys[0])

    def test_aux_command_immediate_callback_runs_unlocked_and_can_use_auxiliary(self):
        b, ns, _, bus, _ = self.numeric_runtime()
        results = []
        def callback(result):
            self.assertFalse(b._owns_lock())
            ns["idle_numpad"]()
            results.append(result)
        result = b.dispatcher.submit(True, b.dispatcher.instance, 0, callback)
        assert result is not None
        self.assertEqual(result.outcome, Outcome.UNCHANGED)
        self.assertEqual(results, [result])
        self.assertEqual(bus.values, [0])
        self.assertEqual(b.dispatcher.callback_failures, 0)

    def test_listener_numeric_repetition_down_up_does_not_inject_an_extra_release(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        calls = []
        def lookup(layout):
            calls.append(layout)
            return Code(1, 79)  # Same code, distinct object on finger-up.
        ns["get_evdev_key_for_numpad_layout_key"] = lookup
        self.run_stream(b, ns, [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1),
                               event(0, 0, 0), event(3, 57, -1), event(1, 325, 0), event(0, 0, 0)])
        self.assertEqual(calls, ["one", "one"])  # No double evaluation of RHS.
        self.assertEqual(ui.batches, [((1, 79, 1), (0, 0, 0)), ((1, 79, 0), (0, 0, 0))])
        self.assertFalse(b.ledger.owned_keys)
        self.assertFalse(b.slot_owned_keys[0])

    def test_listener_chord_fingerup_preserves_ownership_until_reverse_order_unpress(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        ns["get_evdev_key_for_numpad_layout_key"] = lambda layout: [Code(1, 42), Code(1, 79)]
        self.run_stream(b, ns, [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1),
                               event(0, 0, 0), event(3, 57, -1), event(1, 325, 0), event(0, 0, 0)])
        self.assertEqual(len(ui.batches), 2)
        self.assertEqual([e for batch in ui.batches for e in batch if e[0] == 1],
                         [(1, 42, 1), (1, 79, 1), (1, 79, 0), (1, 42, 0)])
        self.assertFalse(b.ledger.owned_keys)
        self.assertFalse(b.slot_owned_keys[0])

    def test_listener_cross_slot_reset_preserves_surviving_key_and_legitimate_unpress(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        def events():
            yield from [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1), event(0, 0, 0)]
            ns["_layout_key"] = Code(1, 80)
            yield from [event(3, 47, 1), event(3, 57, 101), event(0, 0, 0),
                        event(1, 325, 1), event(0, 0, 0)]
            ns["reset_mt_slot"](1)
            self.assertEqual(b.ledger.owned_keys, {79})
            self.assertEqual(ns["abs_mt_slot_numpad_key"][0], Code(1, 79))
            ns["_layout_key"] = Code(1, 79)
            yield from [event(3, 47, 0), event(3, 57, -1), event(1, 325, 0), event(0, 0, 0)]
        self.run_stream(b, ns, events())
        self.assertFalse(b.ledger.owned_keys)
        self.assertEqual([e for batch in ui.batches for e in batch if e[0] == 1],
                         [(1, 79, 1), (1, 80, 1), (1, 80, 0), (1, 79, 0)])

    def test_listener_chord_partial_send_retains_actual_slot_and_all_potential_keys(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        ns["_layout_key"] = [Code(1, 42), Code(1, 79)]
        original_send = ui.send_events
        def inspect_before_io(events):
            self.assertEqual(b.slot_owned_keys, (frozenset(), frozenset({42, 79})))
            return original_send(events)
        ui.send_events = inspect_before_io
        def events():
            yield from [event(3, 47, 1), event(3, 57, 101), event(0, 0, 0)]
            ui.fail = True
            yield event(1, 325, 1)
        with self.assertRaises(OSError):
            self.run_stream(b, ns, events())
        self.assertEqual(b.ledger.owned_keys, {42, 79})
        self.assertEqual(b.slot_owned_keys, (frozenset(), frozenset({42, 79})))
        self.assertEqual(ns["abs_mt_slot_numpad_key"][1], ns["_layout_key"])
        ui.fail = False
        ui.send_events = original_send
        b.ledger.release_keys(frozenset({79}))  # Recovery leaves other ownership intact.
        self.assertEqual(b.slot_owned_keys[1], {42})

    def test_contact_recovery_acquires_snapshot_outside_lock_and_binds_identity(self):
        b, _, _, _, _ = self.runtime(enabled=False)
        b.contacts.invalidate()
        captured = TypeBContactSnapshot(
            b.dispatcher.instance, b.selection.lifetime, b.selection.touchpad_device,
            (17, -1), 1, None, 10.0,
        )
        calls = []
        def provider(*, timeout):
            self.assertFalse(b._owns_lock())
            calls.append(timeout)
            return captured

        self.assertIs(b.recover_contacts(provider, timeout=0.5), captured)
        self.assertEqual(calls, [0.5])
        self.assertEqual(b.contacts.active_contacts, 1)
        self.assertEqual(b._baseline, 1)

        foreign = replace(captured, lifetime="foreign")
        with self.assertRaisesRegex(SliceRefused, "does not match"):
            b.recover_contacts(lambda **kwargs: foreign)
        self.assertEqual(b.contacts.active_contacts, 1)

    def test_stream_loss_requires_complete_drain_before_contact_recovery(self):
        b, _, _, _, _ = self.runtime(enabled=False)
        b.contacts.invalidate()
        snapshot = TypeBContactSnapshot(
            b.dispatcher.instance, b.selection.lifetime, b.selection.touchpad_device,
            (-1, -1), 0, None, 10.0,
        )
        calls = []
        with self.assertRaisesRegex(SliceRefused, "not completely drained"):
            b.recover_contacts_after_stream_loss(
                lambda **kwargs: calls.append(kwargs) or False,
                lambda **kwargs: snapshot,
            )
        self.assertEqual(calls, [{"timeout": 1.0}])
        self.assertTrue(b.contacts.requires_resynchronization)

        recovered = b.recover_contacts_after_stream_loss(
            lambda **kwargs: True, lambda **kwargs: snapshot, timeout=0.5)
        self.assertIs(recovered, snapshot)
        self.assertFalse(b.contacts.requires_resynchronization)
        self.assertEqual(b.contacts.active_contacts, 0)

    def test_listener_lost_slot_or_tracking_skips_legacy_body_before_next_syn(self):
        for invalid in (event(3, 47, -1), event(3, 47, 2), event(3, 57, -2)):
            with self.subTest(code=invalid.code.value, value=invalid.value):
                b, ns, ui, _, _ = self.numeric_runtime()
                legacy_tracking = []
                ns["set_tracking_id"] = legacy_tracking.append
                def events():
                    yield invalid
                    self.assertIsNone(b.observe().active_contacts)
                    self.assertEqual(ns["abs_mt_slot_value"], 0)
                    self.assertEqual(legacy_tracking, [])
                    ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
                    with self.assertRaises(SliceRefused):
                        ns["pressed_numpad_key"]()
                    self.assertFalse(ui.batches)
                    yield event(1, 325, 1)  # Still lost; no numeric body before SYN.
                    self.assertFalse(ui.batches)
                    yield event(0, 0, 0)  # A report alone cannot restore knowledge.
                    self.assertIsNone(b.observe().active_contacts)
                    b.resynchronize((-1, -1), current_slot=0)
                    yield from [event(3, 57, 99), event(0, 0, 0), event(1, 325, 1)]
                    self.assertEqual(b.ledger.owned_keys, {79})
                self.run_stream(b, ns, events())

    def test_interrupted_dispatcher_condition_wait_closes_source_producers_and_retains_recovery(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        self.run_stream(b, ns, [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1)])
        entered, finish = Event(), Event()
        def callback(result):
            entered.set()
            if not finish.wait(2):
                raise AssertionError("test callback barrier timed out")
        b.submit(False, b.dispatcher.instance, 0, callback)
        self.assertTrue(entered.wait(1))
        interruption = KeyboardInterrupt("interrupted real dispatcher wait")
        try:
            with mock.patch.object(b.dispatcher._condition, "wait_for", side_effect=interruption) as wait:
                with self.assertRaises(KeyboardInterrupt) as raised:
                    b.close(0.1)
            self.assertIs(raised.exception, interruption)
            wait.assert_called_once()
            self.assertTrue(b.adapter.closing)
            self.assertTrue(b.contacts.closing)
            self.assertTrue(b.ledger.closing)
            with self.assertRaises(SliceRefused):
                ns["pressed_numpad_key"]()
            self.assertEqual(b.ledger.owned_keys, {79})
            self.assertTrue(b.dispatcher.query().busy)  # Accepted worker not cancelled.
            b.ledger.release_keys(frozenset({79}))
            self.assertFalse(b.ledger.owned_keys)
        finally:
            finish.set()

    def test_close_timeout_keeps_layout_resource_until_dispatcher_is_quiescent(self):
        b, _, _, _, _ = self.numeric_runtime()
        closed = []
        layout = SimpleNamespace(close=lambda: closed.append("layout"))
        b._layout_runtime = layout
        entered, finish = Event(), Event()
        def callback(result):
            entered.set()
            finish.wait(2)
        b.submit(False, b.dispatcher.instance, 0, callback)
        self.assertTrue(entered.wait(1))
        try:
            self.assertFalse(b.close(0))
            self.assertEqual(closed, [])
            self.assertIs(b._layout_runtime, layout)
        finally:
            finish.set()
        with b.dispatcher._condition:
            self.assertTrue(b.dispatcher._condition.wait_for(lambda: b.dispatcher._job is None, 2))
        self.assertTrue(b.close(1))
        self.assertEqual(closed, ["layout"])
        self.assertIsNone(b._layout_runtime)

    def test_close_does_not_wait_for_a_blocked_producer_lock_and_can_finalize_later(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ui.block = True
        producer_errors, close_results = [], []
        def producer():
            try:
                ns["pressed_numpad_key"]()
            except BaseException as error:
                producer_errors.append(error)
        producer_thread = Thread(target=producer)
        closed = Event()
        def close():
            try:
                close_results.append(b.close(0))
            finally:
                closed.set()
        closer = Thread(target=close)  # Test watchdog, never a production waiter.
        producer_thread.start()
        try:
            self.assertTrue(ui.started.wait(1))
            closer.start()
            self.assertTrue(closed.wait(0.2), "close waited for the hardware mutation lock")
            self.assertEqual(close_results, [False])
            self.assertTrue(b._producer_closing.is_set())
            # Every selected producer entry refuses before waiting for that lock.
            for operation in (ns["pressed_numpad_key"], ns["set_none_to_all_mt_slots"],
                              lambda: b.resynchronize((-1, -1), current_slot=0),
                              lambda: b.replace_keymap(Uinput(), {79: Code(1, 79)})):
                with self.assertRaises(SliceRefused):
                    operation()
            self.assertEqual(b.dispatcher.query().state, State.ENABLED)
        finally:
            ui.resume.set()
            producer_thread.join(2)
            if closer.ident is not None:
                closer.join(2)
        self.assertFalse(producer_thread.is_alive())
        self.assertFalse(producer_errors)
        self.assertTrue(b.close(1))
        self.assertTrue(b.ledger.closing)
        self.assertEqual(b.ledger.owned_keys, {79})
        b.ledger.release_keys(frozenset({79}))
        self.assertFalse(b.slot_owned_keys[0])

    def test_producer_waiting_before_close_rechecks_admission_after_acquiring_lock(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 79)
        ui.block = True
        waiting, waiter_errors, holder_errors = Event(), [], []
        def press(errors):
            try:
                ns["pressed_numpad_key"]()
            except BaseException as error:
                errors.append(error)
        holder = Thread(target=press, args=(holder_errors,))
        waiter = Thread(target=press, args=(waiter_errors,))
        check = b._check_producer_admission
        def observe_entry():
            check()
            from threading import current_thread
            if current_thread() is waiter:
                waiting.set()  # Passed pre-lock admission before close.
        holder.start()
        try:
            self.assertTrue(ui.started.wait(1))
            with mock.patch.object(b, "_check_producer_admission", side_effect=observe_entry):
                waiter.start()
                self.assertTrue(waiting.wait(1))
                self.assertFalse(b.close(0))
                ui.resume.set()
                holder.join(2)
                waiter.join(2)
        finally:
            ui.resume.set()
            holder.join(2)
            if waiter.ident is not None:
                waiter.join(2)
        self.assertFalse(holder_errors)
        self.assertEqual(len(waiter_errors), 1)
        self.assertIsInstance(waiter_errors[0], SliceRefused)
        self.assertEqual(len(ui.batches), 1)
        self.assertTrue(b.close(1))
        b.ledger.release_keys(frozenset({79}))

    def test_close_does_not_abort_an_accepted_mode3_transition_mid_transport(self):
        b, ns, _, bus, settings = self.runtime(enabled=False)
        started, resume, done = Event(), Event(), Event()
        results = []
        original_step = bus.step
        def step(phase):
            original_step(phase)
            if phase == "write" and bus.attempts == 1:
                started.set()
                if not resume.wait(2):
                    raise AssertionError("fake I2C barrier timed out")
        bus.step = step
        def complete_test_observer():
            return replace(b.observe(), ownership_ready=True, mode3_profile_ready=True)
        # Test-only complete ownership evidence. No production readiness switch.
        with mock.patch.object(b.adapter, "_hooks", replace(b.hooks(), observe=complete_test_observer)):
            b.submit(True, b.dispatcher.instance, 0, lambda result: record_result(results, done, result))
            try:
                self.assertTrue(started.wait(1))
                self.assertFalse(b.close(0))
                self.assertTrue(b.dispatcher.query().busy)
            finally:
                resume.set()
            self.assertTrue(done.wait(1))
        self.assertEqual(results[0].outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertEqual(results[0].snapshot.state, State.ENABLED)
        self.assertTrue(ns["numlock"])
        self.assertEqual(bus.values, [96, 1, 3])
        self.assertEqual(settings[0][-1], "0")
        self.assertTrue(b.close(1))
        self.assertTrue(b.adapter.closing)

    def test_cross_slot_shared_chord_ownership_is_refused_before_io(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        ns["_layout_key"] = [Code(1, 42), Code(1, 79)]
        def events():
            yield from [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1), event(0, 0, 0)]
            ns["_layout_key"] = [Code(1, 42), Code(1, 80)]
            yield from [event(3, 47, 1), event(3, 57, 101), event(0, 0, 0), event(1, 325, 1)]
        with self.assertRaises(OwnedKeysError):
            self.run_stream(b, ns, events())
        self.assertEqual(len(ui.batches), 1)
        self.assertEqual(b.ledger.owned_keys, {42, 79})
        self.assertEqual(b.slot_owned_keys, (frozenset({42, 79}), frozenset()))

    def test_reset_all_partial_release_preserves_every_slot_bookkeeping(self):
        b, ns, ui, _, _ = self.numeric_runtime()
        def events():
            yield from [event(3, 57, 100), event(0, 0, 0), event(1, 325, 1), event(0, 0, 0)]
            ns["_layout_key"] = Code(1, 80)
            yield from [event(3, 47, 1), event(3, 57, 101), event(0, 0, 0),
                        event(1, 325, 1), event(0, 0, 0)]
            ui.fail = True
            ns["set_none_to_all_mt_slots"]()
        with self.assertRaises(OSError):
            self.run_stream(b, ns, events())
        self.assertEqual(b.ledger.owned_keys, {79, 80})
        self.assertEqual(b.slot_owned_keys, (frozenset({79}), frozenset({80})))
        self.assertEqual(ns["abs_mt_slot_numpad_key"], [Code(1, 79), Code(1, 80)])

    def test_wait_interruption_remains_primary_if_internal_gate_also_raises(self):
        b, ns, _, _, _ = self.runtime()
        interruption = KeyboardInterrupt("primary wait interruption")
        with mock.patch.object(b.dispatcher._condition, "wait_for", side_effect=interruption), \
                mock.patch.object(b.adapter, "close", side_effect=RuntimeError("secondary gate failure")):
            with self.assertRaises(KeyboardInterrupt) as raised:
                b.close(0)
        self.assertIs(raised.exception, interruption)
        self.assertTrue(b.contacts.closing)
        self.assertTrue(b.ledger.closing)
        with self.assertRaises(SliceRefused):
            ns["pressed_numpad_key"]()
        self.assertTrue(b.close(1))

    def test_real_selected_press_release_and_reset_use_ledger_before_forgetting(self):
        b, ns, ui, _, _ = self.runtime()
        ns["pressed_numpad_key"]()
        self.assertEqual(b.ledger.owned_keys, {79})
        ns["unpressed_numpad_key"]()
        self.assertEqual(b.ledger.owned_keys, set())
        self.assertIsNone(ns["abs_mt_slot_numpad_key"][0])
        self.assertIn((1, 79, 1), ui.batches[0])
        self.assertIn((1, 79, 0), ui.batches[1])

    def test_partial_send_preserves_ledger_and_bookkeeping_and_gates_later_calls(self):
        b, ns, ui, _, _ = self.runtime()
        ns["pressed_numpad_key"]()
        ui.fail = True
        with self.assertRaises(OSError):
            ns["set_none_to_all_mt_slots"]()
        self.assertEqual(b.ledger.owned_keys, {79})
        self.assertIsNotNone(ns["abs_mt_slot_numpad_key"][0])
        with self.assertRaises(SliceRefused):
            ns["pressed_numpad_key"]()

    def test_all_four_source_gesture_sites_capture_once_after_actual_all_up(self):
        for code in (5, 6, 7, 8):
            with self.subTest(code=code):
                b, ns, _, _, _ = self.runtime(enabled=False)
                submissions = []
                with mock.patch.object(b.dispatcher, "submit", side_effect=lambda *args: submissions.append(args)):
                    def events():
                        yield from [event(3, 57, 123), event(0, 0, 0),
                                    event(4, code, 0), event(4, code, 0)]
                        # Clearing legacy fields is not an authoritative all-up.
                        ns["set_none_to_all_mt_slots"]()
                        self.assertEqual(submissions, [])
                        self.assertEqual(b.contacts.active_contacts, None)  # dirty MSC frame
                        yield event(3, 57, -1)
                        self.assertEqual(submissions, [])
                        yield from [event(0, 0, 0), event(0, 0, 0)]
                    ns["d_t"] = SimpleNamespace(events=events)
                    ns["listen_touchpad_events"]()
                self.assertEqual(len(submissions), 1)
                self.assertEqual(submissions[0][:3], (True, b.dispatcher.instance, 0))

    def test_captured_toggle_is_not_recomputed_and_submission_is_outside_lock(self):
        b, ns, _, _, _ = self.runtime()
        submissions = []
        def submit(*args):
            self.assertFalse(b._owns_lock())
            submissions.append(args)
        def events():
            yield from [event(3, 57, 2), event(0, 0, 0), event(4, 5, 0)]
            ns["numlock"] = False
            yield from [event(3, 57, -1), event(0, 0, 0)]
        with mock.patch.object(b.dispatcher, "submit", side_effect=submit):
            ns["d_t"] = SimpleNamespace(events=events)
            ns["listen_touchpad_events"]()
        self.assertFalse(submissions[0][0])

    def test_listener_does_not_hold_lock_while_requesting_next_event(self):
        b, ns, _, _, _ = self.runtime()
        def events():
            for e in [event(3, 57, 9), event(0, 0, 0), event(3, 57, -1), event(0, 0, 0)]:
                self.assertFalse(b._owns_lock())
                yield e
        ns["d_t"] = SimpleNamespace(events=events)
        ns["listen_touchpad_events"]()
        self.assertIsNone(b.contacts.active_contacts)  # Stream ended; resync required.

    def test_partial_binding_refuses_control_without_mutation_or_losing_known_mode(self):
        b, _, ui, bus, commands = self.runtime(enabled=False)
        done = Event()
        results = []
        b.dispatcher.submit(True, b.dispatcher.instance, 0,
                            lambda r: record_result(results, done, r))
        self.assertTrue(done.wait(1))
        self.assertEqual(results[0].outcome, Outcome.REFUSED)
        self.assertEqual(results[0].snapshot.state, State.DISABLED)
        self.assertEqual((ui.batches, bus.values, commands), ([], [], []))
        self.assertFalse(b.observe().ownership_ready)
        self.assertIn("persistence", " ".join(b.missing_owners))

    def test_dirty_frame_refuses_harmlessly_but_drop_requires_explicit_real_snapshot(self):
        b, ns, _, _, _ = self.runtime(enabled=False)
        with b.event(event(3, 47, 0)):
            pass
        observation = b.observe()
        self.assertEqual(observation.active_contacts, 0)
        self.assertFalse(observation.input_ready)
        results, done = [], Event()
        b.submit(True, b.dispatcher.instance, 0, lambda r: record_result(results, done, r))
        self.assertTrue(done.wait(1))
        result = results[0]
        self.assertEqual((result.outcome, result.snapshot.state), (Outcome.REFUSED, State.DISABLED))
        self.run_stream(b, ns, [event(0, 3, 0), event(3, 57, 25), event(0, 0, 0)])
        self.assertIsNone(b.observe().active_contacts)
        b.resynchronize((-1, 25), current_slot=1)
        self.assertEqual(b.observe().active_contacts, 1)

    def test_unknown_conflicts_or_numlock_are_not_invented(self):
        b, ns, _, _, _ = self.runtime()
        ns.pop("_controlled_conflicting_keys_down")
        ns.pop("_controlled_system_numlock")
        self.assertIsNone(b.observe().conflicting_keys_down)
        self.assertIsNone(b.observe().system_numlock)

    def test_selection_requires_xinput_node_to_match_physical_touchpad(self):
        b, _, _, _, _ = self.runtime()
        with self.assertRaisesRegex(ValueError, "XInput Device Node"):
            replace(b.selection, xinput_device_node="/dev/input/event99")

    def test_selection_lifetime_or_pointer_profile_drift_gates_selected_mutators(self):
        for field, value in (("_controlled_selection", object()), ("enabled_touchpad_pointer", 1),
                             ("udev", Uinput())):
            b, ns, ui, _, _ = self.runtime()
            ns[field] = value
            with self.assertRaises(SliceRefused):
                ns["pressed_numpad_key"]()
            self.assertEqual(ui.batches, [])

    def test_global_numlock_and_unknown_event_envelopes_cannot_escape_through_ledger(self):
        b, ns, ui, _, _ = self.runtime()
        ns["abs_mt_slot_numpad_key"][0] = Code(1, 69)
        with self.assertRaises(SliceRefused):
            ns["pressed_numpad_key"]()
        self.assertEqual(ui.batches, [])

    def test_real_mode3_hooks_with_test_only_complete_observer(self):
        b, ns, ui, bus, commands = self.runtime(enabled=False)
        # Production has NO readiness override. This isolated adapter tests actual
        # bound hooks, not a claim that all source producers have been adopted.
        def observe():
            return replace(b.observe(), ownership_ready=True, mode3_profile_ready=True)
        original_send = ui.send_events
        def traced_send(events):
            bus.events.append(("uinput-release",))
            return original_send(events)
        ui.send_events = traced_send
        adapter = Mode3DriverAdapter(replace(b.hooks(), observe=observe), mutation_lock=b._lock)
        controller = Controller(adapter, State.DISABLED, tapping_policy=TappingPolicy.DRIVER_MODE3)
        self.assertEqual(controller.set_enabled(True, 0).outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertTrue(ns["numlock"])
        self.assertEqual(bus.values, [96, 1, 3])
        self.assertEqual(commands[0][-1], "0")
        self.assertEqual(controller.set_enabled(False, 2).outcome, Outcome.APPLIED_UNVERIFIED)
        self.assertFalse(ns["numlock"])
        self.assertEqual(bus.values[-1], 0)
        self.assertEqual(commands[-2][-1], "1")
        self.assertTrue(ui.batches)  # Even an empty owned release acknowledges SYN.
        self.assertLess(bus.events.index(("xinput", "set-prop", "0")), bus.events.index(("open", 1)))
        self.assertLess(bus.events.index(("uinput-release",)), bus.events.index(("open", 4)))
        self.assertLess(bus.events.index(("exit", 4)), bus.events.index(("xinput", "set-prop", "1")))

    def test_observer_is_memory_only_and_query_stays_responsive_during_send(self):
        b, ns, ui, _, _ = self.runtime()
        with mock.patch("builtins.open", side_effect=AssertionError("observer I/O")):
            self.assertEqual(b.observe().state, State.ENABLED)
        ui.block = True
        worker = Thread(target=ns["pressed_numpad_key"])
        worker.start()
        try:
            self.assertTrue(ui.started.wait(1))
            self.assertEqual(b.dispatcher.query().state, State.ENABLED)
        finally:
            ui.resume.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_keymap_replacement_requires_closed_empty_ledger_and_no_pending_command(self):
        b, ns, _, _, _ = self.runtime()
        replacement = Uinput()
        with self.assertRaises(SliceRefused):
            b.replace_keymap(replacement, {79: Code(1, 79)})
        ns["pressed_numpad_key"]()
        b.ledger.close_admission()
        with self.assertRaises(SliceRefused):
            b.replace_keymap(replacement, {79: Code(1, 79)})
        b.ledger.release_owned_keys()
        with mock.patch.object(b.dispatcher, "query", return_value=SimpleNamespace(busy=True)):
            with self.assertRaises(SliceRefused):
                b.replace_keymap(replacement, {79: Code(1, 79)})
        b.replace_keymap(replacement, {79: Code(1, 79)})
        self.assertIs(ns["udev"], replacement)

    def test_replaced_keymap_release_hook_uses_new_ledger_not_retired_ledger(self):
        b, ns, _, _, _ = self.runtime()
        b.ledger.close_admission()
        replacement = Uinput()
        b.replace_keymap(replacement, {79: Code(1, 79)})
        b.resynchronize((-1, -1), current_slot=0)
        ns["pressed_numpad_key"]()
        b.hooks().release_owned_keys()
        self.assertFalse(b.ledger.owned_keys)
        self.assertIn((1, 79, 0), replacement.batches[-1])
        # The adapter created BEFORE replacement must resolve the new ledger too.
        ns["pressed_numpad_key"]()
        b.adapter._hooks.release_owned_keys()
        self.assertFalse(b.ledger.owned_keys)

    def test_sends_require_known_contact_lifetime_and_reject_foreign_release(self):
        b, ns, ui, _, _ = self.runtime()
        b.contacts.invalidate()
        b._baseline = None
        with self.assertRaises(SliceRefused):
            ns["pressed_numpad_key"]()
        self.assertEqual(ui.batches, [])
        b, ns, ui, _, _ = self.runtime()
        with self.assertRaises(OwnedKeysError):
            ns["unpressed_numpad_key"]()
        self.assertEqual(ui.batches, [])
        self.assertIsNotNone(ns["abs_mt_slot_numpad_key"][0])

    def test_selected_send_preserves_scans_and_frame_order(self):
        b, _, ui, _, _ = self.runtime()
        events = [event(4, 4, 79), event(1, 79, 1), event(0, 0, 0),
                  event(4, 4, 79), event(1, 79, 0), event(0, 0, 0)]
        b.send_events(events, 0)
        self.assertEqual(ui.batches, [tuple((e.type.value, e.code.value, e.value) for e in events)])
        self.assertFalse(b.ledger.owned_keys)

    def test_malformed_batch_is_not_partially_emitted(self):
        for events in ([event(1, 79, 1)], [event(1, 79, 1), event(1, 69, 1), event(0, 0, 0)],
                       [event(1, 79, 1), event(0, 3, 0)], [event(1, 79, True), event(0, 0, 0)]):
            b, _, ui, _, _ = self.runtime()
            with self.assertRaises((SliceRefused, TypeError)):
                b.send_events(events, 0)
            self.assertEqual(ui.batches, [])
            self.assertFalse(b.ledger.owned_keys)

    def test_listener_does_not_overwrite_held_key_bookkeeping_before_release(self):
        b, ns, ui, _, _ = self.runtime()
        ns["pressed_numpad_key"]()
        ui.fail = True
        with self.assertRaises(OSError):
            self.run_stream(b, ns, [event(4, 13, 0)])
        self.assertEqual(b.ledger.owned_keys, {79})
        self.assertIsNotNone(ns["abs_mt_slot_numpad_key"][0])

    def test_control_submit_and_join_are_refused_inside_shared_lock(self):
        b, _, _, _, _ = self.runtime()
        with b._lock:
            with self.assertRaises(SliceRefused):
                b.submit(False, b.dispatcher.instance, 0, lambda r: None)
            with self.assertRaises(SliceRefused):
                b.close(0)

    def test_unadopted_side_effect_branch_is_an_explicit_refusal(self):
        b, ns, ui, bus, commands = self.runtime()
        with self.assertRaisesRegex(SliceRefused, "use_bindings_for_touchpad_left_icon_slide_function"):
            self.run_stream(b, ns, [event(4, 9, 0)])
        self.assertEqual((ui.batches, bus.values, commands), ([], [], []))

    def test_aux_source_and_prepared_shape_drift_fail_before_execution(self):
        for name, _ in source.AUXILIARY_SHAPES:
            tree = ast.parse(SYNTHETIC)
            function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            function.body.append(ast.Pass())
            changed = ast.unparse(ast.fix_missing_locations(tree)).encode()
            with mock.patch.object(source, "SOURCE_SHA256", hashlib.sha256(changed).hexdigest()), \
                    mock.patch.object(transport, "extract_transport", side_effect=AssertionError("shape check first")), \
                    self.assertRaises(transport.ExtractionError):
                source.rewrite_selected(changed)
        prepared = prep.transform(SYNTHETIC)
        tree = ast.parse(prepared)
        wake = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "cancel_idle_numpad")
        lookup = wake.body[1]
        assert isinstance(lookup, ast.Try)
        fallback = lookup.handlers[0].body[0]
        assert isinstance(fallback, ast.Assign)
        fallback.value = ast.Constant("0x02")
        changed = ast.unparse(ast.fix_missing_locations(tree)).encode()
        with mock.patch.object(prep, "transform", side_effect=[prepared, changed]), \
                self.assertRaisesRegex(transport.ExtractionError, "prepared wake selection shape"):
            source.rewrite_selected(SYNTHETIC)

    def test_artifact_pin_structure_license_and_no_whole_source_execution(self):
        artifact = source.rewrite_selected(SYNTHETIC)
        self.assertIn(b"GPL version 2", artifact.source_bytes)
        self.assertIn(b"NOT deployable", artifact.source_bytes)
        tree = ast.parse(artifact.source_bytes)
        self.assertFalse(any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(tree)))
        self.assertEqual(len(tree.body), 15)
        self.assertEqual(artifact.selected_original_shapes, (*source.SELECTED_SHAPES, *source.AUXILIARY_SHAPES))
        auxiliary_names = {f"_{name}_transport" for name, _ in source.AUXILIARY_SHAPES}
        self.assertEqual(dict(artifact.auxiliary_transport_shapes),
                         {n.name: prep._shape_sha256(n) for n in tree.body
                                                   if isinstance(n, ast.FunctionDef) and n.name in auxiliary_names})
        for function in tree.body:
            if isinstance(function, ast.FunctionDef) and function.name in auxiliary_names:
                self.assertFalse(any(isinstance(n, ast.Global) for n in ast.walk(function)))
                assigned = {n.id for n in ast.walk(function)
                            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                self.assertFalse(assigned & {"brightness", "is_idled"})
                self.assertNotIn("config_set", {n.id for n in ast.walk(function) if isinstance(n, ast.Name)})
        self.assertNotIn("local_numlock_pressed", {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)})
        with self.assertRaises(transport.ExtractionError):
            source.rewrite_selected(SYNTHETIC + b"# drift")
        changed = SYNTHETIC.replace(b"local_numlock_pressed(True)", b"local_numlock_pressed(False)")
        with mock.patch.object(source, "SOURCE_SHA256", hashlib.sha256(changed).hexdigest()), \
                self.assertRaises(transport.ExtractionError):
            source.rewrite_selected(changed)


if __name__ == "__main__":
    unittest.main()
