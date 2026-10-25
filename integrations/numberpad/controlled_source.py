"""In-memory GPL-v2 selected-source rewrite, NOT a deployable driver.

Only the pinned transport, key press/release, legacy slot resets and touch listener
are emitted. No imports, initialization, settings, installer or execution API.
The listener retains recognition/coordinate logic and adopts runtime-only
idle/wake/brightness helpers; slide binding and move-to-another-key paths refuse. Its external recognizer,
layout and timer dependencies still belong to the owner; this is NOT their
adoption or permission to execute the original module to obtain them.

rewrite_recognizers explicitly adds pinned memory-only movement/lookup helpers;
rewrite_selected keeps its original refusal surface and fifteen definitions.
Config/pollers/lifecycle/keymap listeners and the remaining source helpers are
not adopted. ControlledDriver consequently never asserts whole-source ownership
or MODE3 readiness. In particular do not load this into the installed driver.
"""

import ast
import copy
import hashlib
from dataclasses import dataclass

from . import prepare_driver as prep
from . import source_transport as transport

SOURCE_SHA256 = "c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f"
SELECTED_SHAPES = (
    ("reset_mt_slot", "d313d5abbe4bd5450643c0d737e95c8f3e1aa80ea2673bc511f3f5becb09bd17"),
    ("set_none_to_current_mt_slot", "143d2d43a5ca316831b5d4f458a7e4d0fd4e7fc012fced1ea91d8fd12e6cc320"),
    ("set_none_to_all_mt_slots", "2c3c139cb6230db72aa01d60edd691dee617c12ae090d87331fe5116352412b6"),
    ("pressed_numpad_key", "e414b99b328d6985c9a97a6cc680a67eb2b40bccefea0dbf05feb72faf2ef29f"),
    ("unpressed_numpad_key", "72e21514d1b3e21854791f96fb2bdfa576656a1003b368ccbe852e96c2ec947f"),
    ("listen_touchpad_events", "253fbf31341488d504f8fcc6ee3bfc633cbc32728ce25eeeb9c418b194f72fdc"),
)
AUXILIARY_SHAPES = (
    ("increase_brightness", "4853af398ab15a97bb7a39480d4b77c52c9e033e5ddd685f6c1ff20affa999db"),
    ("cancel_idle_numpad", "f8fc96a4438d9776a7729ca4d676479df8dd467c0d01c755171633ba27e00f62"),
    ("idle_numpad", "905fd122d352a3d261bbd89ed33e7a8bd02d7c5ca98ce4a32e739b0910507148"),
)
RECOGNIZER_SHAPES = (
    ("get_keysym_name_associated_to_evdev_key_reflecting_current_layout", "4e10a5f0097f6aff0a1289a85d63b6abea77ce4ef9343edd50fb8b5931d52dab"),
    ("get_evdev_key_for_char", "6c2936c8d9081c946f274e269b54e38d28b97381ed365a0bb5e291b18e8a2849"),
    ("isEvent", "ad3d4c5d016b5facda407a5c048448def5fb82be1c3279808fef93df413c87db"),
    ("isEventList", "fcff5dca8375ec03b9ecf10bf3e4b67d7c96d723b73179c5054406daef12a2ef"),
    ("set_tracking_id", "6177a878d4924ae167b20b70363056a54b1c706a84bedc52c3fa098c06c213d4"),
    ("replaced_numpad_key", "a8366811f562fe3c9b3493855af7567ac657212c81a30ce5427b5bf23f1faca5"),
    ("get_evdev_key_for_numpad_layout_key", "041ef7b05b8434a120288012da6b96db46b145d9971bc4801e57190963869434"),
    ("get_touched_key", "0669f97140d629df143d569ad843273e2c20608a06cbb276a06df09b1625f070"),
    ("is_not_finger_moved_to_another_key", "ffc8db2b56b19a8fee0f4789bb74b34abd65f9533c0fe6b871d64c9f6495a4a1"),
)
_REFUSED_CALLS = {
    "use_bindings_for_touchpad_left_icon_slide_function",
    "is_not_finger_moved_to_another_key", "pressed_pointer_button",
    "grab_current_slot", "ungrab_current_slot", "grab", "ungrab",
}


@dataclass(frozen=True, slots=True)
class SelectedArtifact:
    """Inert selected derivative, with transport provenance and an exact digest."""

    source_bytes: bytes
    sha256: str
    provenance: transport.Provenance
    selected_original_shapes: tuple[tuple[str, str], ...]
    auxiliary_transport_shapes: tuple[tuple[str, str], ...]
    deployable: bool = False


