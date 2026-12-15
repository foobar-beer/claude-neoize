#!/usr/bin/env python3
"""Rendering tests for the work-state dashboard: that `wf status` and `wf pack` actually print the derived
awaiting-owner state and the new evidence kinds.

The graph layer is replaced with a small fake that routes a query to canned rows by a distinctive
substring, so these tests exercise the real rendering code (cmd_status, cmd_pack) without a container. The
pure decision logic has its own tests in test_wfgate; this is the wiring from those decisions to the
printed board.
"""
import contextlib
import io
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()


class FakeNL:
    """A stand-in for neoizelib. cypher just echoes the query back as the 'out' handle; rows matches that
    handle against the registered routes and returns the first canned row set whose substring is present."""
    def __init__(self, routes):
        self.routes = routes

    def is_running(self):
        return True

    def product(self):
        return "probe"

    def read_products(self):
        return ["probe"]

    def project_json(self):
        return {}

    def cypher(self, q, params=None):
        return True, q

    def rows(self, out):
        for substr, data in self.routes:
            if substr in out:
                return data
        return []

    def scalar(self, out):
        return None


@contextlib.contextmanager
def _fake_graph(routes):
    real = wf.nl
    wf.nl = FakeNL(routes)
    try:
        yield
    finally:
        wf.nl = real


def _args(**kw):
    return type("A", (), kw)()


def _capture(fn, args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(args)
    return out.getvalue()


def _run(fn, args):
    """Run a command function capturing its exit code, stdout and stderr, so a refusal path can be checked
    for both its message and its non-zero code."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(args)
    return code, out.getvalue(), err.getvalue()


class TestStatusDashboard(unittest.TestCase):
    def test_status_splits_parked_on_a_human_from_the_rest(self):
        routes = [
            ("count(*) AS n", [{"state": "IN_PROGRESS", "n": "1"}]),
            # The status query for open escalations: two open, both on task t1, one naming criterion c1.
            ("coalesce(e.taskId,'') AS taskId, coalesce(e.criterionId,'') AS criterionId",
             [{"taskId": "t1", "criterionId": "c1"}, {"taskId": "t1", "criterionId": ""}]),
            # The drift queries return nothing, so the board stays on the awaiting-owner line under test.
            ("criteriaCount", []),
            ("coalesce(e.resolvedBy,'') AS resolvedBy, coalesce(e.at,'')", []),
            ("r.verdict AS verdict, r.reviewer AS reviewer", []),
        ]
        with _fake_graph(routes):
            text = _capture(wf.cmd_status, _args())
        self.assertIn("open escalations: 2", text)
        self.assertIn("awaiting owner: 1 task parked on the human owner (1 criterion named)", text)
        self.assertIn("drift: none", text)

    def test_status_with_no_open_escalations_prints_no_awaiting_line(self):
        routes = [
            ("count(*) AS n", [{"state": "IN_REVIEW", "n": "1"}]),
            ("coalesce(e.taskId,'') AS taskId, coalesce(e.criterionId,'') AS criterionId", []),
            ("criteriaCount", []),
            ("coalesce(e.resolvedBy,'') AS resolvedBy, coalesce(e.at,'')", []),
            ("r.verdict AS verdict, r.reviewer AS reviewer", []),
        ]
        with _fake_graph(routes):
            text = _capture(wf.cmd_status, _args())
        self.assertNotIn("awaiting owner", text)
        self.assertNotIn("open escalations", text)


class TestPackDashboard(unittest.TestCase):
    def _routes(self):
        return [
            ("t.streamId AS streamId",
             [{"id": "t1", "state": "IN_PROGRESS", "title": "T", "streamId": "s",
               "ytIssue": "", "highRisk": "", "implementerModel": ""}]),
            ("HAS_CRITERION",
             [{"id": "c1", "text": "a human decision is needed", "kind": "manual"},
              {"id": "c2", "text": "the artifact exists", "kind": "artifact"}]),
            # Evidence on c2 carries the two NEW kinds, so the pack must render them as review and screenshot.
            ("HAS_EVIDENCE",
             [{"id": "ev1", "criterionId": "c2", "kind": "review", "ref": "pass by sonnet", "producedBy": ""},
              {"id": "ev2", "criterionId": "c2", "kind": "screenshot", "ref": "/tmp/board.png", "producedBy": ""}]),
            ("r.verdict AS verdict, r.reviewer AS reviewer", []),
            # The task's own escalations: c1 is parked on the owner by an open escalation.
            ("e.taskId = $id",
             [{"id": "esc1", "taskId": "t1", "criterionId": "c1", "resolved": "false",
               "resolvedBy": "", "reason": "needs a human call"}]),
            ("DEPENDS_ON", []),
        ]

    def test_pack_marks_the_awaiting_owner_criterion(self):
        with _fake_graph(self._routes()):
            text = _capture(wf.cmd_pack, _args(task="t1"))
        self.assertIn("[WAIT]", text)
        self.assertIn("awaiting owner (escalation esc1): needs a human call", text)

    def test_pack_renders_the_new_evidence_kinds(self):
        with _fake_graph(self._routes()):
            text = _capture(wf.cmd_pack, _args(task="t1"))
        self.assertIn("evidence (review)", text)
        self.assertIn("evidence (screenshot)", text)

    def test_pack_drops_the_wait_mark_once_the_escalation_resolves(self):
        # The clear is derived, so a resolved escalation must leave no WAIT mark and no awaiting-owner line
        # in the rendered pack, not only in the pure gate.
        routes = self._routes()
        routes[4] = ("e.taskId = $id",
                     [{"id": "esc1", "taskId": "t1", "criterionId": "c1", "resolved": "true",
                       "resolvedBy": "owner", "reason": "needs a human call"}])
        with _fake_graph(routes):
            text = _capture(wf.cmd_pack, _args(task="t1"))
        self.assertNotIn("[WAIT]", text)
        self.assertNotIn("awaiting owner (escalation", text)


class TestEscalateRefusals(unittest.TestCase):
    """The three ways wf escalate --criterion must refuse before it writes anything: no --task to anchor
    it, an unknown criterion and a criterion that belongs to another task."""
    def _esc_args(self, **kw):
        base = dict(reason="a human call", task=None, stream=None, criterion=None, by="agent", id=None)
        base.update(kw)
        return _args(**base)

    def test_criterion_without_task_refuses(self):
        with _fake_graph([]):
            code, _, err = _run(wf.cmd_escalate, self._esc_args(criterion="c1"))
        self.assertEqual(code, 1)
        self.assertIn("--criterion needs --task", err)

    def test_unknown_criterion_refuses(self):
        # _fetch_criterion finds no row, so the criterion is unknown.
        routes = [("MATCH (c:AcceptanceCriterion {product:$product, id:$id})", [])]
        with _fake_graph(routes):
            code, _, err = _run(wf.cmd_escalate, self._esc_args(task="t1", criterion="nope"))
        self.assertEqual(code, 1)
        self.assertIn("no AcceptanceCriterion", err)

    def test_criterion_of_another_task_refuses(self):
        routes = [("MATCH (c:AcceptanceCriterion {product:$product, id:$id})",
                   [{"id": "c1", "kind": "manual", "taskId": "other-task"}])]
        with _fake_graph(routes):
            code, _, err = _run(wf.cmd_escalate, self._esc_args(task="t1", criterion="c1"))
        self.assertEqual(code, 1)
        self.assertIn("belongs to task 'other-task'", err)


if __name__ == "__main__":
    unittest.main()
