"""Independent synthetic recognizers; no installed source or real resources."""

import ast
import hashlib
import math
from types import SimpleNamespace
import unittest
from unittest import mock

from integrations.numberpad import controlled_source as source, source_transport as transport
from integrations.numberpad import prepare_driver as prep
from integrations.numberpad.controlled_driver import SliceRefused
import test_numberpad_controlled_driver as driver_tests


# Independently authored originals: deliberately different ASTs from upstream.
RECOGNIZERS = b'''
def isEvent(item):
    return hasattr(item, "name") and hasattr(EV_KEY, item.name)

def isEventList(items):
    if type(items) is not list:
        return False
    for item in items:
        if not isEvent(item):
            return False
    return True

def get_keysym_name_associated_to_evdev_key_reflecting_current_layout():
    if not keysym_name_associated_to_evdev_key_reflecting_current_layout:
        set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout()
    return keysym_name_associated_to_evdev_key_reflecting_current_layout

def get_evdev_key_for_char(char):
    table = get_keysym_name_associated_to_evdev_key_reflecting_current_layout()
    return table[char]

def get_evdev_key_for_numpad_layout_key(numpad_layout_key):
    if isEvent(numpad_layout_key) or isEventList(numpad_layout_key):
        return numpad_layout_key
    if numpad_layout_key in keysym_name_associated_to_evdev_key_reflecting_current_layout:
        mapped = get_evdev_key_for_char(numpad_layout_key)
        if mapped:
            return mapped
        return numpad_layout_key

def get_touched_key():
    x = abs_mt_slot_x_values[abs_mt_slot_value]
    y = abs_mt_slot_y_values[abs_mt_slot_value]
    col = math.floor((x - minx_numpad) / col_width)
    row = math.floor((y - miny_numpad) / row_height)
    if [max(row, 0), max(col, 0)] in keys_ignore_offset:
        row, col = max(row, 0), max(col, 0)
    if row < 0 or col < 0:
        return None
    try:
        return get_evdev_key_for_numpad_layout_key(keys[row][col])
    except IndexError:
        return None

def set_tracking_id(value):
    try:
        if value <= 0 and abs_mt_slot_numpad_key[abs_mt_slot_value] is None:
            set_none_to_current_mt_slot()
        abs_mt_slot[abs_mt_slot_value] = value
    except IndexError as error:
        log.error(error)

def replaced_numpad_key(touched_key_now):
    if press_key_when_is_done_untouch == 1:
        pressed_numpad_key()
    unpressed_numpad_key(touched_key_now)
    pressed_numpad_key()

def is_not_finger_moved_to_another_key():
    old = abs_mt_slot_numpad_key[abs_mt_slot_value]
    new = get_touched_key()
    if old is None:
        return
    if old == EV_KEY_TOP_LEFT_ICON or old == get_evdev_key_for_char('Num_Lock'):
        return
    if numlock and new != old:
        if one_touch_key_rotation and new is not None:
            replaced_numpad_key(new)
        elif press_key_when_is_done_untouch == 0:
            unpressed_numpad_key()
        else:
            abs_mt_slot_numpad_key[abs_mt_slot_value] = None
'''

# Add genuine coordinate-driven movement to the independent listener fixture.
SYNTHETIC = driver_tests.SYNTHETIC.replace(
    b'            if e.type.value == 3 and e.code.value == 47:',
    b'''            if e.type.value == 3 and e.code.value == 53:
                abs_mt_slot_x_values[abs_mt_slot_value] = e.value
                is_not_finger_moved_to_another_key()
            if e.type.value == 3 and e.code.value == 54:
                abs_mt_slot_y_values[abs_mt_slot_value] = e.value
                is_not_finger_moved_to_another_key()
            if e.type.value == 3 and e.code.value == 47:''',
).replace(b'get_evdev_key_for_numpad_layout_key(keys[0][0])', b'get_touched_key()') + RECOGNIZERS


