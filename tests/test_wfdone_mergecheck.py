#!/usr/bin/env python3
"""Integration test for the fresh-merge-check enforcement in `wf done`.

The DONE gate now refuses a code task whose merge into current origin/main is unproven. These tests drive
`cmd_done` with the graph readers and the git base-sha resolver stubbed on the loaded module, so the wiring
is exercised (which inputs the gate fetches, how it reacts, what it records) without a live Neo4j or a repo.
The pure decision is covered separately in test_wfgate.py; this proves cmd_done uses it correctly.

Run with: python3 tests/test_wfdone_mergecheck.py
"""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402

HEAD = "f1be6d357d093e71bac0cb244b9a9e4d5c48046c"
OLD = "0000000000000000000000000000000000000000"
BR = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
BR2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


class TestDoneMergeCheckEnforcement(unittest.TestCase):
    def setUp(self):
        # A task that satisfies every OTHER DONE requirement, so only the merge-check rule is under test.
        self._patch("_require_container", lambda: True)
        self._patch("_fetch_task", lambda tid: {"state": "IN_REVIEW", "implementerModel": "claude-opus-4-8",
                                                 "highRisk": ""})
        self._patch("_fetch_children", self._children)
        self._patch("_fetch_reviews", lambda tid: [
            {"id": "r1", "verdict": "pass", "reviewer": "claude-sonnet-5-5",
             "implementerModel": "", "at": "2026-12-15T10:00:00"}])
        self.transitions = []
        self._patch("_transition", lambda tid, to: (self.transitions.append((tid, to)) or (True, "ok")))
        self.evidence = []
        self._patch("_merge_node", lambda label, nid, props: (self.evidence.append((label, props)) or (True, "")))
        self._patch("_merge_rel", lambda *a: (True, ""))

    def _patch(self, name, fn):
        original = getattr(wf, name)
        self.addCleanup(setattr, wf, name, original)
        setattr(wf, name, fn)

    @staticmethod
    def _children(task_id, label, rel, extra_cols=""):
        if label == "AcceptanceCriterion":
            return [{"id": "c1", "text": "the thing", "kind": "artifact"}]
        if label == "Evidence":
            return [{"id": "e1", "criterionId": "c1", "kind": "test"}]
        return []

    def _args(self, diff_text, latest_mc, current_base, current_branch=None, allow_stale=False, reason=None):
        self._patch("_fetch_latest_merge_check", lambda tid: latest_mc)
        branch_ref = latest_mc.get("branch") if latest_mc else None

        def ref_sha(ref, repo):
            if ref == "origin/main":
                return current_base
            if branch_ref and ref == branch_ref:
                return current_branch
            return None
        self._patch("_current_ref_sha", ref_sha)
        path = os.path.join(tempfile.mkdtemp(prefix="wf-done-"), "d.diff")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(diff_text)
        self.addCleanup(os.remove, path)
        return argparse.Namespace(
            task="t1", diff_file=path, allow_markers=False, allow_external_dissent=False,
            allow_stale_merge=allow_stale, bigger_threshold=150, base="origin/main", repo=None, reason=reason)

    def _run(self, args):
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = wf.cmd_done(args)
        return code, err.getvalue() + out.getvalue()

    CODE_DIFF = "+++ b/x.py\n+print('ok')\n"

    def _pass_row(self, base=HEAD, branch_sha=BR):
        return {"verdict": "pass", "baseSha": base, "branchSha": branch_sha, "branch": "feat/x"}

    def test_refuses_with_no_merge_check_recorded(self):
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=None, current_base=HEAD))
        self.assertEqual(code, 1)
        self.assertIn("no merge-check", text)
        self.assertEqual(self.transitions, [])

    def test_refuses_a_stale_pass(self):
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=self._pass_row(base=OLD),
                                          current_base=HEAD, current_branch=BR))
        self.assertEqual(code, 1)
        self.assertIn("stale", text)
        self.assertEqual(self.transitions, [])

    def test_refuses_when_the_branch_moved_after_the_pass(self):
        # Base unchanged, but a commit landed on the branch after the check, so the branch sha no longer matches.
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=self._pass_row(),
                                          current_base=HEAD, current_branch=BR2))
        self.assertEqual(code, 1)
        self.assertIn("branch moved", text)
        self.assertEqual(self.transitions, [])

    def test_passes_with_a_fresh_pass(self):
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=self._pass_row(),
                                          current_base=HEAD, current_branch=BR))
        self.assertEqual(code, 0, text)
        self.assertEqual(self.transitions, [("t1", "DONE")])

    def test_empty_diff_needs_no_merge_check(self):
        # An ops or no-branch task has nothing to merge, so DONE proceeds with no recorded merge-check.
        code, text = self._run(self._args("", latest_mc=None, current_base=None))
        self.assertEqual(code, 0, text)
        self.assertEqual(self.transitions, [("t1", "DONE")])
        self.assertIn("no merge-check needed", text)

    def test_waiver_passes_and_records_the_waiver(self):
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=None, current_base=HEAD,
                                          allow_stale=True, reason="hotfix cherry-picked straight to main"))
        self.assertEqual(code, 0, text)
        self.assertEqual(self.transitions, [("t1", "DONE")])
        waivers = [p for label, p in self.evidence
                   if label == "Evidence" and "merge-check WAIVED" in p.get("ref", "")]
        self.assertEqual(len(waivers), 1)

    def test_waiver_requires_a_reason(self):
        code, text = self._run(self._args(self.CODE_DIFF, latest_mc=None, current_base=HEAD,
                                          allow_stale=True, reason=None))
        self.assertEqual(code, 1)
        self.assertIn("--allow-stale-merge requires --reason", text)
        self.assertEqual(self.transitions, [])


if __name__ == "__main__":
    unittest.main()
