#!/usr/bin/env python3
"""Unit tests for the pure gate logic (no graph, no docker)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import wfgate  # noqa: E402


class TestScanDiff(unittest.TestCase):
    def test_clean_diff_has_no_findings(self):
        diff = "+++ b/a.py\n+def f():\n+    return 1\n-    return 0\n context line\n"
        self.assertEqual(wfgate.scan_diff(diff), [])

    def test_finds_marker_only_in_added_lines(self):
        diff = ("+++ b/a.py\n"
                "+    # TODO: finish this\n"
                "-    # TODO: this removed one must be ignored\n"
                "     # TODO: this context one must be ignored\n")
        found = wfgate.scan_diff(diff)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][0], "TODO")

    def test_ignores_plusplusplus_header(self):
        self.assertEqual(wfgate.scan_diff("+++ b/TODO.py\n+ok = 1\n"), [])

    def test_phrase_and_symbol_markers(self):
        diff = "+x = 1  # for now\n+@Disabled\n+val = stub()\n"
        kinds = {m for m, _, _ in wfgate.scan_diff(diff)}
        self.assertIn("for now", kinds)
        self.assertIn("@Disabled", kinds)
        self.assertIn("stub", kinds)

    def test_identifier_marker_not_matched_inside_word(self):
        # 'stub' must not fire on 'stubborn'
        self.assertEqual(wfgate.scan_diff("+adjective = 'stubborn'\n"), [])


class TestDoneBlockers(unittest.TestCase):
    def _task(self, state="IN_REVIEW"):
        return {"id": "t1", "state": state}

    def test_wrong_state_blocks(self):
        r = wfgate.done_blockers(self._task("IN_PROGRESS"), [], [], [{"verdict": "pass", "reviewer": "a"}])
        self.assertTrue(any("IN_REVIEW" in x for x in r))

    def test_unsatisfied_criterion_blocks(self):
        crit = [{"id": "c1", "text": "tests pass"}]
        r = wfgate.done_blockers(self._task(), crit, [], [{"verdict": "pass", "reviewer": "a"}])
        self.assertTrue(any("c1" in x for x in r))

    def test_no_passing_review_blocks(self):
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        r = wfgate.done_blockers(self._task(), crit, ev, [{"verdict": "needs-changes", "reviewer": "a"}])
        self.assertTrue(any("verdict=pass" in x for x in r))

    def test_same_model_review_blocks(self):
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "opus", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("different model" in x for x in r))

    def test_pass_without_implementer_model_blocks(self):
        # Fail closed: a pass that does not record the implementer model cannot prove a cross-model
        # review, so it must not satisfy the gate.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("does not record the implementer model" in x for x in r))

    def test_happy_path_no_blockers(self):
        crit = [{"id": "c1"}, {"id": "c2"}]
        ev = [{"criterionId": "c1"}, {"criterionId": "c2"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev), [])


class TestDeferBlockers(unittest.TestCase):
    def test_wrong_approver_blocks(self):
        r = wfgate.defer_blockers("t1", [], approved_by="agent", approver="owner")
        self.assertTrue(any("approved by 'owner'" in x for x in r))

    def test_missing_escalation_blocks(self):
        r = wfgate.defer_blockers("t1", [], approved_by="owner", approver="owner")
        self.assertTrue(any("no resolved Escalation" in x for x in r))

    def test_happy_path(self):
        esc = [{"taskId": "t1", "resolved": "true", "resolvedBy": "owner"}]
        self.assertEqual(wfgate.defer_blockers("t1", esc, "owner", "owner"), [])

    def test_escalation_for_other_task_does_not_count(self):
        esc = [{"taskId": "t2", "resolved": "true", "resolvedBy": "owner"}]
        r = wfgate.defer_blockers("t1", esc, "owner", "owner")
        self.assertTrue(any("no resolved Escalation" in x for x in r))


if __name__ == "__main__":
    unittest.main()
