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


if __name__ == "__main__":
    unittest.main()
