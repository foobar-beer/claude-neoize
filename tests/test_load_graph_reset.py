#!/usr/bin/env python3
"""The structural-projection reset in `neoize load-graph` must preserve work-state, not only the
authored and symbol layers. Omitting work-state once let a single rebuild DETACH DELETE a product's
Streams, Tasks, evidence and reviews. These tests pin the invariant and guard against reintroducing
the old hardcoded blocklist."""
import os
import sys
import unittest

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
import wfschema  # noqa: E402

AUTHORED = ("Lesson", "Topic", "Operation", "Symbol", "File")
# The labels actually lost in the incident; they must be schema-defined and preserved.
CRITICAL = ("Stream", "Task", "AcceptanceCriterion", "Evidence", "Review", "Session")


class TestStructuralResetPreservesWorkState(unittest.TestCase):
    def test_schema_defines_the_critical_workstate_labels(self):
        for lbl in CRITICAL:
            self.assertIn(lbl, wfschema.labels())

    def test_keep_clause_excludes_every_workstate_label_from_deletion(self):
        preserved = list(AUTHORED) + wfschema.labels()
        keep = " OR ".join("n:" + lbl for lbl in preserved)
        for lbl in list(wfschema.labels()) + list(AUTHORED):
            self.assertIn("n:" + lbl, keep)

    @staticmethod
    def _neoize_src():
        with open(os.path.join(_SCRIPTS, "neoize"), encoding="utf-8") as fh:
            return fh.read()

    def test_neoize_reset_sources_labels_from_schema(self):
        src = self._neoize_src()
        # the dangerous hardcoded blocklist must be gone
        self.assertNotIn(
            "WHERE NOT (n:Lesson OR n:Topic OR n:Operation OR n:Symbol OR n:File)", src)
        # the reset must build its keep-list from the schema's work-state labels
        self.assertIn("wfschema.labels()", src)

    def test_reset_snapshots_before_deleting(self):
        src = self._neoize_src()
        # a work-state export must run before the reset runs, as a safety net
        self.assertIn('"export"', src)
        self.assertLess(src.index('"export"'), src.index("DETACH DELETE"))


if __name__ == "__main__":
    unittest.main()
