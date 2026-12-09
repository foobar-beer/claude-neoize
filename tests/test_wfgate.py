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

    def test_zero_criteria_blocks_even_with_cross_model_pass(self):
        # The vacuous-pass hole: a task with no criteria must not reach DONE on a review alone.
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), [], [], rev)
        self.assertTrue(any("no acceptance criteria" in x for x in r))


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


class TestDriftFindings(unittest.TestCase):
    def test_clean_graph_has_no_drift(self):
        tasks = [{"id": "t1", "state": "IN_REVIEW", "criteriaCount": 2}]
        self.assertEqual(wfgate.drift_findings(tasks, [], [], []), [])

    def test_done_task_without_criteria_is_high(self):
        tasks = [{"id": "t1", "state": "DONE", "criteriaCount": 0}]
        f = wfgate.drift_findings(tasks, [], [], [])
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["code"], "DRIFT_NO_CRITERIA")
        self.assertEqual(f[0]["severity"], "high")

    def test_in_progress_without_criteria_is_medium(self):
        tasks = [{"id": "t1", "state": "IN_PROGRESS", "criteriaCount": 0}]
        self.assertEqual(wfgate.drift_findings(tasks, [], [], [])[0]["severity"], "medium")

    def test_todo_without_criteria_is_not_drift(self):
        # A task not yet started may legitimately have no criteria yet.
        tasks = [{"id": "t1", "state": "TODO", "criteriaCount": 0}]
        self.assertEqual(wfgate.drift_findings(tasks, [], [], []), [])

    def test_escalation_backlog_over_threshold(self):
        esc = [{"id": f"e{i}", "resolved": "false"} for i in range(4)]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], [], max_open_escalations=3)}
        self.assertIn("DRIFT_ESCALATION_BACKLOG", codes)

    def test_three_open_escalations_is_not_backlog(self):
        esc = [{"id": f"e{i}", "resolved": "false"} for i in range(3)]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], [], max_open_escalations=3)}
        self.assertNotIn("DRIFT_ESCALATION_BACKLOG", codes)

    def test_stale_open_escalation(self):
        esc = [{"id": "e1", "resolved": "false", "ageHours": 5.0}]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], [], escalation_stale_hours=4)}
        self.assertIn("DRIFT_ESCALATION_STALE", codes)

    def test_resolved_escalation_is_not_stale(self):
        esc = [{"id": "e1", "resolved": "true", "ageHours": 50.0}]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], [])}
        self.assertNotIn("DRIFT_ESCALATION_STALE", codes)

    def test_reviewer_disagreement(self):
        rev = [{"taskId": "t1", "verdict": "pass", "reviewer": "sonnet"},
               {"taskId": "t1", "verdict": "fail", "reviewer": "grok"}]
        codes = {f["code"] for f in wfgate.drift_findings([], [], rev, [])}
        self.assertIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_same_reviewer_changing_verdict_is_not_disagreement(self):
        rev = [{"taskId": "t1", "verdict": "pass", "reviewer": "sonnet"},
               {"taskId": "t1", "verdict": "needs-changes", "reviewer": "sonnet"}]
        codes = {f["code"] for f in wfgate.drift_findings([], [], rev, [])}
        self.assertNotIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_unapproved_deferral(self):
        tasks = [{"id": "t1", "state": "DEFERRED", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], [], [], approver="owner")}
        self.assertIn("DRIFT_UNAPPROVED_DEFERRAL", codes)

    def test_approved_deferral_is_clean(self):
        tasks = [{"id": "t1", "state": "DEFERRED", "criteriaCount": 1}]
        esc = [{"id": "e1", "taskId": "t1", "resolved": "true", "resolvedBy": "owner"}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, esc, [], [], approver="owner")}
        self.assertNotIn("DRIFT_UNAPPROVED_DEFERRAL", codes)

    def test_long_lead_session_is_medium(self):
        sess = [{"id": "s1", "role": "lead", "ageHours": 7.0}]
        f = wfgate.drift_findings([], [], [], sess, session_age_hours=6)
        self.assertEqual(f[0]["code"], "DRIFT_SESSION_AGE")
        self.assertEqual(f[0]["severity"], "medium")

    def test_short_or_nonlead_session_is_clean(self):
        sess = [{"id": "s1", "role": "lead", "ageHours": 2.0},
                {"id": "s2", "role": "implementer", "ageHours": 99.0}]
        self.assertEqual(wfgate.drift_findings([], [], [], sess, session_age_hours=6), [])

    def test_high_severity_sorts_first(self):
        tasks = [{"id": "t1", "state": "IN_PROGRESS", "criteriaCount": 0},
                 {"id": "t2", "state": "DONE", "criteriaCount": 0}]
        f = wfgate.drift_findings(tasks, [], [], [])
        self.assertEqual(f[0]["severity"], "high")
        self.assertEqual(f[-1]["severity"], "medium")


if __name__ == "__main__":
    unittest.main()
