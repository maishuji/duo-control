"""Strict AST gate for the three pinned legacy observation pollers.

This module only rewrites bytes in memory. It never imports or executes the
upstream driver, writes a candidate, or starts a service. The owner startup hook
must return True only after the selected producer has actually started; False
preserves legacy behavior. A missing/raising hook fails startup before legacy
poller launch.
"""

import ast
import hashlib

from .prepare_driver import MAX_SOURCE_BYTES, SOURCE_SHA256

POLLERS = frozenset({
    "check_system_numlock_status",
    "check_touchpad_status_endless_cycle",
    "check_numpad_automatical_disable_or_idle_due_inactivity",
})
OWNER_HOOK_NAME = "_start_selected_observation_owner"
_OWNER_HOOK = OWNER_HOOK_NAME
_ACTIVE_NAME = "_controlled_observation_owner_active"


class PollerGateError(ValueError):
    """The source identity or legacy poller launch structure was not reviewed."""


def _thread_target(statement):
    if (type(statement) is not ast.Assign or len(statement.targets) != 1
            or type(statement.targets[0]) is not ast.Name):
        return None
    call = statement.value
    if (type(call) is not ast.Call or type(call.func) is not ast.Attribute
            or call.func.attr != "Thread" or type(call.func.value) is not ast.Name
            or call.func.value.id != "threading"):
        return None
    targets = [keyword.value.id for keyword in call.keywords
               if keyword.arg == "target" and type(keyword.value) is ast.Name]
    return targets[0] if len(targets) == 1 else None


def _is_launch_tail(statements, variable):
    expected = (
        ast.parse(f"{variable}.daemon = True").body[0],
        ast.parse(f"threads.append({variable})").body[0],
        ast.parse(f"{variable}.start()").body[0],
    )
    return len(statements) >= 3 and all(
        ast.dump(actual) == ast.dump(wanted)
        for actual, wanted in zip(statements[:3], expected)
    )


def _wrap_nested_launches(statement, counts):
    """Wrap reviewed contiguous thread-start sequences in this statement tree."""
    for field, value in ast.iter_fields(statement):
        if isinstance(value, ast.AST):
            _wrap_nested_launches(value, counts)
            continue
        if not isinstance(value, list):
            continue
        rewritten = []
        index = 0
        while index < len(value):
            current = value[index]
            target = _thread_target(current) if isinstance(current, ast.stmt) else None
            if target in POLLERS:
                if counts[target] != 0 or not _is_launch_tail(value[index + 1:], value[index].targets[0].id):
                    raise PollerGateError(f"unexpected or duplicate startup for {target}")
                counts[target] += 1
                group = value[index:index + 4]
                rewritten.append(ast.If(
                    test=ast.UnaryOp(op=ast.Not(), operand=ast.Name(id=_ACTIVE_NAME, ctx=ast.Load())),
                    body=group,
                    orelse=[],
                ))
                index += 4
                continue
            if isinstance(current, ast.stmt):
                _wrap_nested_launches(current, counts)
            rewritten.append(current)
            index += 1
        setattr(statement, field, rewritten)


def _contains_pollers(statement):
    return any(_thread_target(node) in POLLERS for node in ast.walk(statement)
               if isinstance(node, ast.stmt))


def _rewrite_tree(tree: ast.Module) -> ast.Module:
    if type(tree) is not ast.Module:
        raise TypeError("parsed Python module required")
    counts = {name: 0 for name in POLLERS}
    candidates = [node for node in tree.body if isinstance(node, ast.Try)
                  and any(_contains_pollers(child) for child in node.body)]
    if len(candidates) != 1:
        raise PollerGateError("expected one top-level startup try containing legacy pollers")
    startup = candidates[0]
    first_index = next((index for index, item in enumerate(startup.body)
                        if _contains_pollers(item)), None)
    if first_index is None:
        raise PollerGateError("legacy poller startup block missing")
    _wrap_nested_launches(startup, counts)
    if counts != {name: 1 for name in POLLERS}:
        raise PollerGateError("each reviewed legacy poller must have exactly one startup")

    hook = ast.Assign(
        targets=[ast.Name(id=_ACTIVE_NAME, ctx=ast.Store())],
        value=ast.Call(func=ast.Name(id=_OWNER_HOOK, ctx=ast.Load()), args=[], keywords=[]),
    )
    validate_hook = ast.If(
        test=ast.Compare(
            left=ast.Call(func=ast.Name(id="type", ctx=ast.Load()),
                          args=[ast.Name(id=_ACTIVE_NAME, ctx=ast.Load())], keywords=[]),
            ops=[ast.IsNot()], comparators=[ast.Name(id="bool", ctx=ast.Load())],
        ),
        body=[ast.Raise(exc=ast.Call(func=ast.Name(id="RuntimeError", ctx=ast.Load()),
                                    args=[ast.Constant("selected observation startup must return bool")],
                                    keywords=[]), cause=None)],
        orelse=[],
    )
    startup.body[first_index:first_index] = [hook, validate_hook]
    result_tree = ast.fix_missing_locations(tree)
    try:
        compile(result_tree, "<gated pinned NumberPad source>", "exec")
    except SyntaxError as error:
        raise PollerGateError("gated source failed syntax validation") from error
    return result_tree


def rewrite_observation_poller_gate(source: bytes) -> bytes:
    """Return exact-pin source bytes with selected-owner-gated legacy poller starts.

    The rewritten startup calls `_start_selected_observation_owner()` once before
    the first poller launch. True means the selected owner is established and all
    three legacy starts are skipped; False allows all three legacy starts. The
    source is compiled for syntax validation only, never executed.
    """
    if (type(source) is not bytes or len(source) > MAX_SOURCE_BYTES
            or hashlib.sha256(source).hexdigest() != SOURCE_SHA256):
        raise PollerGateError("installed source SHA-256 identity mismatch")
    try:
        tree = ast.parse(source.decode("utf-8"))
        result_tree = _rewrite_tree(tree)
        return (ast.unparse(result_tree) + "\n").encode()
    except (SyntaxError, UnicodeError) as error:
        raise PollerGateError("pinned or gated source is invalid") from error
