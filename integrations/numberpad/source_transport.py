"""Extract concrete transport definitions from one pinned original, in memory.

This is a transport-only source-adoption slice, NOT whole-source adoption. Legacy
entrypoints remain unmodified. Nothing here imports/executes the driver, loads
settings, reads files, publishes candidates, binds callbacks, or deploys code.
The returned derivative remains under upstream GPL version 2, not this project's
license. Owner-side synchronization, input lifetime and all-producer adoption
are still required by driver_adapter; extraction establishes none of those.
"""

import ast
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib

from . import prepare_driver as prep

# Do not automatically adopt a new upstream default if the preparer's pin changes.
SOURCE_SHA256 = "c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f"
ORIGINAL_SHAPES = (
    *prep.FUNCTION_SHAPES.items(),
    ("deactivate_numpad", "e0bfd8e87b0e708ede98b702f9c916900b8ecd7cd35453b040713565021c5f8f"),
)
# Shape pins, rather than unparse byte pins, retain prep's reviewed Python
# 3.11/3.12/3.13 normalization while refusing future transformation drift.
_PREPARED_SHAPES = (
    ("send_value_to_touchpad_via_i2c", "ebaab0ffd42d12a3abb61fe160d172b2f7292eca7407b8259451a7404df99a5d"),
    ("activate_numpad", "b7eb96a1ae9be3b871c602d1b4a42181ca7be3cd1e36bddfe8dc46fa1071bdeb"),
    ("cancel_idle_numpad", "dfbe907d40e5a218f7b02c886348a2d8ccd57ca70b593da1ee362b0bb11e1e3b"),
    ORIGINAL_SHAPES[-1],
)
_RENAMES = {
    "send_value_to_touchpad_via_i2c": "_send_transport",
    "activate_numpad": "enable_transport",
    "deactivate_numpad": "disable_transport",
}


class ExtractionError(ValueError):
    """Source identity or a reviewed extraction invariant was not satisfied."""


@dataclass(frozen=True, slots=True)
class Provenance:
    """Immutable identities of the original, prepared and extracted derivative.

    Identity pins establish byte/AST correspondence, not a live-checkout claim or
    permission to deploy. license_sha256 identifies upstream's GPL text; this
    API neither reads nor bundles that text. Redistribution must accompany it
    with the upstream license and applicable notices.
    """

    upstream_commit: str
    source_sha256: str
    prepared_sha256: str
    license: str
    license_sha256: str
    original_function_shapes: tuple[tuple[str, str], ...]
    extracted_function_shapes: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class TransportArtifact:
    """Inert GPL derivative bytes, not installed hooks or a deployment artifact.

    The module contains only _send_transport(value), enable_transport() and
    disable_transport(). Dependencies are the reviewed SMBus/i2c_msg, device_id,
    device_addr, log and brightness-policy names from the original. No import or
    top-level initialization is emitted. The owner must supply those dependencies
    in its controlled driver lifetime; there is deliberately no execution API.
    """

    source_bytes: bytes
    sha256: str
    provenance: Provenance


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _definition(function, arguments):
    args = function.args
    if (function.decorator_list or function.returns is not None
            or function.type_comment is not None
            or getattr(function, "type_params", [])
            or args.posonlyargs or args.kwonlyargs or args.defaults or args.kw_defaults
            or args.vararg is not None or args.kwarg is not None
            or [arg.arg for arg in args.args] != arguments
            or any(arg.annotation is not None or arg.type_comment is not None
                   for arg in args.args)):
        raise ExtractionError(f"unsafe definition metadata/signature: {function.name}")


def _reviewed_functions(tree, shapes):
    expected = dict(shapes)
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in expected:
            if type(node) is not ast.FunctionDef or node not in tree.body or node.name in found:
                raise ExtractionError("expected unique synchronous top-level definitions")
            found[node.name] = node
    if found.keys() != expected.keys():
        raise ExtractionError("missing expected function definitions")
    for name, function in found.items():
        if prep._shape_sha256(function) != expected[name]:
            raise ExtractionError(f"unexpected reviewed AST shape: {name}")
        _definition(function, ["value"] if name == "send_value_to_touchpad_via_i2c" else [])
    return found


class _RenameSend(ast.NodeTransformer):
    def visit_Name(self, node):
        if node.id == "send_value_to_touchpad_via_i2c":
            node.id = "_send_transport"
        return node


