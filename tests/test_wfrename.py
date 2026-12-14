#!/usr/bin/env python3
"""Unit tests for `wf rename-product`: the sanctioned in-place relabel of a product's work-state.

No graph or docker is needed. nl.cypher is stubbed by a small in-memory FakeGraph that answers the three
query shapes the command uses (read source ids, detect target collisions, relabel in place) and the real
nl.rows parses the plain-format text the fake returns, so the command's own parsing stays in the loop. The
module is loaded by path because the CLI file is named `wf` with no .py extension.

Run with: python3 tests/test_wfrename.py
"""
import contextlib
import io
import os
import re
import sys
import types
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402


def _plain(ids):
    """A cypher-shell --format plain result for a single `id` column, which the real nl.rows parses."""
    lines = ["id"] + [f'"{i}"' for i in ids]
    return "\n".join(lines)


class FakeGraph:
    """An in-memory stand-in for the graph: label -> product -> set of ids. It interprets the exact query
    shapes cmd_rename_product issues and records every relabel write, so a test can assert that a refusal
    wrote nothing."""

    def __init__(self, nodes):
        self.nodes = {lbl: {p: set(ids) for p, ids in by_p.items()} for lbl, by_p in nodes.items()}
        self.set_calls = []

    def ids(self, label, product):
        return self.nodes.get(label, {}).get(product, set())

    def cypher(self, query, params=None):
        params = params or {}
        label = re.search(r"\(n:(\w+)\)", query).group(1)
        if "SET n.product" in query:
            src, dst = params["src"], params["dst"]
            moving = set(self.ids(label, src))
            self.nodes.setdefault(label, {}).setdefault(dst, set()).update(moving)
            self.nodes[label][src] = set()
            self.set_calls.append((label, len(moving)))
            return True, ""
        if "AND n.id IN $ids" in query:
            dst, wanted = params["dst"], set(params["ids"])
            return True, _plain(sorted(self.ids(label, dst) & wanted))
        return True, _plain(sorted(self.ids(label, params["src"])))


class RenameProductBase(unittest.TestCase):
    def setUp(self):
        self._is_running = wf.nl.is_running
        self._cypher = wf.nl.cypher
        wf.nl.is_running = lambda *a, **k: True

    def tearDown(self):
        wf.nl.is_running = self._is_running
        wf.nl.cypher = self._cypher

    def _run(self, graph, src, dst):
        wf.nl.cypher = graph.cypher
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wf.cmd_rename_product(types.SimpleNamespace(src=src, dst=dst))
        return code, out.getvalue(), err.getvalue()


class TestHappyPath(RenameProductBase):
    def test_relabels_every_node_kind_and_leaves_src_empty(self):
        g = FakeGraph({
            "Stream": {"src": {"s1"}},
            "Task": {"src": {"t1", "t2", "t3"}},
            "AcceptanceCriterion": {"src": {"c1", "c2"}},
            "Evidence": {"src": {"e1"}},
            "Review": {"src": {"r1"}},
        })
        before_total = sum(len(g.ids(l, "src")) for l in wf.WORKSTATE_LABELS)
        code, out, err = self._run(g, "src", "dst")
        self.assertEqual(code, 0, err)
        # every source node now lives under the target, none under the source
        for label in wf.WORKSTATE_LABELS:
            self.assertEqual(g.ids(label, "src"), set(), f"{label} left under src")
        self.assertEqual(g.ids("Task", "dst"), {"t1", "t2", "t3"})
        self.assertEqual(g.ids("Stream", "dst"), {"s1"})
        self.assertEqual(g.ids("Evidence", "dst"), {"e1"})
        # the total moved is reported and matches what existed
        moved_total = sum(n for _, n in g.set_calls)
        self.assertEqual(moved_total, before_total)
        self.assertIn(f"({before_total} nodes)", out)
        self.assertIn("src -> dst", out)

    def test_rerun_after_rename_moves_nothing(self):
        g = FakeGraph({"Task": {"src": {"t1"}}})
        self._run(g, "src", "dst")
        g.set_calls.clear()
        code, out, _ = self._run(g, "src", "dst")
        self.assertEqual(code, 0)
        self.assertEqual(g.set_calls, [])
        self.assertIn("no work-state nodes under product 'src'", out)

    def test_reverse_rename_undoes_it(self):
        g = FakeGraph({"Task": {"src": {"t1", "t2"}}, "Stream": {"src": {"s1"}}})
        self._run(g, "src", "dst")
        code, _, err = self._run(g, "dst", "src")
        self.assertEqual(code, 0, err)
        self.assertEqual(g.ids("Task", "src"), {"t1", "t2"})
        self.assertEqual(g.ids("Stream", "src"), {"s1"})
        self.assertEqual(g.ids("Task", "dst"), set())


class TestCollision(RenameProductBase):
    def test_id_collision_is_refused_and_writes_nothing(self):
        g = FakeGraph({
            "Task": {"src": {"t1", "t2"}, "dst": {"t1"}},  # t1 clashes
            "Stream": {"src": {"s1"}},
        })
        code, out, err = self._run(g, "src", "dst")
        self.assertEqual(code, 1)
        # nothing was relabelled
        self.assertEqual(g.set_calls, [])
        self.assertEqual(g.ids("Task", "src"), {"t1", "t2"})
        self.assertEqual(g.ids("Stream", "src"), {"s1"})
        # the clashing id is named per label
        self.assertIn("refused", err)
        self.assertIn("Task", err)
        self.assertIn("t1", err)
        # a non-clashing id is not falsely reported
        self.assertNotIn("t2", err)


class TestEmptySource(RenameProductBase):
    def test_empty_source_is_a_clean_no_op(self):
        g = FakeGraph({"Task": {"other": {"t1"}}})  # nothing under 'src'
        code, out, err = self._run(g, "src", "dst")
        self.assertEqual(code, 0)
        self.assertEqual(g.set_calls, [])
        self.assertIn("no work-state nodes under product 'src'", out)
        self.assertEqual(g.ids("Task", "other"), {"t1"})  # untouched


class TestSameProduct(RenameProductBase):
    def test_from_equals_to_is_rejected(self):
        g = FakeGraph({"Task": {"src": {"t1"}}})
        code, _, err = self._run(g, "src", "src")
        self.assertEqual(code, 1)
        self.assertEqual(g.set_calls, [])
        self.assertIn("same product", err)


if __name__ == "__main__":
    unittest.main()
