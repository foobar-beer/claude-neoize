#!/usr/bin/env python3
"""Unit tests for the wf CLI help and unknown-command handling.

These paths are pure: they never touch the graph, so they run without a container. The module is loaded by
path because the CLI file is named `wf` with no .py extension.
"""
import contextlib
import io
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402


def _run(argv):
    """Run wf.main(argv), returning (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = wf.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestGroups(unittest.TestCase):
    def test_groups_cover_every_command_exactly(self):
        _, sub = wf.build_parser()
        commands = set(sub.choices)
        grouped = [n for _, names in wf._COMMAND_GROUPS for n in names]
        self.assertEqual(len(grouped), len(set(grouped)), "a command is listed in two groups")
        self.assertEqual(set(grouped), commands,
                         f"ungrouped={commands - set(grouped)} stale={set(grouped) - commands}")

    def test_overview_names_every_command(self):
        _, sub = wf.build_parser()
        text = wf._overview_text(sub)
        for name in sub.choices:
            self.assertIn(name, text, f"'{name}' missing from the overview")

    def test_overview_prose_is_clean(self):
        _, sub = wf.build_parser()
        text = wf._overview_text(sub)
        self.assertNotIn("—", text, "em dash in help prose")
        self.assertNotIn("–", text, "en dash in help prose")
        self.assertNotIn(", and ", text, "comma before and in help prose")


class TestParserChoices(unittest.TestCase):
    """The CLI's accepted values are read from the schema, so wf evidence and wf escalate expose the new
    kinds and the awaiting-owner option without a second hardcoded list to drift."""
    def _choices(self, name, dest):
        _, sub = wf.build_parser()
        for action in sub.choices[name]._actions:
            if action.dest == dest:
                return action.choices
        return None

    def test_evidence_kind_offers_review_and_screenshot(self):
        kinds = self._choices("evidence", "kind")
        self.assertIn("review", kinds)
        self.assertIn("screenshot", kinds)
        for old in ("command", "artifact", "diff", "test", "manual"):
            self.assertIn(old, kinds, old)

    def test_escalate_has_criterion_option(self):
        _, sub = wf.build_parser()
        dests = {a.dest for a in sub.choices["escalate"]._actions}
        self.assertIn("criterion", dests)


class TestHelpCommand(unittest.TestCase):
    def test_help_prints_overview(self):
        code, out, _ = _run(["help"])
        self.assertEqual(code, 0)
        self.assertIn("work-state CLI", out)
        self.assertIn("Task lifecycle", out)

    def test_bare_matches_help(self):
        _, bare, _ = _run([])
        _, viahelp, _ = _run(["help"])
        self.assertEqual(bare, viahelp)
        self.assertNotEqual(bare, "")

    def test_top_help_flag_prints_overview(self):
        code, out, _ = _run(["-h"])
        self.assertEqual(code, 0)
        self.assertIn("work-state CLI", out)

    def test_help_topic_prints_command_detail(self):
        code, out, _ = _run(["help", "done"])
        self.assertEqual(code, 0)
        self.assertIn("wf done", out)
        self.assertIn("--diff-file", out)

    def test_help_unknown_topic(self):
        code, _, err = _run(["help", "nosuch"])
        self.assertEqual(code, 2)
        self.assertIn("no command 'nosuch'", err)


class TestUnknownCommand(unittest.TestCase):
    def test_unknown_command_is_friendly(self):
        code, _, err = _run(["frobnicate"])
        self.assertEqual(code, 2)
        self.assertIn("unknown command 'frobnicate'", err)
        self.assertIn("wf help", err)
        self.assertNotIn("invalid choice", err)

    def test_unknown_command_suggests_near_match(self):
        code, _, err = _run(["statuss"])
        self.assertEqual(code, 2)
        self.assertIn("did you mean", err)
        self.assertIn("status", err)

    def test_valid_command_is_not_hijacked(self):
        # A known command with a missing required arg still reaches argparse's own error, not the
        # unknown-command branch. argparse exits via SystemExit(2) here.
        with self.assertRaises(SystemExit) as ctx:
            _run(["done"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