def _call(method, *args):
    return ast.Call(func=ast.Attribute(value=ast.Name(id="_controlled", ctx=ast.Load()),
                                     attr=method, ctx=ast.Load()), args=list(args), keywords=[])


class _SelectedRewrite(ast.NodeTransformer):
    def __init__(self):
        self.gesture_arguments = []
        self.sends = 0

    def visit_Assign(self, node: ast.Assign):
        self.generic_visit(node)
        selected = [target for target in node.targets if isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "abs_mt_slot_numpad_key"]
        if not selected:
            return node
        if len(node.targets) != 1:
            raise transport.ExtractionError("unexpected chained selected slot assignment")
        target = selected[0]
        # Python evaluates an assignment RHS before its target index. Passing the
        # value first preserves that order and evaluates the RHS exactly once.
        if isinstance(target.slice, ast.Slice):
            if any(value is not None for value in (target.slice.lower, target.slice.upper, target.slice.step)):
                raise transport.ExtractionError("only full selected-slot slice assignment is reviewed")
            call = _call("assign_all_slot_keys", node.value)
        else:
            call = _call("assign_slot_key", node.value, target.slice)
        return ast.copy_location(ast.Expr(value=call), node)

    def visit_Expr(self, node):
        if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "sleep"):
            return ast.copy_location(ast.Pass(), node)
        return self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            name = node.func.id
            if name == "local_numlock_pressed":
                if node.keywords or len(node.args) > 1 or (node.args and
                        not (type(node.args[0]) is ast.Constant and node.args[0].value is True)):
                    raise transport.ExtractionError("unexpected gesture signature")
                self.gesture_arguments.append(bool(node.args))
                desired = ast.Constant(True) if node.args else ast.UnaryOp(
                    op=ast.Not(), operand=ast.Name(id="numlock", ctx=ast.Load()))
                return ast.copy_location(_call("capture_intent", desired), node)
            if name in _REFUSED_CALLS:
                return ast.copy_location(_call("refuse_path", ast.Constant(name)), node)
        if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "udev" and node.func.attr == "send_events"):
            if node.keywords or len(node.args) != 1:
                raise transport.ExtractionError("unexpected selected uinput call")
            self.sends += 1
            return ast.copy_location(_call("send_events", self.visit(node.args[0]),
                                          ast.Name(id="abs_mt_slot_value", ctx=ast.Load())), node)
        return self.generic_visit(node)

    def visit_ExceptHandler(self, node):
        # Selected key functions must not swallow partial input failure and then
        # clear their legacy slots. The listener's drop handler is removed below.
        node.body = [ast.Raise()]
        return node