def memory_dependencies(binding, ns):
    """Explicit fake layout/capabilities, not fake movement/lookup implementations."""
    driver_tests.listener_dependencies(ns)
    ns['__builtins__'].update(type=type, hasattr=hasattr, list=list)
    codes = {79: binding._codes[79], 80: binding._codes[80], 42: binding._codes[42],
             69: driver_tests.Code(1, 69)}
    for number, code in codes.items():
        code.name = f'KEY_{number}'
        setattr(ns['EV_KEY'], code.name, code)
    ns.update(
        math=math, keys=[['one', 'two']], maxx_numpad=200,
        keysym_name_associated_to_evdev_key_reflecting_current_layout={
            'Num_Lock': codes[69], 'one': codes[79], 'two': codes[80], 'missing': None},
        one_touch_key_rotation=True, EV_KEY_TOP_LEFT_ICON='EV_KEY_TOP_LEFT_ICON',
        abs_mt_slot=driver_tests.SlotArray([-1, -1]),
        numlock_touch_start_time=0, top_left_icon_touch_start_time=0,
        top_right_icon_touch_start_time=0, distance_to_move_only_pointer=0,
        is_slided_from_top_left_icon=lambda: False,
        is_slided_from_top_right_icon=lambda: False,
        set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout=mock.Mock(
            side_effect=AssertionError('legacy keymap initialization')),
        get_events_for_unicode_char=mock.Mock(side_effect=AssertionError('Unicode')),
        reset_udev_device=mock.Mock(side_effect=AssertionError('uinput replacement')),
    )


