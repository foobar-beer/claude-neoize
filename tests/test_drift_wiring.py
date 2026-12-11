#!/usr/bin/env python3
"""Wiring test for wf _gather_drift: a failed work-state query must fail closed and loud, never collapse
into an empty row set that reads as 'no drift'. The pure helper is covered in test_wfgate; this guards the
integration in the wf CLI, where the swallow originally lived. No graph is needed: nl.cypher is stubbed.
Run with: python3 tests/test_drift_wiring.py"""
import os
import unittest
from importlib.machinery import SourceFileLoader

_HERE = os.path.dirname(os.path.abspath(__file__))
_WF = os.path.join(os.path.dirname(_HERE), "scripts", "wf")
wf = SourceFileLoader("wf", _WF).load_module()


class TestGatherDriftFailsClosed(unittest.TestCase):
    def setUp(self):
        self._cypher = wf.nl.cypher
        self._rows = wf.nl.rows
        self._approver = wf._approver
        wf._approver = lambda: "owner"

    def tearDown(self):
        wf.nl.cypher = self._cypher
        wf.nl.rows = self._rows
        wf._approver = self._approver

    def test_all_queries_failing_is_high_and_nonzero(self):
        wf.nl.cypher = lambda *a, **k: (False, "simulated graph error")
        findings = wf._gather_drift()
        codes = [f["code"] for f in findings]
        self.assertIn("DRIFT_QUERY_FAILED", codes)
        self.assertEqual(wf.wfgate.drift_exit_code(findings), 2)
        # names the sources that failed, so the operator knows what to check
        msg = next(f["message"] for f in findings if f["code"] == "DRIFT_QUERY_FAILED")
        for src in ("tasks", "escalations", "reviews"):
            self.assertIn(src, msg)

    def test_healthy_queries_do_not_inject_a_failure(self):
        wf.nl.cypher = lambda *a, **k: (True, "")
        wf.nl.rows = lambda out: []
        findings = wf._gather_drift()
        self.assertNotIn("DRIFT_QUERY_FAILED", [f["code"] for f in findings])
        self.assertEqual(wf.wfgate.drift_exit_code(findings), 0)


if __name__ == "__main__":
    unittest.main()
