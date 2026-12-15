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

    def test_comment_todo_without_colon_still_fires(self):
        # A real comment TODO is actionable even without a colon.
        found = wfgate.scan_diff("+    x = 1  # TODO fix this later\n")
        self.assertEqual({m for m, _, _ in found}, {"TODO"})

    def test_labelled_tag_fires(self):
        # TAG: and TAG( are actionable labels even outside a recognised comment opener.
        self.assertIn("FIXME", {m for m, _, _ in wfgate.scan_diff("+ FIXME: broken\n")})
        self.assertIn("TODO", {m for m, _, _ in wfgate.scan_diff("+ TODO(jakub) wire this\n")})

    def test_quoted_tag_literal_is_not_a_marker(self):
        # The collision that blocked d6: the task-state literal "TODO" in a test is data, not a tag.
        self.assertEqual(wfgate.scan_diff('+        tasks = [{"id": "t1", "state": "TODO"}]\n'), [])
        self.assertEqual(wfgate.scan_diff("+    state = 'TODO'\n"), [])

    def test_tag_word_in_prose_is_not_a_marker(self):
        # A comment that merely names the token, with no tag form, is not provisional work.
        self.assertEqual(wfgate.scan_diff("+    # a TODO state task is excluded from the check\n"), [])

    def test_in_string_provisional_marker_still_caught_by_own_marker(self):
        # Refining TODO must not lose a genuine in-string marker: NotImplementedError still fires.
        found = {m for m, _, _ in wfgate.scan_diff('+        raise NotImplementedError("TODO")\n')}
        self.assertIn("NotImplementedError", found)


class TestDoneBlockers(unittest.TestCase):
    def _task(self, state="IN_REVIEW", implementerModel=None):
        t = {"id": "t1", "state": state}
        if implementerModel:
            t["implementerModel"] = implementerModel
        return t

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
        self.assertTrue(any("no implementer model is recorded" in x for x in r))

    def test_task_implementer_model_satisfies_cross_model(self):
        # The implementer records its own model on the task at wf start; a different-model reviewer then
        # satisfies the gate even when the review itself records no implementer model.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet"}]
        self.assertEqual(wfgate.done_blockers(self._task(implementerModel="opus"), crit, ev, rev), [])

    def test_task_implementer_model_same_as_reviewer_blocks(self):
        # A reviewer on the task's own implementer model is not cross-model, review claim or not.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet"}]
        r = wfgate.done_blockers(self._task(implementerModel="sonnet"), crit, ev, rev)
        self.assertTrue(any("same model" in x for x in r))

    def test_task_implementer_model_overrides_review_claim(self):
        # The task's record is authoritative. A reviewer cannot fabricate a cross-model pass by recording
        # a false implementer model on the review: the task says the implementer was really sonnet, the
        # reviewer is sonnet, so it is the same model and the gate blocks despite the review claiming opus.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(implementerModel="sonnet"), crit, ev, rev)
        self.assertTrue(any("same model" in x for x in r))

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

    def test_pass_superseded_by_later_fail_does_not_satisfy_gate(self):
        # A cross-model pass that a later fail from the same reviewer overrides must not count.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus", "at": "2026-12-09T10:00:00"},
               {"verdict": "fail", "reviewer": "sonnet", "implementerModel": "opus", "at": "2026-12-09T11:00:00"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("no current Review with verdict=pass" in x for x in r))

    def test_standing_objection_blocks_despite_another_pass(self):
        # One reviewer's latest is still needs-changes; a different reviewer's pass does not clear it.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "needs-changes", "reviewer": "sonnet", "implementerModel": "opus", "at": "2026-12-09T10:00:00"},
               {"verdict": "pass", "reviewer": "grok", "implementerModel": "opus", "at": "2026-12-09T11:00:00"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("last returned needs-changes" in x for x in r))

    def test_unorderable_multiple_verdicts_fail_closed(self):
        # The wiring guard: if the gate query ever drops 'at', a reviewer with two verdicts and no
        # timestamps cannot be ordered, so the gate must block loudly rather than guess from row order.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "fail", "reviewer": "sonnet", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("the latest cannot be determined" in x for x in r))

    def test_single_verdict_without_timestamp_still_allowed(self):
        # A single review needs no ordering, so a missing 'at' is not a hazard here.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev), [])

    def test_later_pass_supersedes_earlier_fail_and_gate_opens(self):
        # The resolved round trip: same reviewer failed then passed; the gate opens.
        crit = [{"id": "c1"}]
        ev = [{"criterionId": "c1"}]
        rev = [{"verdict": "needs-changes", "reviewer": "sonnet", "implementerModel": "opus", "at": "2026-12-09T10:00:00"},
               {"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus", "at": "2026-12-09T11:00:00"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev), [])