class RecognizerTests(unittest.TestCase):
    def setUp(self):
        self.harness = driver_tests.ControlledDriverTests()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        shapes = tuple((n.name, prep._shape_sha256(n)) for n in ast.parse(RECOGNIZERS).body)
        for target, name, value in (
            (source, 'SOURCE_SHA256', hashlib.sha256(SYNTHETIC).hexdigest()),
            (transport, 'SOURCE_SHA256', hashlib.sha256(SYNTHETIC).hexdigest()),
            (source, 'RECOGNIZER_SHAPES', shapes),
            (source, 'SELECTED_SHAPES', tuple(
                (n.name, prep._shape_sha256(n)) for n in ast.parse(SYNTHETIC).body
                if type(n) is ast.FunctionDef and n.name in dict(source.SELECTED_SHAPES))),
        ):
            patch = mock.patch.object(target, name, value, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    def runtime(self):
        artifact = source.rewrite_recognizers(SYNTHETIC)
        binding, ns, ui, bus, settings = self.harness.runtime(
            artifact=artifact, transport_artifact=transport.extract_transport(SYNTHETIC))
        memory_dependencies(binding, ns)
        exec(compile(artifact.source_bytes, '<synthetic recognizers only>', 'exec'), ns)
        binding.resynchronize((-1, -1), current_slot=0)
        return artifact, binding, ns, ui, bus, settings

    def test_inert_artifact_has_exact_pinned_definitions_and_no_io(self):
        with mock.patch('builtins.open', side_effect=AssertionError('file read')), \
             mock.patch('os.open', side_effect=AssertionError('file read')):
            artifact = source.rewrite_recognizers(SYNTHETIC)
        tree = ast.parse(artifact.source_bytes)
        expected = {'_send_transport', 'enable_transport', 'disable_transport',
                    *dict(source.SELECTED_SHAPES), *dict(source.AUXILIARY_SHAPES),
                    *dict(source.RECOGNIZER_SHAPES),
                    *(f'_{name}_transport' for name, _ in source.AUXILIARY_SHAPES)}
        self.assertEqual({n.name for n in tree.body}, expected)
        self.assertTrue(all(type(n) is ast.FunctionDef and not n.decorator_list for n in tree.body))
        self.assertFalse(artifact.deployable)
        self.assertEqual(artifact.sha256, hashlib.sha256(artifact.source_bytes).hexdigest())
        self.assertEqual(artifact.selected_original_shapes,
                         (*source.SELECTED_SHAPES, *source.AUXILIARY_SHAPES, *source.RECOGNIZER_SHAPES))
        self.assertIn(b'GPL version 2', artifact.source_bytes)
        for node in ast.walk(tree):
            self.assertNotIsInstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef))
            if isinstance(node, ast.Call):
                self.assertNotIn(ast.unparse(node.func),
                                 ('udev.send_events', 'config_set', 'reset_udev_device',
                                  'get_events_for_unicode_char', 'xkb.keysym_from_name',
                                  'set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout'))

    def test_old_api_keeps_fifteen_definitions_and_movement_refusal(self):
        artifact = source.rewrite_selected(SYNTHETIC)
        self.assertEqual(len(ast.parse(artifact.source_bytes).body), 15)
        self.assertIn(b"refuse_path('is_not_finger_moved_to_another_key')", artifact.source_bytes)

    def test_pin_and_shape_drift_are_refused(self):
        with self.assertRaises(transport.ExtractionError):
            source.rewrite_recognizers(SYNTHETIC + b'\n')
        with mock.patch.object(source, 'RECOGNIZER_SHAPES', (('get_touched_key', 'wrong'),)):
            with self.assertRaises(transport.ExtractionError):
                source.rewrite_recognizers(SYNTHETIC)
        with mock.patch.object(source, 'RECOGNIZER_SHAPES', (('absent', 'wrong'),)):
            with self.assertRaises(transport.ExtractionError):
                source.rewrite_recognizers(SYNTHETIC)

    def test_lookup_uses_actual_coordinates_padding_and_empty_cells(self):
        _, binding, ns, _, _, _ = self.runtime()
        self.assertEqual(ns['get_touched_key'](), binding._codes[79])
        ns['abs_mt_slot_x_values'][0] = 150
        self.assertEqual(ns['get_touched_key'](), binding._codes[80])
        ns['abs_mt_slot_x_values'][0] = 250
        self.assertIsNone(ns['get_touched_key']())
        ns['abs_mt_slot_x_values'][0] = -1
        self.assertIsNone(ns['get_touched_key']())
        ns['keys_ignore_offset'] = [[0, 0]]
        self.assertEqual(ns['get_touched_key'](), binding._codes[79])
        ns['keys'][0][0] = None
        self.assertIsNone(ns['get_touched_key']())

    def test_explicit_chords_and_mapped_strings_are_not_silently_disabled(self):
        _, binding, ns, _, _, _ = self.runtime()
        chord = [binding._codes[42], binding._codes[79]]
        self.assertIs(ns['get_evdev_key_for_numpad_layout_key'](chord), chord)
        self.assertEqual(ns['get_evdev_key_for_numpad_layout_key']('two'), binding._codes[80])

    def test_published_layout_resolver_is_authoritative_for_symbols(self):
        _, binding, ns, _, _, _ = self.runtime()
        with mock.patch.object(binding, 'resolve_layout_key_if_published',
                               return_value=binding._codes[42]) as resolver:
            self.assertIs(ns['get_evdev_key_for_numpad_layout_key']('asterisk'),
                          binding._codes[42])
        resolver.assert_called_once_with('asterisk')

    def test_published_layout_resolver_refusal_reaches_caller(self):
        _, binding, ns, _, _, _ = self.runtime()
        with mock.patch.object(binding, 'resolve_layout_key_if_published',
                               side_effect=SliceRefused('layout symbol resolves outside owned selected keymap')):
            with self.assertRaises(SliceRefused):
                ns['get_evdev_key_for_numpad_layout_key']('Num_Lock')

    def test_unicode_and_lazy_keymap_are_refusals_not_legacy_callbacks(self):
        for value in ('missing', 'unmapped'):
            with self.subTest(value=value):
                _, _, ns, ui, bus, settings = self.runtime()
                with self.assertRaises(SliceRefused):
                    ns['get_evdev_key_for_numpad_layout_key'](value)
                self.assertFalse(ui.batches or bus.values or settings)
                ns['get_events_for_unicode_char'].assert_not_called()
        _, _, ns, _, _, _ = self.runtime()
        ns['keysym_name_associated_to_evdev_key_reflecting_current_layout'] = {}
        with self.assertRaises(SliceRefused):
            ns['get_evdev_key_for_char']('Num_Lock')
        ns['set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout'].assert_not_called()

    def test_same_cell_does_not_release_or_repeat(self):
        _, binding, ns, ui, _, _ = self.runtime()
        ns['abs_mt_slot_numpad_key'][0] = binding._codes[79]
        ns['pressed_numpad_key']()
        ns['is_not_finger_moved_to_another_key']()
        self.assertEqual(len(ui.batches), 1)
        self.assertEqual(binding.ledger.owned_keys, {79})

    def test_movement_rotates_both_press_policies_without_foreign_releases(self):
        for deferred in (0, 1):
            with self.subTest(deferred=deferred):
                _, binding, ns, ui, _, _ = self.runtime()
                ns['press_key_when_is_done_untouch'] = deferred
                ns['abs_mt_slot_numpad_key'][0] = binding._codes[79]
                if not deferred:
                    ns['pressed_numpad_key']()
                ns['abs_mt_slot_x_values'][0] = 150
                ns['is_not_finger_moved_to_another_key']()
                self.assertEqual(binding.ledger.owned_keys, {80})
                self.assertEqual(ns['abs_mt_slot_numpad_key'][0], binding._codes[80])
                self.assertEqual([batch[0] for batch in ui.batches],
                                 [(1, 79, 1), (1, 79, 0), (1, 80, 1)])

    def test_rotation_disabled_cancels_without_publishing_another_key(self):
        for deferred in (0, 1):
            with self.subTest(deferred=deferred):
                _, binding, ns, ui, _, _ = self.runtime()
                ns.update(one_touch_key_rotation=False, press_key_when_is_done_untouch=deferred)
                ns['abs_mt_slot_numpad_key'][0] = binding._codes[79]
                if not deferred:
                    ns['pressed_numpad_key']()
                ns['abs_mt_slot_x_values'][0] = 150
                ns['is_not_finger_moved_to_another_key']()
                self.assertIsNone(ns['abs_mt_slot_numpad_key'][0])
                self.assertFalse(binding.ledger.owned_keys)
                self.assertEqual(len(ui.batches), 0 if deferred else 2)

    def test_failed_movement_release_retains_ownership_and_assignment(self):
        _, binding, ns, ui, _, _ = self.runtime()
        ns['abs_mt_slot_numpad_key'][0] = binding._codes[79]
        ns['pressed_numpad_key']()
        ns['abs_mt_slot_x_values'][0] = 150
        ui.fail = True
        with self.assertRaises(OSError):
            ns['is_not_finger_moved_to_another_key']()
        self.assertEqual(binding.ledger.owned_keys, {79})
        self.assertEqual(ns['abs_mt_slot_numpad_key'][0], binding._codes[79])
        self.assertNotIn((1, 80, 1), [batch[0] for batch in ui.batches])

    def test_mutation_gate_rejects_helpers_after_close(self):
        _, binding, ns, ui, _, _ = self.runtime()
        binding.close(1)
        for name, args in (('set_tracking_id', (123,)), ('get_touched_key', ()),
                           ('is_not_finger_moved_to_another_key', ())):
            with self.subTest(name=name), self.assertRaises(SliceRefused):
                ns[name](*args)
        self.assertEqual(ns['abs_mt_slot'], [-1, -1])
        self.assertFalse(ui.batches)

    def test_tracking_zero_and_end_are_real_memory_updates(self):
        _, _, ns, _, _, _ = self.runtime()
        ns['abs_mt_slot_numpad_key'][0] = None
        reset = ns['set_none_to_current_mt_slot']
        with mock.patch.dict(ns, set_none_to_current_mt_slot=mock.Mock(wraps=reset)):
            ns['set_tracking_id'](0)
            ns['set_none_to_current_mt_slot'].assert_not_called()
        self.assertEqual(ns['abs_mt_slot'][0], 0)
        ns['set_tracking_id'](-1)
        self.assertEqual(ns['abs_mt_slot'][0], -1)

    def test_tracking_invalid_slot_does_not_swallow_error(self):
        _, _, ns, _, _, _ = self.runtime()
        ns['abs_mt_slot_value'] = 9
        with self.assertRaises(IndexError):
            ns['set_tracking_id'](123)

    def test_xy_stream_rotates_real_numeric_key_and_keeps_readiness_false(self):
        _, binding, ns, ui, bus, settings = self.runtime()
        self.harness.run_stream(binding, ns, [
            driver_tests.event(3, 57, 123), driver_tests.event(3, 53, 50),
            driver_tests.event(3, 54, 50), driver_tests.event(0, 0, 0),
            driver_tests.event(1, 325, 1), driver_tests.event(3, 53, 150),
            driver_tests.event(3, 54, 60), driver_tests.event(1, 325, 0),
            driver_tests.event(3, 57, -1), driver_tests.event(0, 0, 0),
        ])
        self.assertEqual([batch[0] for batch in ui.batches],
                         [(1, 79, 1), (1, 79, 0), (1, 80, 1), (1, 80, 0)])
        self.assertFalse(binding.ledger.owned_keys)
        self.assertFalse(binding.observe().ownership_ready)
        self.assertFalse(binding.observe().mode3_profile_ready)
        self.assertFalse(bus.values or settings)


if __name__ == '__main__':
    unittest.main()
