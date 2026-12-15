#!/usr/bin/env python3
"""Tests for the MCP work-state surface in scripts/neoize-mcp.

The point: the MCP tool enums must come from the same schema the CLI reads, so there is ONE source for
the evidence and criterion kinds. wf_escalate must pass --criterion through to the same validated path
the CLI uses. These are pure checks on the tool definitions and the argv a tool builds; no graph, no
server loop.
"""
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
import wfschema  # noqa: E402
mcp = SourceFileLoader("neoize_mcp", os.path.join(_SCRIPTS, "neoize-mcp")).load_module()  # noqa: E402


def _tool(name):
    for t in mcp.TOOLS:
        if t["name"] == name:
            return t
    raise AssertionError(f"no MCP tool '{name}'")


class TestMcpEnumsMatchSchema(unittest.TestCase):
    def test_evidence_kind_enum_is_the_schema_enum(self):
        enum = _tool("wf_evidence")["inputSchema"]["properties"]["kind"]["enum"]
        self.assertEqual(enum, wfschema.enum_for("Evidence", "kind"))
        # And it really carries the new kinds, so an MCP client can record them.
        self.assertIn("review", enum)
        self.assertIn("screenshot", enum)

    def test_criterion_kind_enum_is_the_schema_enum(self):
        enum = _tool("wf_criterion")["inputSchema"]["properties"]["kind"]["enum"]
        self.assertEqual(enum, wfschema.enum_for("AcceptanceCriterion", "kind"))

    def test_no_hardcoded_old_evidence_list_survives(self):
        # The old five-kind list must not be hiding as a literal anywhere in the evidence tool.
        enum = _tool("wf_evidence")["inputSchema"]["properties"]["kind"]["enum"]
        self.assertNotEqual(enum, ["command", "artifact", "diff", "test", "manual"])


class TestMcpEscalateCriterion(unittest.TestCase):
    def test_escalate_input_schema_has_criterion(self):
        props = _tool("wf_escalate")["inputSchema"]["properties"]
        self.assertIn("criterion", props)

    def test_escalate_passes_criterion_through(self):
        captured = {}

        def fake_wf(*sub, timeout=120):
            captured["sub"] = list(sub)
            return True, "ok"

        real = mcp._wf
        mcp._wf = fake_wf
        try:
            ok, _ = mcp.tool_wf_escalate(
                {"reason": "a human call", "task": "t1", "criterion": "c1", "by": "agent"})
        finally:
            mcp._wf = real
        self.assertTrue(ok)
        sub = captured["sub"]
        self.assertIn("--criterion", sub)
        self.assertEqual(sub[sub.index("--criterion") + 1], "c1")
        # It still carries the task the criterion is anchored to, which the CLI requires.
        self.assertIn("--task", sub)

    def test_escalate_without_criterion_sends_no_flag(self):
        captured = {}

        def fake_wf(*sub, timeout=120):
            captured["sub"] = list(sub)
            return True, "ok"

        real = mcp._wf
        mcp._wf = fake_wf
        try:
            mcp.tool_wf_escalate({"reason": "a stream call", "stream": "s1"})
        finally:
            mcp._wf = real
        self.assertNotIn("--criterion", captured["sub"])


if __name__ == "__main__":
    unittest.main()
