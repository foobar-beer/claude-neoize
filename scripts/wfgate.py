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
    if not criteria:
        reasons.append("task has no acceptance criteria, so DONE cannot be meaningfully checked; "
                       "add at least one with wf criterion (an empty criteria list must never pass the gate)")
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


SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def drift_findings(tasks, escalations, reviews, sessions=None, approver="owner",
                   max_open_escalations=3, escalation_stale_hours=4.0, session_age_hours=6.0):
    """Drift detection over the work-state graph. Returns a list of {code, severity, message},
    most severe first (empty = no drift). Pure: the caller fetches the rows and precomputes ages.

    Inputs:
      tasks:       [{id, state, criteriaCount}]
      escalations: [{id, taskId, resolved, resolvedBy, ageHours}]
      reviews:     [{taskId, verdict, reviewer}]
      sessions:    [{id, role, ageHours}]

    It covers only what the graph can answer. The live-runtime drift signals in the design (a live
    context percentage, usage-pool burn, the compaction count, free-text scope negotiation, a lead's
    topic span, a model or effort mismatch) need a session surface the graph does not hold, so they
    are left to a live hook rather than guessed here. Reporting a blind spot beats a false clean."""
    def _truthy(v):
        return str(v).strip().lower() in ("true", "1", "yes")

    findings = []
    started = {"IN_PROGRESS", "IN_REVIEW", "DONE"}

    # 1. work with no acceptance criteria (started, in review or already DONE). A DONE task with none is
    #    the vacuous-pass hole the gate now also blocks; drift still reports any that predate the fix.
    for t in tasks or []:
        if t.get("state") in started and int(t.get("criteriaCount") or 0) == 0:
            done = t.get("state") == "DONE"
            findings.append({
                "code": "DRIFT_NO_CRITERIA", "severity": "high" if done else "medium",
                "message": f"task '{t.get('id')}' {'reached DONE' if done else 'is ' + str(t.get('state'))} "
                           f"with no acceptance criteria"})

    # 2. escalation backlog and staleness (open = not resolved)
    open_esc = [e for e in (escalations or []) if not _truthy(e.get("resolved"))]
    if len(open_esc) > max_open_escalations:
        findings.append({"code": "DRIFT_ESCALATION_BACKLOG", "severity": "high",
                         "message": f"{len(open_esc)} open escalations (over {max_open_escalations})"})
    stale = [e for e in open_esc if (e.get("ageHours") or 0) > escalation_stale_hours]
    if stale:
        oldest = max(stale, key=lambda e: e.get("ageHours") or 0)
        findings.append({"code": "DRIFT_ESCALATION_STALE", "severity": "high",
                         "message": f"escalation '{oldest.get('id')}' has been open "
                                    f"{oldest.get('ageHours'):.1f}h (over {escalation_stale_hours}h)"})

    # 3. an unresolved reviewer disagreement on one task (distinct reviewers on opposite verdicts)
    by_task = {}
    for r in reviews or []:
        by_task.setdefault(r.get("taskId"), []).append(r)
    for tid, rs in by_task.items():
        passers = {r.get("reviewer") for r in rs if r.get("verdict") == "pass"}
        against = {r.get("reviewer") for r in rs if r.get("verdict") in ("fail", "needs-changes")}
        if (passers - against) and (against - passers):
            findings.append({"code": "DRIFT_REVIEW_DISAGREEMENT", "severity": "high",
                             "message": f"task '{tid}' has an unresolved reviewer disagreement "
                                        f"(pass: {sorted(passers)}; against: {sorted(against)})"})

    # 4. a DEFERRED task with no escalation resolved by the approver (an unapproved deferral)
    approved = {e.get("taskId") for e in (escalations or [])
                if _truthy(e.get("resolved")) and e.get("resolvedBy") == approver}
    for t in tasks or []:
        if t.get("state") == "DEFERRED" and t.get("id") not in approved:
            findings.append({"code": "DRIFT_UNAPPROVED_DEFERRAL", "severity": "high",
                             "message": f"task '{t.get('id')}' is DEFERRED with no escalation "
                                        f"resolved by '{approver}'"})

    # 5. a long-running lead session
    for s in sessions or []:
        if s.get("role") == "lead" and (s.get("ageHours") or 0) > session_age_hours:
            findings.append({"code": "DRIFT_SESSION_AGE", "severity": "medium",
                             "message": f"lead session '{s.get('id')}' has run "
                                        f"{s.get('ageHours'):.1f}h (over {session_age_hours}h)"})

    findings.sort(key=lambda f: SEVERITY_ORDER.get(f.get("severity"), 9))
    return findings