class _RecognizerRewrite(_SelectedRewrite):
    """Opt-in movement adoption; no lazy layout loading or Unicode fallback."""

    def __init__(self):
        super().__init__()
        self.function = None

    def visit_FunctionDef(self, node):
        previous, self.function = self.function, node.name
        try:
            self.generic_visit(node)
            if node.name == "get_evdev_key_for_numpad_layout_key":
                # Empty cells remain empty. Unresolved text must not silently fall
                # through to None or reach the legacy Unicode/uinput-reset chain.
                empty = ast.parse("if numpad_layout_key is None:\n    return None").body[0]
                published = ast.parse(
                    "if not (isEvent(numpad_layout_key) or isEventList(numpad_layout_key)):\n"
                    "    _published_key = _controlled.resolve_layout_key_if_published(numpad_layout_key)\n"
                    "    if _published_key is not None:\n"
                    "        return _published_key"
                ).body[0]
                globals_ = [n for n in node.body if isinstance(n, ast.Global)]
                body = [n for n in node.body if not isinstance(n, ast.Global)]
                node.body = globals_ + [empty, published] + body + [ast.Expr(value=_call(
                    "refuse_path", ast.Constant("unresolved layout/Unicode key")))]
            return node
        finally:
            self.function = previous

    def visit_Compare(self, node):
        # Linux tracking ID zero is a live contact, not the release sentinel -1.
        # Both comparisons are shape-pinned; the second is the independently
        # authored test original's inverse spelling of the same legacy mistake.
        if (self.function == "set_tracking_id" and type(node.left) is ast.Name
                and node.left.id == "value" and len(node.ops) == 1
                and len(node.comparators) == 1 and isinstance(node.comparators[0], ast.Constant)
                and type(node.comparators[0].value) is int and node.comparators[0].value == 0):
            if type(node.ops[0]) is ast.Gt:
                node.ops[0] = ast.GtE()
            elif type(node.ops[0]) is ast.LtE:
                node.ops[0] = ast.Lt()
        return self.generic_visit(node)

    def visit_Return(self, node: ast.Return):
        self.generic_visit(node)
        if self.function != "get_evdev_key_for_numpad_layout_key":
            return node
        if node.value is None:
            raise transport.ExtractionError("unexpected empty numeric lookup return")
        # Evaluate a lookup exactly once, before validating its numeric result.
        guard = ast.parse(
            "if not (isEvent(_recognized_key) or isEventList(_recognized_key)):\n"
            "    _controlled.refuse_path('unresolved layout/Unicode key')"
        ).body[0]
        return [ast.Assign(targets=[ast.Name(id="_recognized_key", ctx=ast.Store())],
                           value=node.value), guard,
                ast.Return(value=ast.Name(id="_recognized_key", ctx=ast.Load()))]

    def visit_Call(self, node):
        if type(node.func) is ast.Name:
            if node.func.id == "is_not_finger_moved_to_another_key":
                return self.generic_visit(node)
            if node.func.id in {
                "set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout",
                "get_events_for_unicode_char", "reset_udev_device", "enable_key",
            }:
                return ast.copy_location(_call("refuse_path", ast.Constant(node.func.id)), node)
        if (type(node.func) is ast.Attribute and type(node.func.value) is ast.Name
                and node.func.value.id == "xkb" and node.func.attr == "keysym_from_name"):
            return ast.copy_location(_call("refuse_path", ast.Constant("Unicode keysym fallback")), node)
        return super().visit_Call(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.ExceptHandler:
        if self.function == "get_touched_key":
            # Out-of-grid is ordinary absence, not an input/transport failure.
            self.generic_visit(node)
            return node
        return super().visit_ExceptHandler(node)


def _selected(tree, additional_shapes=()):
    expected = dict((*SELECTED_SHAPES, *AUXILIARY_SHAPES, *additional_shapes))
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in expected:
            if (type(node) is not ast.FunctionDef or node not in tree.body or node.name in found
                    or prep._shape_sha256(node) != expected[node.name]):
                raise transport.ExtractionError("selected definition identity/shape mismatch")
            if node.decorator_list or node.returns or any(arg.annotation for arg in node.args.args):
                raise transport.ExtractionError("selected definition-time effects refused")
            if node.name in dict(additional_shapes):
                transport._definition(node, [arg.arg for arg in node.args.args])
            found[node.name] = copy.deepcopy(node)
    if found.keys() != expected.keys():
        raise transport.ExtractionError("missing selected definitions")
    return found


class _AuxiliarySend(ast.NodeTransformer):
    def __init__(self, *, selection_only=False):
        self.selection_only = selection_only

    def visit_Expr(self, node):
        if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "send_value_to_touchpad_via_i2c"):
            if node.value.keywords or len(node.value.args) != 1:
                raise transport.ExtractionError("unexpected auxiliary transport signature")
            value = copy.deepcopy(node.value.args[0])
            if self.selection_only:
                return ast.Assign(targets=[ast.Name(id="brightness_value", ctx=ast.Store())], value=value)
            return ast.Expr(value=_call("auxiliary_send", value))
        return self.generic_visit(node)


