import ast
import unittest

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
