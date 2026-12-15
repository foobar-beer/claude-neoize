#!/usr/bin/env python3
"""
wfgate - the pure decision logic behind the wf completion and deferral gates. No I/O and no graph access,
so it is unit-testable in isolation. wf fetches the task, its criteria, evidence and reviews from the
graph and calls these functions; the DONE and DEFERRED transitions exist only through here, which is what
makes "done" a checked state rather than a self-report.
"""
import re
from datetime import datetime, timezone

DEFAULT_MARKERS = ["TODO", "FIXME", "XXX", "HACK", "stub", "NotImplemented",
                   "NotImplementedError", "@Disabled", "@Ignore", ".skip",
                   "for now", "simplified", "temporary", "placeholder"]

_IDENTISH = re.compile(r"^[A-Za-z]\w*$")

# Comment-tag markers: words whose provisional-work meaning depends on being used AS a tag, not on the
# four letters appearing anywhere. They fire only in an actionable form (a comment tag or a TAG: / TAG(
# label), so a domain token like the task-state literal in a test, or the word in running prose, is not
# a false positive. A genuinely provisional in-string marker is still caught by its own dedicated marker,
# not by this one.
_TAG_MARKERS = {"TODO", "FIXME", "XXX", "HACK"}
_COMMENT_OPENER = r"(?:#|//|/\*|<!--|--|;|\*)"


def _marker_re(marker):
    # A comment-tag marker is actionable only when it follows a comment opener (with optional space) or is
    # immediately labelled with ':' or '('. Other markers keep the plain rules: identifier-like ones match
    # on word boundaries (not inside a longer word); phrase and symbol ones match as a literal substring.
    # All case-insensitive: this is a floor, not a read.
    if marker.upper() in _TAG_MARKERS:
        tag = re.escape(marker)
        return re.compile(rf"(?:{_COMMENT_OPENER}\s*{tag}\b)|(?:\b{tag}\b\s*[:(])", re.IGNORECASE)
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


# A task big enough to warrant an external second opinion: flagged high-risk, or a diff that adds more
# than this many lines. The threshold is a default the caller may override.
DEFAULT_BIGGER_TASK_LINES = 150


