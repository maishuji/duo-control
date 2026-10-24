"""In-memory GPL-v2 selected-source rewrite, NOT a deployable driver.

Only the pinned transport, key press/release, legacy slot resets and touch listener
are emitted. No imports, initialization, settings, installer or execution API.
The listener retains recognition/coordinate logic, but refuses unadopted idle,
brightness, slide binding and move-to-another-key paths. Its external recognizer,
layout and timer dependencies still belong to the owner; this is NOT their
adoption or permission to execute the original module to obtain them.

Config/pollers/lifecycle/keymap listeners and the remaining source helpers are
not adopted. ControlledDriver consequently never asserts whole-source ownership
or MODE3 readiness. In particular do not load this into the installed driver.
"""

import ast
import copy
from dataclasses import dataclass
import hashlib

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
_REFUSED_CALLS = {
    "cancel_idle_numpad", "increase_brightness",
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


def _selected(tree):
    expected = dict(SELECTED_SHAPES)
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in expected:
            if (type(node) is not ast.FunctionDef or node not in tree.body or node.name in found
                    or prep._shape_sha256(node) != expected[node.name]):
                raise transport.ExtractionError("selected definition identity/shape mismatch")
            if node.decorator_list or node.returns or any(arg.annotation for arg in node.args.args):
                raise transport.ExtractionError("selected definition-time effects refused")
            found[node.name] = copy.deepcopy(node)
    if found.keys() != expected.keys():
        raise transport.ExtractionError("missing selected definitions")
    return found


def rewrite_selected(source: bytes) -> SelectedArtifact:
    """Verify exact original and emit ONLY selected rewritten definitions as bytes.

    No path/pin override or execution hook. Source drift fails closed. The emitted
    nine definitions require an explicit `_controlled` binding and owner-supplied
    memory/pure dependencies; acquiring those by executing the whole driver is
    forbidden. Ordinary tests independently repin synthetic originals internally.
    """
    if (type(source) is not bytes or len(source) > prep.MAX_SOURCE_BYTES
            or hashlib.sha256(source).hexdigest() != SOURCE_SHA256):
        raise transport.ExtractionError("selected source SHA-256 identity mismatch")
    try:
        functions = _selected(ast.parse(source.decode("utf-8")))
        artifact = transport.extract_transport(source)
        rewrite = _SelectedRewrite()
        for name, function in functions.items():
            if name == "listen_touchpad_events":
                loops = [n for n in ast.walk(function) if isinstance(n, ast.For)
                         and ast.dump(n.iter) == ast.dump(ast.parse("d_t.events()", mode="eval").body)]
                if len(loops) != 1:
                    raise transport.ExtractionError("expected one real selected-device event loop")
                loop = loops[0]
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
                functions[name] = function
        if rewrite.gesture_arguments != [False, True, False, False] or rewrite.sends < 2:
            raise transport.ExtractionError("selected gesture/emission sites changed")
        tree = ast.fix_missing_locations(ast.Module(
            body=ast.parse(artifact.source_bytes).body + list(functions.values()), type_ignores=[]))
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
            "# NOT deployable: config/pollers/idle/lifecycle/other helpers unadopted.\n"
        )
        result = (header + ast.unparse(tree) + "\n").encode()
        return SelectedArtifact(result, hashlib.sha256(result).hexdigest(),
                                artifact.provenance, SELECTED_SHAPES)
    except (SyntaxError, UnicodeError) as error:
        raise transport.ExtractionError("invalid selected source") from error