class TestReviewKindCriterion(unittest.TestCase):
    """A review-kind acceptance criterion is satisfied by a passing cross-model review mapped to it, with
    NO separate hand-attached manual evidence. The cross-model guarantee is preserved exactly: only a
    passing review from a Claude-family model different from the implementer satisfies it."""
    def _task(self, implementerModel="opus"):
        return {"id": "t1", "state": "IN_REVIEW", "implementerModel": implementerModel}

    def test_auto_map_single_review_criterion_passes_on_review_alone(self):
        # The common case: one review-kind criterion, a passing cross-model review, no evidence node.
        crit = [{"id": "rc1", "kind": "review", "text": "a cross-model reviewer passes"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, [], rev), [])

    def test_same_model_review_does_not_satisfy_review_criterion(self):
        # A same-family pass is not cross-model, so the review criterion stays unmet and names the fix.
        crit = [{"id": "rc1", "kind": "review", "text": "reviewed"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "sonnet"}]
        r = wfgate.done_blockers(self._task("sonnet"), crit, [], rev)
        self.assertTrue(any("rc1" in x and "review-kind" in x and "wf review --criterion rc1" in x
                            for x in r))

    def test_failing_review_does_not_satisfy_review_criterion(self):
        # A needs-changes / fail verdict is not a pass, so the review criterion stays unmet.
        crit = [{"id": "rc1", "kind": "review", "text": "reviewed"}]
        for verdict in ("needs-changes", "fail"):
            rev = [{"verdict": verdict, "reviewer": "sonnet", "implementerModel": "opus"}]
            r = wfgate.done_blockers(self._task(), crit, [], rev)
            self.assertTrue(any("rc1" in x and "review-kind" in x for x in r), verdict)

    def test_external_pass_does_not_satisfy_review_criterion(self):
        # An external (non-Claude) pass never satisfies the cross-model requirement nor a review criterion.
        crit = [{"id": "rc1", "kind": "review", "text": "reviewed"}]
        rev = [{"verdict": "pass", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, [], rev)
        self.assertTrue(any("rc1" in x and "review-kind" in x for x in r))

    def test_refusal_message_names_the_fix(self):
        # ac-3b68073a: the refusal for an unsatisfied review-kind criterion names the fix, not a bare
        # 'no satisfying evidence'.
        crit = [{"id": "rc1", "kind": "review", "text": "reviewed"}]
        r = wfgate.done_blockers(self._task(), crit, [], [])
        msg = next(x for x in r if "rc1" in x)
        self.assertIn("record a passing cross-model review", msg)
        self.assertIn("wf review --criterion rc1", msg)

    def test_explicit_mapping_with_several_review_criteria(self):
        # With more than one review-kind criterion auto-mapping does not apply; the mapped one is satisfied
        # and the unmapped one blocks, naming the explicit-mapping fix.
        crit = [{"id": "rc1", "kind": "review", "text": "one"},
                {"id": "rc2", "kind": "review", "text": "two"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus", "criterionId": "rc1"}]
        r = wfgate.done_blockers(self._task(), crit, [], rev)
        self.assertFalse(any("rc1" in x and "review-kind" in x for x in r))  # rc1 is satisfied
        rc2 = next(x for x in r if "rc2" in x)
        self.assertIn("not mapped to it", rc2)
        self.assertIn("wf review --criterion rc2", rc2)

    def test_several_review_criteria_both_mapped_passes(self):
        crit = [{"id": "rc1", "kind": "review", "text": "one"},
                {"id": "rc2", "kind": "review", "text": "two"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus", "criterionId": "rc1",
                "at": "2026-12-14T10:00:00"},
               {"verdict": "pass", "reviewer": "haiku", "implementerModel": "opus", "criterionId": "rc2",
                "at": "2026-12-14T10:01:00"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, [], rev), [])

    def test_same_model_mapped_review_does_not_satisfy(self):
        # Even with an explicit --criterion mapping, a same-model pass is not cross-model and must not count.
        crit = [{"id": "rc1", "kind": "review", "text": "one"},
                {"id": "rc2", "kind": "review", "text": "two"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "sonnet", "criterionId": "rc1"}]
        r = wfgate.done_blockers(self._task("sonnet"), crit, [], rev)
        self.assertTrue(any("rc1" in x and "review-kind" in x for x in r))

    def test_manual_evidence_still_satisfies_review_criterion(self):
        # Backward compatible: a manual evidence node attached to the review criterion still satisfies it.
        crit = [{"id": "rc1", "kind": "review", "text": "reviewed"}]
        ev = [{"criterionId": "rc1"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev), [])

    def test_non_review_criterion_is_not_auto_satisfied_by_a_review(self):
        # A test/artifact criterion still needs its own evidence; a passing cross-model review does not
        # stand in for it.
        crit = [{"id": "c1", "kind": "test", "text": "tests pass"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, [], rev)
        self.assertTrue(any("c1" in x and "has no satisfying evidence" in x for x in r))

    def test_mixed_criteria_review_auto_mapped_others_by_evidence(self):
        crit = [{"id": "c1", "kind": "test", "text": "tests"},
                {"id": "c2", "kind": "artifact", "text": "artifact"},
                {"id": "rc1", "kind": "review", "text": "reviewed"}]
        ev = [{"criterionId": "c1"}, {"criterionId": "c2"}]
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev), [])


class TestCrossModelPasses(unittest.TestCase):
    def _latest(self, reviews):
        return wfgate._latest_by_reviewer(reviews)

    def test_passing_cross_model_review_is_returned(self):
        task = {"implementerModel": "opus"}
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(len(wfgate.cross_model_passes(task, self._latest(rev))), 1)

    def test_same_model_pass_is_not_returned(self):
        task = {"implementerModel": "sonnet"}
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "sonnet"}]
        self.assertEqual(wfgate.cross_model_passes(task, self._latest(rev)), [])

    def test_external_pass_is_not_returned(self):
        task = {"implementerModel": "opus"}
        rev = [{"verdict": "pass", "reviewer": "grok", "implementerModel": "opus"}]
        self.assertEqual(wfgate.cross_model_passes(task, self._latest(rev)), [])

    def test_failing_review_is_not_returned(self):
        task = {"implementerModel": "opus"}
        rev = [{"verdict": "fail", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.cross_model_passes(task, self._latest(rev)), [])

    def test_no_implementer_model_is_not_returned(self):
        rev = [{"verdict": "pass", "reviewer": "sonnet"}]
        self.assertEqual(wfgate.cross_model_passes({}, self._latest(rev)), [])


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
        self.assertEqual(wfgate.drift_findings(tasks, [], []), [])

    def test_done_task_without_criteria_is_high(self):
        tasks = [{"id": "t1", "state": "DONE", "criteriaCount": 0}]
        f = wfgate.drift_findings(tasks, [], [])
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["code"], "DRIFT_NO_CRITERIA")
        self.assertEqual(f[0]["severity"], "high")

    def test_in_progress_without_criteria_is_medium(self):
        tasks = [{"id": "t1", "state": "IN_PROGRESS", "criteriaCount": 0}]
        self.assertEqual(wfgate.drift_findings(tasks, [], [])[0]["severity"], "medium")

    def test_blocked_without_criteria_is_medium(self):
        # A task that was worked and then stalled with no criteria is as incomplete as one in progress.
        tasks = [{"id": "t1", "state": "BLOCKED", "criteriaCount": 0}]
        f = wfgate.drift_findings(tasks, [], [])
        self.assertEqual(f[0]["code"], "DRIFT_NO_CRITERIA")
        self.assertEqual(f[0]["severity"], "medium")

    def test_todo_without_criteria_is_not_drift(self):
        # A task not yet started may legitimately have no criteria yet.
        tasks = [{"id": "t1", "state": "TODO", "criteriaCount": 0}]
        self.assertEqual(wfgate.drift_findings(tasks, [], []), [])

    def test_escalation_backlog_over_threshold(self):
        esc = [{"id": f"e{i}", "resolved": "false", "ageHours": 1.0} for i in range(4)]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], max_open_escalations=3)}
        self.assertIn("DRIFT_ESCALATION_BACKLOG", codes)

    def test_three_open_escalations_is_not_backlog(self):
        esc = [{"id": f"e{i}", "resolved": "false", "ageHours": 1.0} for i in range(3)]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], max_open_escalations=3)}
        self.assertNotIn("DRIFT_ESCALATION_BACKLOG", codes)

    def test_stale_open_escalation(self):
        esc = [{"id": "e1", "resolved": "false", "ageHours": 5.0}]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], escalation_stale_hours=4)}
        self.assertIn("DRIFT_ESCALATION_STALE", codes)

    def test_fresh_escalation_is_not_stale(self):
        esc = [{"id": "e1", "resolved": "false", "ageHours": 1.0}]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [], escalation_stale_hours=4)}
        self.assertNotIn("DRIFT_ESCALATION_STALE", codes)

    def test_resolved_escalation_is_not_stale(self):
        esc = [{"id": "e1", "resolved": "true", "ageHours": 50.0}]
        codes = {f["code"] for f in wfgate.drift_findings([], esc, [])}
        self.assertNotIn("DRIFT_ESCALATION_STALE", codes)

    def test_undated_open_escalation_is_surfaced_not_silently_clean(self):
        # An unparsable timestamp (ageHours None) must never read as fresh: surface the blind spot.
        esc = [{"id": "e1", "resolved": "false", "ageHours": None}]
        f = wfgate.drift_findings([], esc, [], escalation_stale_hours=4)
        codes = {x["code"] for x in f}
        self.assertIn("DRIFT_UNDATED_ESCALATION", codes)
        self.assertNotIn("DRIFT_ESCALATION_STALE", codes)  # cannot claim stale either way

    def test_reviewer_disagreement_standing_split_on_open_task(self):
        # Two distinct reviewers whose latest verdicts conflict, task still open.
        rev = [{"taskId": "t1", "verdict": "pass", "reviewer": "sonnet", "at": "2026-12-09T10:00:00"},
               {"taskId": "t1", "verdict": "fail", "reviewer": "grok", "at": "2026-12-09T10:05:00"}]
        tasks = [{"id": "t1", "state": "IN_REVIEW", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], rev)}
        self.assertIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_fix_then_pass_round_trip_is_not_disagreement(self):
        # The normal flow: a reviewer says needs-changes, the fix lands, the SAME reviewer later passes.
        # The later pass supersedes the earlier objection, so no standing disagreement remains.
        rev = [{"taskId": "t1", "verdict": "needs-changes", "reviewer": "sonnet", "at": "2026-12-09T10:00:00"},
               {"taskId": "t1", "verdict": "pass", "reviewer": "sonnet", "at": "2026-12-09T11:00:00"}]
        tasks = [{"id": "t1", "state": "IN_REVIEW", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], rev)}
        self.assertNotIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_disagreement_on_terminal_task_is_cleared(self):
        # A DONE task already required a current cross-model pass; an earlier objection is moot.
        rev = [{"taskId": "t1", "verdict": "needs-changes", "reviewer": "sonnet", "at": "2026-12-09T10:00:00"},
               {"taskId": "t1", "verdict": "pass", "reviewer": "grok", "at": "2026-12-09T11:00:00"}]
        tasks = [{"id": "t1", "state": "DONE", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], rev)}
        self.assertNotIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_cancelled_task_without_criteria_is_not_drift(self):
        # A retired task needs no criteria and is past review, so it is not drift on either count.
        tasks = [{"id": "t1", "state": "CANCELLED", "criteriaCount": 0}]
        self.assertEqual(wfgate.drift_findings(tasks, [], []), [])

    def test_disagreement_on_cancelled_task_is_cleared(self):
        rev = [{"taskId": "t1", "verdict": "pass", "reviewer": "sonnet", "at": "2026-12-09T10:00:00"},
               {"taskId": "t1", "verdict": "fail", "reviewer": "grok", "at": "2026-12-09T11:00:00"}]
        tasks = [{"id": "t1", "state": "CANCELLED", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], rev)}
        self.assertNotIn("DRIFT_REVIEW_DISAGREEMENT", codes)

    def test_unapproved_deferral(self):
        tasks = [{"id": "t1", "state": "DEFERRED", "criteriaCount": 1}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, [], [], approver="owner")}
        self.assertIn("DRIFT_UNAPPROVED_DEFERRAL", codes)

    def test_approved_deferral_is_clean(self):
        tasks = [{"id": "t1", "state": "DEFERRED", "criteriaCount": 1}]
        esc = [{"id": "e1", "taskId": "t1", "resolved": "true", "resolvedBy": "owner", "ageHours": 1.0}]
        codes = {f["code"] for f in wfgate.drift_findings(tasks, esc, [], approver="owner")}
        self.assertNotIn("DRIFT_UNAPPROVED_DEFERRAL", codes)

    def test_high_severity_sorts_first(self):
        tasks = [{"id": "t1", "state": "IN_PROGRESS", "criteriaCount": 0},
                 {"id": "t2", "state": "DONE", "criteriaCount": 0}]
        f = wfgate.drift_findings(tasks, [], [])
        self.assertEqual(f[0]["severity"], "high")
        self.assertEqual(f[-1]["severity"], "medium")