def _standalone(tree):
    """Validate the closed dependency surface in addition to original shape pins."""
    expected = ["_send_transport", "enable_transport", "disable_transport"]
    if len(tree.body) != 3 or any(type(node) is not ast.FunctionDef for node in tree.body):
        raise ExtractionError("expected only three standalone definitions")
    if [node.name for node in tree.body] != expected:
        raise ExtractionError("unexpected extracted entrypoints")
    for function in tree.body:
        _definition(function, ["value"] if function.name == "_send_transport" else [])
    allowed_names = {
        "SMBus", "i2c_msg", "device_id", "device_addr", "log", "value", "bus",
        "data", "msg", "int", "len", "Exception", "NameError", "LookupError",
        "TypeError", "ValueError", "e", "brightness", "backlight_levels",
        "default_backlight_level", "top_left_icon_brightness_func_disabled",
        prep.OPTIONAL_VALUE, "_send_transport",
    }
    allowed_attributes = {("log", "error"), ("i2c_msg", "write"), ("bus", "i2c_rdwr")}
    allowed_calls = {"SMBus", "int", "len", "ValueError", "_send_transport"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal,
                             ast.ClassDef, ast.AsyncFunctionDef, ast.Lambda)):
            raise ExtractionError("forbidden standalone construct")
        if isinstance(node, ast.FunctionDef) and node not in tree.body:
            raise ExtractionError("nested definitions are not transport")
        if isinstance(node, ast.Name):
            if node.id not in allowed_names:
                raise ExtractionError(f"unexpected transport dependency: {node.id}")
            if isinstance(node.ctx, (ast.Store, ast.Del)) and node.id not in {
                "data", "msg", "bus", prep.OPTIONAL_VALUE,
            }:
                raise ExtractionError(f"unexpected transport assignment: {node.id}")
        if isinstance(node, ast.Attribute):
            if (type(node.value) is not ast.Name
                    or (node.value.id, node.attr) not in allowed_attributes
                    or not isinstance(node.ctx, ast.Load)):
                raise ExtractionError("unexpected transport attribute")
        if isinstance(node, ast.Call):
            if not ((type(node.func) is ast.Name and node.func.id in allowed_calls)
                    or type(node.func) is ast.Attribute):
                raise ExtractionError("unexpected transport call")


def _extract(source):
    if type(source) is not bytes or len(source) > prep.MAX_SOURCE_BYTES:
        raise ExtractionError("source must be bounded immutable bytes")
    if _digest(source) != SOURCE_SHA256:
        raise ExtractionError("original source SHA-256 identity mismatch")
    original = _reviewed_functions(ast.parse(source.decode("utf-8")), ORIGINAL_SHAPES)
    prepared = prep.transform(source)
    changed = _reviewed_functions(ast.parse(prepared), _PREPARED_SHAPES)
    sender = copy.deepcopy(changed["send_value_to_touchpad_via_i2c"])
    enable = copy.deepcopy(changed["activate_numpad"])
    disable = copy.deepcopy(changed["deactivate_numpad"])

    # These positions are reviewed against the original pins AND prep.transform:
    # send: global, try (now re-raising); enable: global, pointer, optional local,
    # brightness selection, unlock, enable, optional send, config; disable:
    # global, pointer/ungrab/tapping branch, disable send, config.
    if (len(sender.body) != 2 or type(sender.body[0]) is not ast.Global
            or len(enable.body) != 8 or type(enable.body[0]) is not ast.Global
            or len(disable.body) != 4 or type(disable.body[0]) is not ast.Global):
        raise ExtractionError("unexpected prepared extraction shape")
    if ast.dump(changed["deactivate_numpad"]) != ast.dump(original["deactivate_numpad"]):
        raise ExtractionError("preparation unexpectedly changed deactivate shape")
    sender.body = sender.body[1:]
    enable.body = enable.body[2:7]
    disable.body = disable.body[2:3]
    for function in (sender, enable, disable):
        function.name = _RENAMES[function.name]
        _RenameSend().visit(function)
    module = ast.fix_missing_locations(ast.Module(body=[sender, enable, disable], type_ignores=[]))
    _standalone(module)
    modified = datetime.now(timezone.utc).date().isoformat()
    header = (
        f"# Modified {modified} by rust-cli-tool: transport-only extraction.\n"
        "# Derivative of asus-linux-drivers/asus-numberpad-driver under upstream GPL version 2.\n"
        "# Not relicensed under the surrounding project's license.\n"
        f"# Upstream commit: {prep.UPSTREAM_COMMIT}\n"
        "# https://github.com/asus-linux-drivers/asus-numberpad-driver\n"
        f"# Original SHA-256: {SOURCE_SHA256}\n"
        f"# Upstream LICENSE.md SHA-256: {prep.LICENSE_SHA256}\n"
        "# Changes: re-raise transport errors; validate/select brightness before I/O;\n"
        "# extract/rename send and enable/disable; remove all pointer/grab/tapping,\n"
        "# config, mode bookkeeping and global NumLock transition effects.\n"
        "# Extraction NOT whole-source adoption; legacy entrypoints remain unmodified.\n"
        "# Inert in-memory artifact only; NOT deployment-ready.\n"
    )
    extracted = (header + ast.unparse(module) + "\n").encode("utf-8")
    reparsed = ast.parse(extracted)
    if ast.dump(reparsed) != ast.dump(module):
        raise ExtractionError("standalone serialization changed AST")
    compile(reparsed, "<inert source-derived numberpad transport>", "exec")
    provenance = Provenance(
        upstream_commit=prep.UPSTREAM_COMMIT, source_sha256=_digest(source),
        prepared_sha256=_digest(prepared), license="GPL-2.0",
        license_sha256=prep.LICENSE_SHA256, original_function_shapes=ORIGINAL_SHAPES,
        extracted_function_shapes=tuple((node.name, prep._shape_sha256(node)) for node in reparsed.body),
    )
    return TransportArtifact(extracted, _digest(extracted), provenance)


def extract_transport(source: bytes) -> TransportArtifact:
    """Verify the pinned original, apply prep fixes, and return inert transport bytes.

    No path or hash override, callbacks, output/deployment CLI, or execution API.
    Changed identity/shapes/dependencies fail closed, never falling back to legacy
    entrypoints or the unpatched source. Only the emitted definitions may later be
    evaluated by an independently controlled owner; never execute the whole source.
    """
    try:
        return _extract(source)
    except (prep.PreparationError, SyntaxError, UnicodeError) as error:
        raise ExtractionError(f"transport extraction refused: {error}") from error
