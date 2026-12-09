#!/usr/bin/env python3
"""
wfgate - the pure decision logic behind the wf completion and deferral gates. No I/O and no graph access,
so it is unit-testable in isolation. wf fetches the task, its criteria, evidence and reviews from the
graph and calls these functions; the DONE and DEFERRED transitions exist only through here, which is what
makes "done" a checked state rather than a self-report.
"""
import re

DEFAULT_MARKERS = ["TODO", "FIXME", "XXX", "HACK", "stub", "NotImplemented",
                   "NotImplementedError", "@Disabled", "@Ignore", ".skip",
                   "for now", "simplified", "temporary", "placeholder"]

_IDENTISH = re.compile(r"^[A-Za-z]\w*$")


def _marker_re(marker):
    # Identifier-like markers match on word boundaries so they are not found inside a longer word; phrase
    # and symbol markers match as a literal substring. All case-insensitive: this is a floor, not a read.
    if _IDENTISH.match(marker):
        return re.compile(r"\b" + re.escape(marker) + r"\b", re.IGNORECASE)
    return re.compile(re.escape(marker), re.IGNORECASE)


def scan_diff(diff_text, markers=None):
    """Scan the ADDED lines of a unified diff (lines starting with a single '+', not '+++') for
    provisional-work markers. Returns a list of (marker, line_index, line_text). Context and removed lines
    are ignored, so only code the change introduces is judged. Empty list means clean."""
    markers = markers or DEFAULT_MARKERS
    compiled = [(m, _marker_re(m)) for m in markers]
    findings = []
    for i, line in enumerate((diff_text or "").splitlines(), start=1):
        if not line.startswith("+") or line.startswith("+++"):
            continue
        added = line[1:]
        for m, rx in compiled:
            if rx.search(added):
                findings.append((m, i, added.strip()))
    return findings


def done_blockers(task, criteria, evidences, reviews):
    """Why task may NOT move to DONE, as a list of human-readable reasons (empty = may proceed). Pure.
    task: {state, ...}; criteria: [{id, text, ...}]; evidences: [{criterionId, ...}]; reviews:
    [{verdict, reviewer, implementerModel}]. The caller runs the diff scan and the tests and records their
    outcome as evidence rows before calling this, so the function itself stays pure."""
    reasons = []
    state = task.get("state")
    if state != "IN_REVIEW":
        reasons.append(f"task is {state}, it must be IN_REVIEW before DONE (use: wf submit)")
    satisfied = {e.get("criterionId") for e in evidences if e.get("criterionId")}
    for c in criteria:
        if c.get("id") not in satisfied:
            reasons.append(f"acceptance criterion '{c.get('id')}' ({(c.get('text') or '')[:60]}) "
                           f"has no satisfying evidence")
    passing = [r for r in reviews if r.get("verdict") == "pass"]
    if not passing:
        reasons.append("no Review with verdict=pass exists")
    else:
        # Fail closed: a pass counts toward the cross-model requirement only when it records an
        # implementer model that differs from the reviewer. A pass that does not record the implementer
        # model cannot PROVE it was a different-model review, so it does not satisfy the gate.
        cross = [r for r in passing
                 if r.get("implementerModel") and r.get("reviewer")
                 and r.get("reviewer") != r.get("implementerModel")]
        if not cross:
            if any(not r.get("implementerModel") for r in passing):
                reasons.append("a passing Review does not record the implementer model, so a "
                               "different-model review cannot be proven; record it with "
                               "wf review --implementer <model>")
            else:
                reasons.append("the only passing Review is by the same model that implemented the work; "
                               "a different model must review")
    return reasons


def defer_blockers(task_id, escalations, approved_by, approver):
    """Why task may NOT move to DEFERRED (empty = may proceed). A deferral needs the configured approver
    and a resolved Escalation that the approver signed off for this task. No agent may self-approve."""
    reasons = []
    if approved_by != approver:
        reasons.append(f"deferral must be approved by '{approver}', not '{approved_by}'; "
                       f"no agent may self-approve a deferral")
    ok = [e for e in escalations
          if e.get("taskId") == task_id
          and str(e.get("resolved")).lower() == "true"
          and e.get("resolvedBy") == approver]
    if not ok:
        reasons.append(f"no resolved Escalation approved by '{approver}' exists for task '{task_id}' "
                       f"(raise one with wf escalate, then {approver} resolves it)")
    return reasons