class TestDriftExitCode(unittest.TestCase):
    def test_high_finding_exits_2(self):
        self.assertEqual(wfgate.drift_exit_code([{"severity": "medium"}, {"severity": "high"}]), 2)

    def test_medium_only_exits_0(self):
        self.assertEqual(wfgate.drift_exit_code([{"severity": "medium"}, {"severity": "low"}]), 0)

    def test_no_findings_exits_0(self):
        self.assertEqual(wfgate.drift_exit_code([]), 0)


class TestAgeHours(unittest.TestCase):
    def test_parses_common_iso_formats(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
        for stamp in ("2026-12-09T10:00:00Z", "2026-12-09T11:00:00+00:00", "2026-12-09T10:00:00"):
            h = wfgate.age_hours(stamp, now=now)
            self.assertIsNotNone(h)
            self.assertAlmostEqual(h, 2.0 if stamp.startswith("2026-12-09T10") else 1.0, places=5)

    def test_unparsable_returns_none(self):
        self.assertIsNone(wfgate.age_hours("not-a-date"))
        self.assertIsNone(wfgate.age_hours(""))
        self.assertIsNone(wfgate.age_hours(None))

    def test_latest_by_reviewer_takes_most_recent(self):
        rev = [{"reviewer": "a", "verdict": "needs-changes", "at": "2026-12-09T10:00:00"},
               {"reviewer": "a", "verdict": "pass", "at": "2026-12-09T12:00:00"},
               {"reviewer": "b", "verdict": "pass", "at": "2026-12-09T09:00:00"}]
        latest = wfgate._latest_by_reviewer(rev)
        self.assertEqual(latest["a"]["verdict"], "pass")
        self.assertEqual(latest["b"]["verdict"], "pass")


class TestReviewerFamily(unittest.TestCase):
    def test_claude_family_names(self):
        for name in ("opus", "sonnet", "haiku", "fable", "claude-opus-4-8", "claude-sonnet-5-5"):
            self.assertTrue(wfgate.is_claude_family(name), name)
            self.assertFalse(wfgate.is_external_reviewer(name), name)

    def test_external_names(self):
        for name in ("grok", "grok-2", "gemini", "gemini-2.5-pro", "gpt-5", "", None):
            self.assertTrue(wfgate.is_external_reviewer(name), name)
            self.assertFalse(wfgate.is_claude_family(name), name)

    def test_case_insensitive(self):
        self.assertTrue(wfgate.is_claude_family("Claude-OPUS"))
        self.assertTrue(wfgate.is_external_reviewer("GROK"))


class TestMergeCheckGate(unittest.TestCase):
    def test_fresh_base_has_no_stale_note(self):
        self.assertIsNone(wfgate.stale_base_note(True))

    def test_stale_base_warns_with_the_fix(self):
        note = wfgate.stale_base_note(False)
        self.assertIsNotNone(note)
        self.assertIn("behind current origin/main", note)
        self.assertIn("rebase", note)

    def test_clean_green_merge_has_no_blockers(self):
        self.assertEqual(wfgate.merge_check_blockers(merge_conflict=False, merged_test_rc=0), [])

    def test_red_merge_result_blocks_even_when_branch_was_green(self):
        reasons = wfgate.merge_check_blockers(merge_conflict=False, merged_test_rc=3)
        self.assertEqual(len(reasons), 1)
        self.assertIn("RED", reasons[0])
        self.assertIn("exit 3", reasons[0])

    def test_merge_conflict_blocks_and_suppresses_the_suite_reason(self):
        # When the merge did not apply, the suite was not run (rc None); the conflict is the only reason.
        reasons = wfgate.merge_check_blockers(merge_conflict=True, merged_test_rc=None)
        self.assertEqual(len(reasons), 1)
        self.assertIn("merge cleanly", reasons[0])

    def test_unrun_suite_without_conflict_is_not_a_block(self):
        # rc None with no conflict means nothing to judge; the gate does not invent a failure.
        self.assertEqual(wfgate.merge_check_blockers(merge_conflict=False, merged_test_rc=None), [])

    def test_non_conflict_merge_failure_is_not_called_a_conflict(self):
        # A missing git identity fails the merge without a conflict; the reason must say so, not mislabel it.
        reasons = wfgate.merge_check_blockers(merge_conflict=False, merged_test_rc=None,
                                              merge_error="Committer identity unknown")
        self.assertEqual(len(reasons), 1)
        self.assertIn("NOT a merge conflict", reasons[0])
        self.assertIn("Committer identity unknown", reasons[0])


class TestMergeCheckDoneBlocker(unittest.TestCase):
    BASE = "f1be6d357d093e71bac0cb244b9a9e4d5c48046c"
    OLDBASE = "0000000000000000000000000000000000000000"
    BR = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    BR2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    def _fresh(self):
        return {"verdict": "pass", "baseSha": self.BASE, "branchSha": self.BR}

    def test_empty_diff_is_exempt(self):
        # An ops or no-branch task has nothing to merge, so the requirement does not apply even with no row.
        self.assertIsNone(wfgate.merge_check_done_blocker(True, None, None, None))

    def test_no_recorded_merge_check_blocks(self):
        r = wfgate.merge_check_done_blocker(False, self.BASE, self.BR, None)
        self.assertIsNotNone(r)
        self.assertIn("no merge-check", r)

    def test_failed_merge_check_blocks(self):
        r = wfgate.merge_check_done_blocker(False, self.BASE, self.BR,
                                            {"verdict": "fail", "baseSha": self.BASE, "branchSha": self.BR})
        self.assertIsNotNone(r)
        self.assertIn("not a pass", r)

    def test_stale_pass_blocks_when_main_moved(self):
        r = wfgate.merge_check_done_blocker(False, self.BASE, self.BR,
                                            {"verdict": "pass", "baseSha": self.OLDBASE, "branchSha": self.BR})
        self.assertIsNotNone(r)
        self.assertIn("stale", r)

    def test_fresh_pass_satisfies(self):
        self.assertIsNone(wfgate.merge_check_done_blocker(False, self.BASE, self.BR, self._fresh()))

    def test_branch_moved_after_pass_blocks(self):
        # Base unchanged but the branch gained a commit since the check, so the pass no longer covers HEAD.
        r = wfgate.merge_check_done_blocker(False, self.BASE, self.BR2, self._fresh())
        self.assertIsNotNone(r)
        self.assertIn("branch moved", r)

    def test_unresolvable_branch_blocks(self):
        r = wfgate.merge_check_done_blocker(False, self.BASE, None, self._fresh())
        self.assertIsNotNone(r)
        self.assertIn("cannot be resolved", r)

    def test_row_without_branch_sha_skips_the_branch_check(self):
        # A legacy row with no branchSha still passes on a base match, so the new field is backward safe.
        self.assertIsNone(wfgate.merge_check_done_blocker(
            False, self.BASE, None, {"verdict": "pass", "baseSha": self.BASE}))

    def test_unresolvable_base_blocks(self):
        r = wfgate.merge_check_done_blocker(False, None, self.BR, self._fresh())
        self.assertIsNotNone(r)
        self.assertIn("could not be resolved", r)

    def test_waiver_satisfies_a_non_empty_diff(self):
        self.assertIsNone(
            wfgate.merge_check_done_blocker(False, self.BASE, self.BR2, None, allow_stale_merge=True))

    def test_waiver_is_irrelevant_to_an_empty_diff(self):
        self.assertIsNone(
            wfgate.merge_check_done_blocker(True, None, None, None, allow_stale_merge=False))


class TestBiggerTask(unittest.TestCase):
    def test_added_line_count_ignores_headers_and_context(self):
        diff = ("+++ b/f.py\n"
                "+added one\n"
                " context\n"
                "-removed\n"
                "+added two\n")
        self.assertEqual(wfgate.added_line_count(diff), 2)

    def test_added_line_count_empty(self):
        self.assertEqual(wfgate.added_line_count(""), 0)
        self.assertEqual(wfgate.added_line_count(None), 0)

    def test_high_risk_is_always_bigger(self):
        self.assertTrue(wfgate.is_bigger_task("", high_risk=True, threshold=1000))

    def test_diff_over_threshold_is_bigger(self):
        diff = "".join(f"+line {i}\n" for i in range(10))
        self.assertTrue(wfgate.is_bigger_task(diff, high_risk=False, threshold=5))

    def test_small_diff_is_not_bigger(self):
        diff = "".join(f"+line {i}\n" for i in range(3))
        self.assertFalse(wfgate.is_bigger_task(diff, high_risk=False, threshold=5))


class TestExternalReviewerGate(unittest.TestCase):
    """The external second-opinion rules on the DONE gate: an external pass never satisfies the
    cross-model requirement, an external dissent is waivable, and a bigger task must have attempted one."""
    def _crit(self):
        return [{"id": "c1"}], [{"criterionId": "c1"}]

    def _task(self, implementerModel="opus"):
        return {"id": "t1", "state": "IN_REVIEW", "implementerModel": implementerModel}

    def test_external_pass_alone_does_not_satisfy_cross_model(self):
        # Only Grok passed; no Claude-family reviewer. DONE must still block.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("does not satisfy the cross-model pass" in x for x in r))

    def test_external_dissent_blocks_without_waiver(self):
        # Claude passed cross-model, but Grok dissents and there is no waiver.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "fail", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev)
        self.assertTrue(any("external reviewer 'grok' last returned fail" in x for x in r))
        # The Claude cross-model pass is satisfied, so the ONLY blocker is the external dissent.
        self.assertEqual(len(r), 1)

    def test_external_dissent_waived_passes(self):
        # Same as above but the waiver is set: the external dissent no longer blocks.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "needs-changes", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev, allow_external_dissent=True)
        self.assertEqual(r, [])

    def test_external_dissent_waiver_does_not_waive_claude_dissent(self):
        # The waiver is only for the external second opinion; a Claude-family dissent still hard blocks.
        crit, ev = self._crit()
        rev = [{"verdict": "needs-changes", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "fail", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev, allow_external_dissent=True)
        self.assertTrue(any("last returned needs-changes" in x and "sonnet" in x for x in r))

    def test_bigger_task_without_external_review_blocks(self):
        # A Claude cross-model pass is present, but the bigger-task rule needs a recorded external review.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev, bigger_task=True)
        self.assertTrue(any("external review is required" in x for x in r))

    def test_small_task_without_external_review_is_fine(self):
        # The same reviews on a small task do not require an external review.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"}]
        self.assertEqual(wfgate.done_blockers(self._task(), crit, ev, rev, bigger_task=False), [])

    def test_bigger_task_inconclusive_external_satisfies_existence(self):
        # An inconclusive external review is not a pass and not a dissent, but it is a recorded attempt,
        # so it satisfies the bigger-task existence rule and does not block.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "inconclusive", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev, bigger_task=True)
        self.assertEqual(r, [])

    def test_bigger_task_happy_path_with_external_pass(self):
        # Claude cross-model pass plus a clean external pass on a bigger task: no blockers.
        crit, ev = self._crit()
        rev = [{"verdict": "pass", "reviewer": "sonnet", "implementerModel": "opus"},
               {"verdict": "pass", "reviewer": "grok", "implementerModel": "opus"}]
        r = wfgate.done_blockers(self._task(), crit, ev, rev, bigger_task=True)
        self.assertEqual(r, [])


class TestAwaitingOwner(unittest.TestCase):
    """The derived awaiting-owner state: a criterion or task is parked on the human owner exactly while an
    open escalation names it. It clears the moment that escalation resolves. Pure, no graph."""
    def test_open_escalation_marks_its_criterion(self):
        esc = [{"id": "e1", "taskId": "t1", "criterionId": "c1", "resolved": "false"}]
        self.assertEqual(wfgate.awaiting_owner_criteria(esc), {"c1"})
        self.assertEqual(wfgate.awaiting_owner_tasks(esc), {"t1"})

    def test_resolved_escalation_clears_the_state(self):
        esc = [{"id": "e1", "taskId": "t1", "criterionId": "c1", "resolved": "true", "resolvedBy": "owner"}]
        self.assertEqual(wfgate.awaiting_owner_criteria(esc), set())
        self.assertEqual(wfgate.awaiting_owner_tasks(esc), set())

    def test_task_level_escalation_parks_the_task_without_a_criterion(self):
        # An escalation that names no criterion still parks its task on the owner; only the criterion set
        # is empty.
        esc = [{"id": "e1", "taskId": "t1", "resolved": "false"}]
        self.assertEqual(wfgate.awaiting_owner_tasks(esc), {"t1"})
        self.assertEqual(wfgate.awaiting_owner_criteria(esc), set())

    def test_empty_and_none_are_safe(self):
        self.assertEqual(wfgate.awaiting_owner_criteria([]), set())
        self.assertEqual(wfgate.awaiting_owner_tasks(None), set())

    def test_truthy_reads_graph_string_booleans(self):
        # cypher-shell stringifies booleans, so 'true'/'1'/'yes' all count as resolved.
        for val in ("true", "True", "1", "yes", "YES"):
            esc = [{"id": "e1", "taskId": "t1", "criterionId": "c1", "resolved": val}]
            self.assertEqual(wfgate.awaiting_owner_criteria(esc), set(), val)


class TestFormatAwaitingOwner(unittest.TestCase):
    """The dashboard line that tells parked-on-a-human apart from parked-on-work. Pure, so the exact text
    the status board prints is tested here without a graph."""
    def test_empty_when_nothing_parked(self):
        self.assertEqual(wfgate.format_awaiting_owner([], []), "")

    def test_single_task_and_criterion(self):
        line = wfgate.format_awaiting_owner(["t1"], ["c1"])
        self.assertEqual(line, "awaiting owner: 1 task parked on the human owner (1 criterion named)")

    def test_plural_tasks_and_criteria_with_dedupe(self):
        line = wfgate.format_awaiting_owner(["t1", "t1", "t2"], ["c1", "c2"])
        self.assertEqual(line, "awaiting owner: 2 tasks parked on the human owner (2 criteria named)")

    def test_task_only_omits_the_criterion_clause(self):
        self.assertEqual(wfgate.format_awaiting_owner(["t1"], []),
                         "awaiting owner: 1 task parked on the human owner")

    def test_blanks_are_ignored(self):
        self.assertEqual(wfgate.format_awaiting_owner(["", None], ["", None]), "")


class TestQueryFailureFinding(unittest.TestCase):
    def test_no_failures_is_none(self):
        self.assertIsNone(wfgate.query_failure_finding([]))
        self.assertIsNone(wfgate.query_failure_finding(None))

    def test_failure_is_high_severity(self):
        f = wfgate.query_failure_finding(["tasks"])
        self.assertEqual(f["severity"], "high")
        self.assertEqual(f["code"], "DRIFT_QUERY_FAILED")
        self.assertIn("tasks", f["message"])

    def test_names_every_failed_source(self):
        f = wfgate.query_failure_finding(["tasks", "reviews"])
        self.assertIn("tasks", f["message"])
        self.assertIn("reviews", f["message"])

    def test_fails_closed_nonzero_exit(self):
        # A failed query must drive a nonzero (high) exit, never a clean 0.
        f = wfgate.query_failure_finding(["escalations"])
        self.assertEqual(wfgate.drift_exit_code([f]), 2)


if __name__ == "__main__":
    unittest.main()