def added_line_count(diff_text):
    """Number of added lines in a unified diff (lines starting with a single '+', not the '+++' header).
    Pure."""
    n = 0
    for line in (diff_text or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            n += 1
    return n


def is_bigger_task(diff_text, high_risk=False, threshold=DEFAULT_BIGGER_TASK_LINES):
    """Whether a task needs an external second opinion: it is flagged high-risk, or its diff adds more
    than `threshold` lines. Pure, so the gate stays testable and the CLI only supplies the inputs."""
    return bool(high_risk) or added_line_count(diff_text) > threshold


# --------------------------------------------------------------------------- integration gate (merge-check)
# A branch can be green on its own and still turn main RED once merged, because the DONE gate only ever sees
# the branch in isolation. Two branches that each pass alone can leave main broken when both land. neoize #33
# was cut from main before #32 merged. A test helper never got an argument #33's code had begun reading, so
# merged main errored on three tests while each branch was green. The durable fix is to judge the MERGE
# RESULT rather than the branch. Trial-merge the branch into current origin/main in a throwaway worktree and
# run the suite there. These helpers are the pure decision half; the CLI does the git work and the run, then
# hands the outcomes here so the verdict stays testable without a repo.

def stale_base_note(base_is_ancestor):
    """A warning when the branch does not already contain current origin/main (its base is behind), or None.

    base_is_ancestor is the result of `git merge-base --is-ancestor <base> <branch>`, which is True when the
    branch holds every commit on the base. A stale base is not a hard block on its own here, since the merge-result
    run below is the real catch, but it is exactly the shape that produced the #32 + #33 break, so it is
    surfaced loudly with the fix. Pure."""
    if base_is_ancestor:
        return None
    return ("the branch base is behind current origin/main (the branch does not contain every commit on "
            "origin/main), the shape that lets two green branches leave main RED; rebase onto current "
            "origin/main and re-run the suite, or rely on the merge-result run below")


def merge_check_blockers(merge_conflict, merged_test_rc, merge_error=None):
    """Why a trial merge of the branch into current origin/main is NOT safe to land, as a list of
    human-readable reasons (empty = the merge result is clean and green). Pure.

    merge_conflict: the branch does not merge cleanly into current origin/main.
    merged_test_rc: the suite's exit code run ON THE MERGE RESULT. 0 is green; None means it was not run,
    which happens only when the merge itself failed. A non-zero, non-None code is a RED merged tree even
    when the branch was green alone, the case this gate exists to catch before a merge.
    merge_error: a non-conflict reason the trial merge could not complete (a missing git identity, say). It
    is reported as itself, never relabelled as a conflict, so the failure is not misdiagnosed."""
    reasons = []
    if merge_error:
        reasons.append(f"the trial merge could not be completed and this is NOT a merge conflict: "
                       f"{merge_error}. Fix the cause in the checkout running the check, then re-run")
        return reasons
    if merge_conflict:
        reasons.append("the branch does not merge cleanly into current origin/main (merge conflict); merge "
                       "origin/main into the branch or rebase onto it, resolve, then re-run")
        return reasons
    if merged_test_rc not in (0, None):
        reasons.append(f"the test suite is RED on the branch merged into current origin/main "
                       f"(exit {merged_test_rc}) though the branch may be green alone; a change on "
                       f"origin/main and one on this branch conflict in substance, not in text, so rebase "
                       f"onto current origin/main, fix the break, then re-run before merging")
    return reasons


def merge_check_done_blocker(diff_is_empty, current_base_sha, current_branch_sha, latest_merge_check,
                             allow_stale_merge=False):
    """Why the fresh-merge-check requirement blocks DONE, as one human-readable reason or None (satisfied).
    Pure. This is what couples the DONE gate to merge-check so the integration proof is enforced, not an
    opt-in a lead has to remember. The CLI resolves the inputs (cheap git reads for the two current shas, the
    latest recorded row for latest_merge_check) and records any waiver; this only decides.

    A pass is bound to BOTH commits it was taken at, the origin/main HEAD it merged against (baseSha) and the
    branch HEAD it tested (branchSha). Either one moving makes the pass stale, so the gate cannot be fooled by
    merge-checking a clean branch then pushing a breaking commit while origin/main stands still.

    diff_is_empty: the task's supplied diff is empty, so there is nothing to merge (an ops or no-branch task)
      and the requirement does not apply. This is the exemption that keeps those tasks working.
    current_base_sha: current origin/main HEAD as the CLI resolved it, or None when it could not be read.
    current_branch_sha: the current HEAD of the branch the recorded check tested, or None when unresolvable.
    latest_merge_check: the most recent recorded merge-check as {verdict, baseSha, branchSha}, or None.
    allow_stale_merge: the lead waived the requirement with a reason (the CLI records the waiver as Evidence)."""
    if diff_is_empty:
        return None
    if allow_stale_merge:
        return None
    if not current_base_sha:
        return ("the fresh-merge-check requirement cannot be verified because current origin/main HEAD "
                "could not be resolved here; run wf done where origin/main is readable, or waive with "
                "--allow-stale-merge --reason")
    if not latest_merge_check:
        return ("no merge-check has been recorded for this task, so its merge into current origin/main is "
                "unproven; run `wf merge-check --task <id> --test-cmd <suite>` against current origin/main, "
                "then re-run (or waive with --allow-stale-merge --reason)")
    verdict = latest_merge_check.get("verdict")
    if verdict != "pass":
        return (f"the latest merge-check for this task is '{verdict}', not a pass; fix the merge into "
                f"current origin/main and re-run `wf merge-check --task <id>` before DONE")
    recorded_base = latest_merge_check.get("baseSha")
    if recorded_base != current_base_sha:
        return (f"the recorded merge-check passed against origin/main {str(recorded_base)[:12]} but "
                f"origin/main is now {str(current_base_sha)[:12]}; main moved since the check, so the pass "
                f"is stale - re-run `wf merge-check --task <id>` against current origin/main before DONE")
    recorded_branch = latest_merge_check.get("branchSha")
    if recorded_branch:
        if not current_branch_sha:
            return ("the branch the merge-check tested cannot be resolved here, so the gate cannot confirm "
                    "the branch has not moved since the check; run wf done from the branch's checkout (or "
                    "pass --repo), or waive with --allow-stale-merge --reason")
        if recorded_branch != current_branch_sha:
            return (f"the branch moved since the merge-check passed (it tested {str(recorded_branch)[:12]} "
                    f"but the branch is now {str(current_branch_sha)[:12]}); a commit was added after the "
                    f"check, so re-run `wf merge-check --task <id>` before DONE")
    return None


def parse_iso(s):
    """An ISO-8601 timestamp as an aware datetime (UTC assumed when naive), or None when it will not
    parse. Pure. A None return is a parse FAILURE the caller must surface, never silently treat as clean."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except Exception:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def age_hours(iso, now=None):
    """Hours between an ISO-8601 timestamp and now, or None when it will not parse. Pure, with an
    injectable now for tests."""
    dt = parse_iso(iso)
    if dt is None:
        return None
    return ((now or datetime.now(timezone.utc)) - dt).total_seconds() / 3600.0


# Reviewer families. The cross-model DONE pass must come from a Claude-family reviewer on a different
# model than the implementer. Any reviewer whose name carries none of these tokens is treated as an
# external second opinion (Grok today, another vendor tomorrow): it is recorded and surfaced, but it
# never satisfies the cross-model pass. Reviewer names are model ids, so an allowlist of family tokens
# is stable where a denylist of external vendors would rot.
CLAUDE_FAMILY_TOKENS = ("claude", "opus", "sonnet", "haiku", "fable")


def is_claude_family(reviewer):
    """True when the reviewer name denotes a Claude-family model. Pure, case-insensitive."""
    name = str(reviewer or "").lower()
    return any(tok in name for tok in CLAUDE_FAMILY_TOKENS)


def is_external_reviewer(reviewer):
    """True when the reviewer is an external second opinion (not Claude-family). Pure."""
    return not is_claude_family(reviewer)


def _truthy(v):
    """Whether a value read back from the graph means true. cypher-shell returns booleans stringified, so
    'true', '1' and 'yes' all count. Pure."""
    return str(v).strip().lower() in ("true", "1", "yes")


def awaiting_owner_criteria(escalations):
    """The acceptance-criterion ids currently parked on the human owner: those named by an OPEN
    (unresolved) Escalation. Derived from the escalation, so resolving it clears the state and there is no
    separate flag to fall out of sync. Pure."""
    return {e.get("criterionId") for e in (escalations or [])
            if e.get("criterionId") and not _truthy(e.get("resolved"))}


def awaiting_owner_tasks(escalations):
    """The task ids parked on the human owner: those with an OPEN Escalation, whether or not it names a
    specific criterion. This is what lets the dashboard tell parked-on-a-human apart from parked-on-work.
    Pure."""
    return {e.get("taskId") for e in (escalations or [])
            if e.get("taskId") and not _truthy(e.get("resolved"))}


def format_awaiting_owner(task_ids, criterion_ids):
    """One dashboard line naming what is parked on the human owner (an open escalation to them), so the
    board separates parked-on-a-human from parked-on-work. Pure. Returns an empty string when nothing is
    parked, so the caller prints the line only when it has something to say."""
    tasks = sorted({t for t in (task_ids or []) if t})
    crits = sorted({c for c in (criterion_ids or []) if c})
    if not tasks and not crits:
        return ""
    noun = "task" if len(tasks) == 1 else "tasks"
    line = f"awaiting owner: {len(tasks)} {noun} parked on the human owner"
    if crits:
        cnoun = "criterion" if len(crits) == 1 else "criteria"
        line += f" ({len(crits)} {cnoun} named)"
    return line


def _latest_by_reviewer(reviews):
    """The most recent Review from each reviewer, keyed by reviewer name. 'at' is an ISO timestamp from
    one producer; a review with no parsable 'at' sorts oldest, so a dated review always supersedes an
    undated one and, for ties, the later input wins. Pure. This is what lets a pass supersede an earlier
    fail (and the reverse): the gate and the drift check judge each reviewer by their latest word."""
    _old = datetime.min.replace(tzinfo=timezone.utc)
    latest = {}
    for r in sorted(reviews or [], key=lambda x: parse_iso(x.get("at")) or _old):
        latest[r.get("reviewer")] = r
    return latest


def cross_model_passes(task, latest):
    """The passing reviews that satisfy the cross-model guarantee, taken from each reviewer's LATEST
    verdict (the `latest` map from _latest_by_reviewer). A review counts only when it is verdict=pass,
    from a Claude-family reviewer, and the reviewer model differs from the implementer. The task's own
    implementerModel is authoritative (the implementer records it about itself at wf start); a review's
    implementerModel is only a fallback for a task started before that was recorded. Pure.

    This is the one definition of a cross-model pass, used both for the DONE cross-model requirement and
    for satisfying a review-kind acceptance criterion, so the two can never diverge. A same-family pass or
    a failing / needs-changes review is never here, which is what keeps the guarantee from being weakened."""
    task_impl = task.get("implementerModel")
    out = []
    for r in latest.values():
        if r.get("verdict") != "pass" or not is_claude_family(r.get("reviewer")):
            continue
        impl = task_impl or r.get("implementerModel")
        if r.get("reviewer") and impl and r.get("reviewer") != impl:
            out.append(r)
    return out


def drift_exit_code(findings):
    """Process exit code for a drift run: 2 when any finding is high severity, else 0. Pure."""
    return 2 if any(f.get("severity") == "high" for f in findings) else 0


def query_failure_finding(failed_sources):
    """A high-severity drift finding when one or more work-state queries failed. The caller fails closed
    with this instead of letting a failed query collapse to an empty row set that reads as a clean graph.
    None when nothing failed. Pure."""
    if not failed_sources:
        return None
    return {"code": "DRIFT_QUERY_FAILED", "severity": "high",
            "message": ("a work-state query failed, so drift cannot be trusted and must not be reported "
                        f"clean (failed: {', '.join(failed_sources)}); check the graph and re-run")}


def done_blockers(task, criteria, evidences, reviews, bigger_task=False, allow_external_dissent=False):
    """Why task may NOT move to DONE, as a list of human-readable reasons (empty = may proceed). Pure.
    task: {state, ...}; criteria: [{id, text, ...}]; evidences: [{criterionId, ...}]; reviews:
    [{verdict, reviewer, implementerModel}]. The caller runs the diff scan and the tests and records their
    outcome as evidence rows before calling this, so the function itself stays pure.

    bigger_task: when True (diff over the threshold or a high-risk task) a current external review must
    exist before DONE, so the second-opinion step cannot be silently skipped. allow_external_dissent:
    when True an external reviewer's dissent is waived (the caller records the waiver and findings as
    Evidence). Neither affects the Claude-family cross-model pass, which is always required."""
    reasons = []
    state = task.get("state")
    if state != "IN_REVIEW":
        reasons.append(f"task is {state}, it must be IN_REVIEW before DONE (use: wf submit)")
    if not criteria:
        reasons.append("task has no acceptance criteria, so DONE cannot be meaningfully checked; "
                       "add at least one with wf criterion (an empty criteria list must never pass the gate)")
    # Reduce reviews to each reviewer's latest verdict first: both the review-kind criterion check below
    # and the cross-model pass requirement further down read from the same set, so they cannot diverge.
    latest = _latest_by_reviewer(reviews)
    cross_pass = cross_model_passes(task, latest)

    # A review-kind criterion is satisfied by a passing cross-model review mapped to it, with no
    # hand-attached manual evidence: either a review explicitly carries this criterion's id (wf review
    # --criterion), or, when the task has exactly ONE review-kind criterion, any cross-model pass
    # auto-maps to it. With several review-kind criteria the mapping must be explicit, so a single pass is
    # never silently credited to the wrong one. A manual evidence node still satisfies it too, so the old
    # path keeps working.
    satisfied = {e.get("criterionId") for e in evidences if e.get("criterionId")}
    review_criteria_ids = [c.get("id") for c in criteria if c.get("kind") == "review"]
    auto_target = review_criteria_ids[0] if len(review_criteria_ids) == 1 else None
    mapped = {r.get("criterionId") for r in cross_pass if r.get("criterionId")}
    for c in criteria:
        cid = c.get("id")
        if cid in satisfied:
            continue
        if c.get("kind") == "review":
            if cid in mapped or (auto_target == cid and cross_pass):
                continue
            head = (f"acceptance criterion '{cid}' ({(c.get('text') or '')[:60]}) is a review-kind "
                    f"criterion with no satisfying evidence")
            if not cross_pass:
                reasons.append(head + "; record a passing cross-model review (a Claude-family reviewer "
                               f"on a model different from the implementer), or map one to it with "
                               f"wf review --criterion {cid}")
            else:
                reasons.append(head + "; a passing cross-model review exists but is not mapped to it, "
                               f"so map it with wf review --criterion {cid} (a review auto-maps only when "
                               f"the task has exactly one review-kind criterion)")
            continue
        reasons.append(f"acceptance criterion '{cid}' ({(c.get('text') or '')[:60]}) "
                       f"has no satisfying evidence")
    # Fail closed and loud when the reviews cannot be ordered: if a reviewer has more than one verdict
    # and any of them lacks a parsable timestamp, the latest cannot be determined, so the gate refuses
    # to guess. This is the durable guard for the wiring (the gate query must supply each review's 'at').
    by_reviewer = {}
    for r in reviews:
        by_reviewer.setdefault(r.get("reviewer"), []).append(r)
    for who, rs in by_reviewer.items():
        if len(rs) > 1 and any(parse_iso(r.get("at")) is None for r in rs):
            reasons.append(f"reviewer '{who}' has multiple verdicts but at least one lacks a parsable "
                           f"timestamp, so the latest cannot be determined; the gate will not guess "
                           f"(record reviews through wf so each carries an 'at')")

    # Judge each reviewer by their LATEST verdict, not by any pass ever recorded: a pass that a later
    # fail from the same reviewer supersedes must not satisfy the gate, and an outstanding objection
    # blocks DONE until a later pass resolves it. `latest` was computed at the top of the function.

    # A Claude-family reviewer's dissent is a hard block, resolved only by a later pass from that same
    # reviewer and never waived. An external reviewer's dissent is a second opinion and routes to the
    # waivable path below, so it is surfaced but does not hard block.
    for r in latest.values():
        if is_claude_family(r.get("reviewer")) and r.get("verdict") in ("fail", "needs-changes"):
            reasons.append(f"reviewer '{r.get('reviewer')}' last returned {r.get('verdict')}, which is "
                           f"unresolved; it must be superseded by a later pass from that reviewer")

    # External second opinion (Grok today, another vendor later). On a bigger task a current external
    # review must exist at all, so the step cannot be silently skipped; an inconclusive result satisfies
    # that, since the attempt was made and recorded. An external dissent (fail or needs-changes) does not
    # hard block, but it is never ignored: DONE refuses until it is addressed or waived.
    ext_latest = [r for r in latest.values() if is_external_reviewer(r.get("reviewer"))]
    if bigger_task and not ext_latest:
        reasons.append("this is a bigger task (diff over the threshold or flagged high-risk), so a current "
                       "external review is required before DONE (run grok-review); an inconclusive result "
                       "also satisfies this")
    ext_dissent = [r for r in ext_latest if r.get("verdict") in ("fail", "needs-changes")]
    if ext_dissent and not allow_external_dissent:
        worst = ext_dissent[0]
        reasons.append(f"external reviewer '{worst.get('reviewer')}' last returned {worst.get('verdict')}; "
                       f"a second opinion dissent does not hard block but is not ignored either, so DONE "
                       f"refuses until it is addressed or waived with wf done --allow-external-dissent "
                       f"--reason")

    # The cross-model pass is Claude-family only: an external review never satisfies it.
    claude_pass = [r for r in latest.values()
                   if r.get("verdict") == "pass" and is_claude_family(r.get("reviewer"))]
    if not claude_pass:
        reasons.append("no current Review with verdict=pass from a Claude-family reviewer exists (each "
                       "reviewer counts only by their latest verdict; a pass superseded by a later fail "
                       "does not count, and an external second opinion does not satisfy the cross-model pass)")
    else:
        # Fail closed: a pass counts toward the cross-model requirement only when the implementer model
        # is known AND differs from the reviewer. The task's own implementerModel is authoritative,
        # because the implementer records it about itself at wf start; no agent reports another agent's
        # model, so a reviewer cannot fabricate a false difference. A review's implementerModel is only a
        # fallback for a task started before that model was recorded. A pass that cannot prove a
        # different-model review does not satisfy the gate. cross_pass (computed at the top) is that set.
        task_impl = task.get("implementerModel")

        def _impl_of(review):
            return task_impl or review.get("implementerModel")

        if not cross_pass:
            if all(not _impl_of(r) for r in claude_pass):
                reasons.append("no implementer model is recorded, so a different-model review cannot be "
                               "proven; record it on the task with wf start --model <model> (preferred) "
                               "or on the review with wf review --implementer <model>")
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


TERMINAL = {"DONE", "DEFERRED", "CANCELLED"}


def drift_findings(tasks, escalations, reviews, approver="owner",
                   max_open_escalations=3, escalation_stale_hours=4.0):
    """Drift detection over the work-state graph. Returns a list of {code, severity, message},
    most severe first (empty = no drift). Pure: the caller fetches the rows and precomputes ages.

    Inputs:
      tasks:       [{id, state, criteriaCount}]
      escalations: [{id, taskId, resolved, resolvedBy, ageHours}]  (ageHours None = unparsable)
      reviews:     [{taskId, verdict, reviewer, at}]

    It covers only what the graph can answer. The live-runtime drift signals in the design (a live
    context percentage, usage-pool burn, the compaction count, free-text scope negotiation, a lead's
    topic span, a model or effort mismatch) need a session surface the graph does not hold, so they
    are left to a live hook rather than guessed here. Session duration is in that set too: a Session
    node is stamped at its first compaction and never closed, so its age is not a usable session length
    and is deliberately not reported here. Reporting a blind spot beats a false clean."""
    findings = []
    # BLOCKED is included: a task that was worked and stalled with no criteria is as incomplete as one
    # in progress. A task not yet started is excluded, since it may still gain its criteria before work.
    started = {"IN_PROGRESS", "IN_REVIEW", "BLOCKED", "DONE"}

    # 1. work with no acceptance criteria. A DONE task with none is the vacuous-pass hole the gate now
    #    also blocks; drift still reports any that predate the fix.
    for t in tasks or []:
        if t.get("state") in started and int(t.get("criteriaCount") or 0) == 0:
            done = t.get("state") == "DONE"
            findings.append({
                "code": "DRIFT_NO_CRITERIA", "severity": "high" if done else "medium",
                "message": f"task '{t.get('id')}' {'reached DONE' if done else 'is ' + str(t.get('state'))} "
                           f"with no acceptance criteria"})

    # 2. escalation backlog and staleness (open = not resolved). An open escalation whose timestamp will
    #    not parse is surfaced, never silently treated as fresh: a blind spot reported beats a false clean.
    open_esc = [e for e in (escalations or []) if not _truthy(e.get("resolved"))]
    if len(open_esc) > max_open_escalations:
        findings.append({"code": "DRIFT_ESCALATION_BACKLOG", "severity": "high",
                         "message": f"{len(open_esc)} open escalations (over {max_open_escalations})"})
    undated = [e for e in open_esc if e.get("ageHours") is None]
    if undated:
        findings.append({"code": "DRIFT_UNDATED_ESCALATION", "severity": "medium",
                         "message": f"{len(undated)} open escalation(s) have no parsable timestamp, so "
                                    f"staleness cannot be checked (e.g. '{undated[0].get('id')}')"})
    stale = [e for e in open_esc if isinstance(e.get("ageHours"), (int, float))
             and e["ageHours"] > escalation_stale_hours]
    if stale:
        oldest = max(stale, key=lambda e: e.get("ageHours"))
        findings.append({"code": "DRIFT_ESCALATION_STALE", "severity": "high",
                         "message": f"escalation '{oldest.get('id')}' has been open "
                                    f"{oldest.get('ageHours'):.1f}h (over {escalation_stale_hours}h)"})

    # 3. an unresolved reviewer disagreement on one non-terminal task. Judge each reviewer by their
    #    LATEST verdict, so the normal round trip (A needs-changes, implementer fixes, B passes) does not
    #    trip this, and only a standing split (one reviewer's latest is pass, another's is against) does.
    #    A DONE or DEFERRED task is past this: reaching DONE already required a current cross-model pass.
    task_state = {t.get("id"): t.get("state") for t in (tasks or [])}
    by_task = {}
    for r in reviews or []:
        by_task.setdefault(r.get("taskId"), []).append(r)
    for tid, rs in by_task.items():
        if task_state.get(tid) in TERMINAL:
            continue
        latest = _latest_by_reviewer(rs)
        passers = {w for w, r in latest.items() if r.get("verdict") == "pass"}
        against = {w for w, r in latest.items() if r.get("verdict") in ("fail", "needs-changes")}
        if passers and against:
            findings.append({"code": "DRIFT_REVIEW_DISAGREEMENT", "severity": "high",
                             "message": f"task '{tid}' has an unresolved reviewer disagreement "
                                        f"(latest pass: {sorted(passers)}; latest against: {sorted(against)})"})

    # 4. a DEFERRED task with no escalation resolved by the approver (an unapproved deferral)
    approved = {e.get("taskId") for e in (escalations or [])
                if _truthy(e.get("resolved")) and e.get("resolvedBy") == approver}
    for t in tasks or []:
        if t.get("state") == "DEFERRED" and t.get("id") not in approved:
            findings.append({"code": "DRIFT_UNAPPROVED_DEFERRAL", "severity": "high",
                             "message": f"task '{t.get('id')}' is DEFERRED with no escalation "
                                        f"resolved by '{approver}'"})

    findings.sort(key=lambda f: SEVERITY_ORDER.get(f.get("severity"), 9))
    return findings
