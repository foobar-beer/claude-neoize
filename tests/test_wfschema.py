#!/usr/bin/env python3
"""Unit tests for the work-state schema validator and state machine."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import wfschema  # noqa: E402


class TestConstants(unittest.TestCase):
    def test_states_and_approver(self):
        self.assertIn("DONE", wfschema.TASK_STATES)
        self.assertEqual(wfschema.DEFERRAL_APPROVER, "owner")
        self.assertIn("Task", wfschema.labels())
        self.assertIn("Evidence", wfschema.labels())

    def test_diff_markers_present(self):
        self.assertIn("TODO", wfschema.DIFF_SCAN_MARKERS)
        self.assertIn("for now", wfschema.DIFF_SCAN_MARKERS)


class TestTransitions(unittest.TestCase):
    def test_review_to_done_allowed(self):
        self.assertTrue(wfschema.can_transition("IN_REVIEW", "DONE"))

    def test_todo_to_done_forbidden(self):
        self.assertFalse(wfschema.can_transition("TODO", "DONE"))

    def test_done_is_terminal(self):
        self.assertEqual(wfschema.TRANSITIONS["DONE"], [])
        self.assertIn("DONE", wfschema.TERMINAL_STATES)

    def test_cancel_reachable_from_every_non_terminal_state(self):
        for frm in ("TODO", "IN_PROGRESS", "IN_REVIEW", "BLOCKED", "DEFERRED"):
            self.assertTrue(wfschema.can_transition(frm, "CANCELLED"),
                            f"{frm} should be cancellable")

    def test_cancel_is_terminal(self):
        self.assertEqual(wfschema.TRANSITIONS["CANCELLED"], [])
        self.assertIn("CANCELLED", wfschema.TERMINAL_STATES)

    def test_done_cannot_be_cancelled(self):
        # A shipped result stays shipped; cancelling is for retiring unfinished or mistaken work.
        self.assertFalse(wfschema.can_transition("DONE", "CANCELLED"))


class TestValidate(unittest.TestCase):
    def test_missing_required(self):
        problems = wfschema.validate("Task", {"id": "t1"})
        self.assertTrue(any("product" in p for p in problems))
        self.assertTrue(any("state" in p for p in problems))

    def test_bad_enum(self):
        obj = {"id": "t1", "product": "p", "streamId": "s", "title": "x", "state": "WAT"}
        problems = wfschema.validate("Task", obj)
        self.assertTrue(any("state=" in p for p in problems))

    def test_clean_task(self):
        obj = {"id": "t1", "product": "p", "streamId": "s", "title": "x", "state": "TODO"}
        self.assertEqual(wfschema.validate("Task", obj), [])

    def test_review_verdict_enum(self):
        obj = {"id": "r1", "product": "p", "taskId": "t", "reviewer": "m", "verdict": "ok"}
        self.assertTrue(any("verdict=" in p for p in wfschema.validate("Review", obj)))

    def test_unknown_label(self):
        self.assertTrue(wfschema.validate("Nope", {}))

    def test_new_evidence_kinds_validate(self):
        # review and screenshot are first-class evidence kinds now, so they stop being filed under the
        # generic manual or artifact kind.
        for kind in ("review", "screenshot"):
            obj = {"id": "e1", "product": "p", "taskId": "t", "kind": kind, "ref": "x"}
            self.assertEqual(wfschema.validate("Evidence", obj), [], kind)

    def test_existing_evidence_kinds_still_validate(self):
        # The new kinds are added, not a replacement: every kind that validated before still does.
        for kind in ("command", "artifact", "diff", "test", "manual"):
            obj = {"id": "e1", "product": "p", "taskId": "t", "kind": kind, "ref": "x"}
            self.assertEqual(wfschema.validate("Evidence", obj), [], kind)

    def test_unknown_evidence_kind_still_rejected(self):
        obj = {"id": "e1", "product": "p", "taskId": "t", "kind": "video", "ref": "x"}
        self.assertTrue(any("kind=" in p for p in wfschema.validate("Evidence", obj)))

    def test_escalation_accepts_criterion_id(self):
        # A criterion-level escalation carries criterionId, which is how awaiting-owner is anchored.
        obj = {"id": "e1", "product": "p", "reason": "human call", "raisedBy": "agent",
               "taskId": "t1", "criterionId": "c1"}
        self.assertEqual(wfschema.validate("Escalation", obj), [])


class TestEnumFor(unittest.TestCase):
    def test_evidence_kind_enum_has_new_and_old_kinds(self):
        kinds = wfschema.enum_for("Evidence", "kind")
        for k in ("command", "artifact", "diff", "test", "manual", "review", "screenshot"):
            self.assertIn(k, kinds, k)

    def test_criterion_kind_enum_unchanged(self):
        self.assertEqual(set(wfschema.enum_for("AcceptanceCriterion", "kind")),
                         {"test", "artifact", "review", "manual"})

    def test_no_enum_is_empty_list(self):
        self.assertEqual(wfschema.enum_for("Task", "id"), [])
        self.assertEqual(wfschema.enum_for("Nope", "whatever"), [])


if __name__ == "__main__":
    unittest.main()
