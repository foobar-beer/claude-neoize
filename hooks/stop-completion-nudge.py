#!/usr/bin/env python3
"""Stop hook: nudge against stopping with a task still IN_PROGRESS, once.

The real wall on completion is the wf CLI refusing the DONE transition without evidence. This is the
nudge beside it: when a session tries to stop while a task is still IN_PROGRESS (started, not submitted,
not deferred), it blocks the stop once and says to finish it, submit it, or escalate and defer it, rather
than stopping with work silently unfinished. It fires once per stop sequence (stop_hook_active guards the
loop) and the 8-continuation cap is the backstop.

A task that is IN_REVIEW counts as handed off, so it does not trigger the nudge. Fails open: no graph, no
Docker or an empty board lets the stop through. Reads the Stop payload on stdin.
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "scripts"))
try:
    import neoizelib as nl
except Exception:
    sys.exit(0)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    # Already nudged in this stop sequence: let the session stop, do not nag.
    if payload.get("stop_hook_active"):
        sys.exit(0)

    try:
        container = nl.global_container()
        if not nl.is_running(container):
            sys.exit(0)
        ok, out = nl.cypher(
            "MATCH (t:Task) WHERE t.product IN $products AND t.state = 'IN_PROGRESS' "
            "RETURN t.id AS id, t.title AS title",
            use_container=container, timeout=15)
        tasks = nl.rows(out) if ok else []
    except Exception:
        sys.exit(0)

    if not tasks:
        sys.exit(0)

    names = ", ".join(f"{t['id']} ({t['title']})" for t in tasks[:5])
    more = "" if len(tasks) <= 5 else f" and {len(tasks) - 5} more"
    sys.stderr.write(
        f"Hold on before stopping: {len(tasks)} task(s) are still IN_PROGRESS: {names}{more}.\n"
        "Finish each through `wf done` (with evidence and a cross-model review), submit it for review with "
        "`wf submit`, or if it genuinely cannot be done now raise an escalation with `wf escalate` and "
        "defer it through `wf defer`. Do not stop with work silently unfinished, and do not report it done "
        "unless `wf done` accepted it. If everything is genuinely handed off, you may stop; this nudge "
        "fires once.\n"
    )
    sys.exit(2)


if __name__ == "__main__":
    main()