def _auxiliary_definitions(original, prepared):
    """Derive concrete selection/one-write functions, without state/config writes."""
    function = copy.deepcopy(original)
    function.name = f"_{original.name}_transport"
    if original.name == "increase_brightness":
        choices = [n for n in original.body if isinstance(n, ast.If)]
        if len(choices) != 1:
            raise transport.ExtractionError("unexpected brightness selection")
        choice = copy.deepcopy(choices[0])
        if (len(choice.body) != 1 or type(choice.body[0]) is not ast.Assign
                or len(choice.orelse) != 1 or type(choice.orelse[0]) is not ast.AugAssign):
            raise transport.ExtractionError("unexpected brightness index computation")
        increment = choice.orelse[0]
        choice.body[0].targets = [ast.Name(id="_next_brightness", ctx=ast.Store())]
        choice.orelse = [ast.Assign(targets=[ast.Name(id="_next_brightness", ctx=ast.Store())],
            value=ast.BinOp(left=ast.Name(id="brightness", ctx=ast.Load()),
                            op=increment.op, right=increment.value))]
        send = original.body[-1]
        if (type(send) is not ast.Expr or type(send.value) is not ast.Call
                or type(send.value.func) is not ast.Name
                or send.value.func.id != "send_value_to_touchpad_via_i2c"):
            raise transport.ExtractionError("unexpected brightness send")
        selected = copy.deepcopy(send.value.args[0])
        for node in ast.walk(selected):
            if type(node) is ast.Name and node.id == "brightness":
                node.id = "_next_brightness"
        function.body = [choice,
            ast.Assign(targets=[ast.Name(id="brightness_value", ctx=ast.Store())], value=selected),
            prep._validate_brightness("brightness_value"),
            ast.Expr(value=_call("auxiliary_send", ast.Name(id="brightness_value", ctx=ast.Load()))),
            ast.Return(value=ast.Name(id="_next_brightness", ctx=ast.Load()))]
    elif original.name == "cancel_idle_numpad":
        if prep._shape_sha256(prepared) != dict(transport._PREPARED_SHAPES)[original.name]:
            raise transport.ExtractionError("prepared wake selection shape mismatch")
        # prep moves the write OUTSIDE the lookup/fallback try. Binding validation
        # keeps nonempty-table indices strict and admits only absent/None/exact-int
        # indices for the empty-table pre-I/O 0x01 default. No transport failure
        # can be caught by this lookup fallback.
        if (type(prepared.body[1]) is not ast.Try or type(prepared.body[2]) is not ast.Expr):
            raise transport.ExtractionError("unexpected prepared wake selection")
        function.body = [_AuxiliarySend().visit(copy.deepcopy(n)) for n in prepared.body[1:3]]
    else:
        choices = [n for n in original.body if isinstance(n, ast.If)]
        if len(choices) != 1:
            raise transport.ExtractionError("unexpected idle selection")
        selection = _AuxiliarySend(selection_only=True).visit(copy.deepcopy(choices[0]))
        function.body = [selection, prep._validate_brightness("brightness_value"),
            ast.Expr(value=_call("auxiliary_send", ast.Name(id="brightness_value", ctx=ast.Load())))]
    # Preserve the actual source entrypoint, but its acknowledged bookkeeping is
    # now runtime-only and owned by the binding, never a config persistence claim.
    wrapper = copy.deepcopy(original)
    wrapper.body = [ast.Return(value=_call(original.name))]
    return wrapper, function


def _listener_wake_first(loop):
    wakes = [n for n in loop.body if isinstance(n, ast.If)
             and isinstance(n.test, ast.Name) and n.test.id == "is_idled"]
    if len(wakes) != 1:
        raise transport.ExtractionError("expected one reviewed listener wake branch")
    wake = wakes[0]
    if (len(wake.body) != 2 or wake.orelse
            or ast.dump(wake.body[0]) != ast.dump(ast.parse("is_idled = False").body[0])
            or ast.dump(wake.body[1]) != ast.dump(ast.parse("cancel_idle_numpad()").body[0])):
        raise transport.ExtractionError("unexpected listener pre-wake mutation")
    wake.body = wake.body[1:]
    # Wake precedes last_event_time AND every recognizer/key/coordinate mutation.
    # Failure aborts the listener without clearing legacy state or injecting keys.
    loop.body = [wake] + [n for n in loop.body if n is not wake]


