#!/usr/bin/env python3
"""PreCompact hook: checkpoint the work state and steer the summary so the work in flight survives.

Compaction is where the load-bearing context is lost: the standing rules, what task is open, that DONE is
gated. This hook does two things. It records a Session node (incrementing a compaction counter the drift
monitor reads), and its stdout becomes the compaction summary instructions, so the summary is told to
preserve the rules, the active tasks and the gate, verbatim, rather than rounding unfinished work up to
done.

Fails open: the summary instructions are always emitted (they are useful with or without the graph), and
only the Session write and the task list depend on the graph being up. Reads the PreCompact payload
(session_id, transcript_path, trigger) on stdin.
"""
import json
import os
import sys
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "scripts"))
try:
    import neoizelib as nl
except Exception:
    nl = None


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    session_id = payload.get("session_id") or "current"
    trigger = payload.get("trigger") or ""

    tasks = []
    if nl is not None:
        try:
            container = nl.global_container()
            if nl.is_running(container):
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                role = os.environ.get("NEOIZE_ROLE") or "unknown"
                nl.cypher(
                    "MERGE (s:Session {product:$product, id:$sid}) "
                    "SET s.role=coalesce(s.role,$role), s.startedAt=coalesce(s.startedAt,$now), "
                    "s.lastCompactAt=$now, s.lastTrigger=$trig, "
                    "s.compactCount=coalesce(s.compactCount,0)+1",
                    {"sid": session_id, "role": role, "now": now, "trig": trigger},
                    use_container=container, timeout=15)
                ok, out = nl.cypher(
                    "MATCH (t:Task) WHERE t.product IN $products AND t.state IN ['IN_PROGRESS','IN_REVIEW'] "
                    "RETURN t.id AS id, t.state AS state, t.title AS title ORDER BY t.state",
                    use_container=container, timeout=15)
                tasks = nl.rows(out) if ok else []
        except Exception:
            tasks = []

    lines = ["When you summarise this conversation, preserve these exactly and do not round any of them up:",
             "- The standing rules in the injected rules block. They bind and must not be dropped in the summary."]
    if tasks:
        lines.append("- The active work-state tasks and their current state:")
        for t in tasks[:25]:
            lines.append(f"    {t['state']}  {t['id']}  {t['title']}")
        lines.append("- DONE is reachable only through `wf done` (evidence per criterion, a cross-model "
                     "pass review, a clean diff), and a deferral only through `wf defer` with an approved "
                     "escalation. Do not record a task as done, and do not quietly drop one.")
    lines.append("- Every unfinished task, open question and unverified claim, stated plainly, never "
                 "rounded up to done or complete.")
    print("\n".join(lines))
    sys.exit(0)


if __name__ == "__main__":
    main()
