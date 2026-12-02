import ast
import unittest
from types import SimpleNamespace

from integrations.numberpad.observation_poller_gate import (
    POLLERS,
    PollerGateError,
    _rewrite_tree,
    rewrite_observation_poller_gate,
)
from integrations.numberpad.prepare_driver import SOURCE_SHA256


class ObservationPollerGateTests(unittest.TestCase):
    def source(self, *, include_all=True, malformed=False):
        targets = tuple(sorted(POLLERS)) if include_all else tuple(sorted(POLLERS))[:-1]
        launches = []
        for index, target in enumerate(targets):
            variable = f"worker_{index}"
            tail = (f"    {variable}.daemon = True\n"
                    f"    threads.append({variable})\n"
                    f"    {variable}.start()\n")
            if malformed and index == 0:
                tail = f"    {variable}.start()\n"
            launches.append(
                f"    {variable} = threading.Thread(target={target})\n{tail}"
            )
        block = "try:\n    initialize()\n" + "".join(launches) + "except Exception:\n    raise\n"
        return block.encode()

    def test_rewrites_each_exact_thread_start_behind_one_selected_owner_hook(self):
        tree = _rewrite_tree(ast.parse(self.source().decode()))
        starts = [node for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "start"]
        self.assertEqual(len(starts), len(POLLERS))
        guarded = [node for node in ast.walk(tree) if isinstance(node, ast.If)
                   and isinstance(node.test, ast.UnaryOp)
                   and isinstance(node.test.op, ast.Not)
                   and isinstance(node.test.operand, ast.Name)
                   and node.test.operand.id == "_controlled_observation_owner_active"]
        self.assertEqual(len(guarded), len(POLLERS))
        hooks = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == "_start_selected_observation_owner"]
        self.assertEqual(len(hooks), 1)

    def execute_fixture(self, owner_result):
        starts = []
        calls = []
        class Worker:
            def __init__(self, *, target):
                self.target = target
                self.daemon = False
            def start(self):
                starts.append(self.target.__name__)
        namespace = {
            "threading": SimpleNamespace(Thread=Worker),
            "threads": [],
            "initialize": lambda: None,
            "_start_selected_observation_owner": lambda: calls.append("owner") or owner_result,
        }
        for target in POLLERS:
            def target_function():
                return None
            target_function.__name__ = target
            namespace[target] = target_function
        tree = _rewrite_tree(ast.parse(self.source().decode()))
        exec(compile(tree, "<synthetic poller gate>", "exec"), namespace)
        return calls, starts

    def test_true_owner_suppresses_all_legacy_threads(self):
        calls, starts = self.execute_fixture(True)
        self.assertEqual(calls, ["owner"])
        self.assertEqual(starts, [])

    def test_false_owner_preserves_all_three_legacy_threads(self):
        calls, starts = self.execute_fixture(False)
        self.assertEqual(calls, ["owner"])
        self.assertCountEqual(starts, POLLERS)

    def test_non_boolean_owner_result_fails_before_any_legacy_thread(self):
        with self.assertRaises(RuntimeError):
            self.execute_fixture(None)

    def test_rejects_missing_duplicate_or_unreviewed_launch_shapes(self):
        with self.assertRaises(PollerGateError):
            _rewrite_tree(ast.parse(self.source(include_all=False).decode()))
        with self.assertRaises(PollerGateError):
            _rewrite_tree(ast.parse(self.source(malformed=True).decode()))
        duplicate = self.source() + self.source()
        with self.assertRaises(PollerGateError):
            _rewrite_tree(ast.parse(duplicate.decode()))

    def test_public_rewrite_refuses_anything_except_the_exact_pinned_source(self):
        self.assertEqual(len(SOURCE_SHA256), 64)
        with self.assertRaises(PollerGateError):
            rewrite_observation_poller_gate(b"try:\n pass\n")


if __name__ == "__main__":
    unittest.main()