def _rewrite_selected(source: bytes, *, recognizers=False) -> SelectedArtifact:
    additional_shapes = RECOGNIZER_SHAPES if recognizers else ()
    if (type(source) is not bytes or len(source) > prep.MAX_SOURCE_BYTES
            or hashlib.sha256(source).hexdigest() != SOURCE_SHA256):
        raise transport.ExtractionError("selected source SHA-256 identity mismatch")
    try:
        functions = _selected(ast.parse(source.decode("utf-8")), additional_shapes)
        artifact = transport.extract_transport(source)
        prepared = {n.name: n for n in ast.parse(prep.transform(source)).body
                    if type(n) is ast.FunctionDef and n.name in dict(AUXILIARY_SHAPES)}
        rewrite = _RecognizerRewrite() if recognizers else _SelectedRewrite()
        emitted = []
        for name, function in functions.items():
            if name in dict(AUXILIARY_SHAPES):
                emitted.extend(_auxiliary_definitions(function, prepared[name]))
                continue
            if name == "listen_touchpad_events":
                loops = [n for n in ast.walk(function) if isinstance(n, ast.For)
                         and ast.dump(n.iter) == ast.dump(ast.parse("d_t.events()", mode="eval").body)]
                if len(loops) != 1:
                    raise transport.ExtractionError("expected one real selected-device event loop")
                loop = loops[0]
                _listener_wake_first(loop)
                loop.iter = _call("stream", loop.iter)
                body = rewrite.visit(ast.Module(body=loop.body, type_ignores=[])).body
                loop.body = [ast.With(items=[ast.withitem(context_expr=_call(
                    "event", ast.Name(id="e", ctx=ast.Load())),
                    optional_vars=ast.Name(id="_process_selected", ctx=ast.Store()))],
                    body=[ast.If(test=ast.Name(id="_process_selected", ctx=ast.Load()),
                                 body=body, orelse=[])])]
                # Drop legacy dev.sync(True): that neither supplies a coherent
                # slot snapshot nor knows current ABS_MT_SLOT. stream propagates
                # iterator loss and invalidates; explicit owner resync is required.
                function.body = [n for n in function.body if isinstance(n, ast.Global)] + [loop]
            else:
                function = rewrite.visit(function)
                globals_ = [n for n in function.body if isinstance(n, ast.Global)]
                body = [n for n in function.body if not isinstance(n, ast.Global)]
                if name == "set_none_to_all_mt_slots":
                    # All releases must acknowledge before ANY legacy array is
                    # cleared, even if a synthetic original resets slots in a loop.
                    body.insert(0, ast.Expr(value=_call("release_all_slots")))
                guard = _call("mutation")
                if name in {"pressed_numpad_key", "unpressed_numpad_key"}:
                    guard.keywords = [ast.keyword(arg="require_contacts", value=ast.Constant(True))]
                function.body = globals_ + [ast.With(items=[ast.withitem(
                    context_expr=guard, optional_vars=None)], body=body)]
            emitted.append(function)
        if rewrite.gesture_arguments != [False, True, False, False] or rewrite.sends < 2:
            raise transport.ExtractionError("selected gesture/emission sites changed")
        tree = ast.fix_missing_locations(ast.Module(
            body=ast.parse(artifact.source_bytes).body + emitted, type_ignores=[]))
        if any(isinstance(n, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.AsyncFunctionDef))
               for n in ast.walk(tree)):
            raise transport.ExtractionError("unexpected executable construct in selected definitions")
        compile(tree, "<inert selected GPL derivative>", "exec")
        header = (
            "# Modified 2026-10-24 by rust-cli-tool: selected MODE3 source binding in memory.\n"
            "# Derivative under upstream GPL version 2, NOT the surrounding project license.\n"
            f"# Upstream commit: {prep.UPSTREAM_COMMIT}\n"
            f"# Original SHA-256: {SOURCE_SHA256}\n"
            f"# Upstream LICENSE.md SHA-256: {prep.LICENSE_SHA256}\n"
            "# https://github.com/asus-linux-drivers/asus-numberpad-driver\n"
            "# Changes: extract transport and selected input/reset/listener definitions;\n"
            "# slot-owned ledger sends and precise assignments; propagate errors; captured\n"
            "# gestures; refuse unadopted side effects; require explicit drop recovery.\n"
            "# Runtime-only auxiliary selection/writes; commit only after acknowledgment;\n"
            "# strip config persistence and pre-wake state changes; no post-I/O fallback.\n"
            "# NOT deployable: config/pollers/layout/lifecycle/other helpers unadopted.\n"
        )
        if recognizers:
            header += (
                "# Opt-in: pinned numeric movement and memory-only lookup definitions adopted.\n"
                "# Lazy keymap initialization, Unicode/remap and direct input writers refused.\n"
                "# Options unchanged; remaining recognizers and whole-profile readiness unadopted.\n"
            )
        result = (header + ast.unparse(tree) + "\n").encode()
        auxiliary_names = {f"_{name}_transport" for name, _ in AUXILIARY_SHAPES}
        auxiliary_shapes = tuple((n.name, prep._shape_sha256(n)) for n in ast.parse(result).body
                                 if type(n) is ast.FunctionDef and n.name in auxiliary_names)
        return SelectedArtifact(result, hashlib.sha256(result).hexdigest(),
                                artifact.provenance,
                                (*SELECTED_SHAPES, *AUXILIARY_SHAPES, *additional_shapes),
                                auxiliary_shapes)
    except (SyntaxError, UnicodeError) as error:
        raise transport.ExtractionError("invalid selected source") from error


def rewrite_selected(source: bytes) -> SelectedArtifact:
    """Emit the original fifteen pinned definitions, with movement still refused.

    No path/pin override, imports or execution. The owner supplies memory and pure
    dependencies without executing the whole original module.
    """
    return _rewrite_selected(source)


def rewrite_recognizers(source: bytes) -> SelectedArtifact:
    """Explicitly emit selected definitions plus nine pinned memory-only helpers.

    Uses the same owner mutation/assignment gates; no runtime binding or readiness
    change. Owner-verified keymap/geometry/codes must already exist. Resolved
    numeric symbols, chords, rotation and both press policies are retained;
    unresolved Unicode and lazy keymap initialization refuse without callbacks.
    Remaining icon/slide/timer dependencies are NOT adopted. No I/O occurs here.
    """
    return _rewrite_selected(source, recognizers=True)
