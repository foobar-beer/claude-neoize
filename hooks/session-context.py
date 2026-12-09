#!/usr/bin/env python3
"""SessionStart hook: inject the work-state pack so a session sees what is in flight.

Work state (streams, tasks, escalations) lives only in the graph, so a session resuming or a session
after compaction has no way to know what is open unless it is told. This emits this product's open tasks
and any open escalations through hookSpecificOutput.additionalContext, so the session starts already
aware of the work in flight and can resume a task's full context with `wf pack <id>`.

Fails open by design: no graph, no Docker, a slow query or an empty board injects nothing and never
blocks the session. It reads the global server where work state always lives, scoped to this product.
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

CAP = 9000


def main():
    try:
        json.load(sys.stdin)  # the SessionStart payload is read and not otherwise needed
    except Exception:
        pass

    try:
        container = nl.global_container()
        if not nl.is_running(container):
            sys.exit(0)
    except Exception:
        sys.exit(0)

    try:
        ok, out = nl.cypher(
            "MATCH (t:Task) WHERE t.product IN $products AND NOT t.state IN ['DONE','DEFERRED','CANCELLED'] "
            "RETURN t.state AS state, t.id AS id, coalesce(t.ytIssue,'') AS yt, t.title AS title "
            "ORDER BY t.state", use_container=container, timeout=15)
        if not ok:
            sys.exit(0)
        tasks = nl.rows(out)
        if not tasks:
            sys.exit(0)  # nothing open: say nothing

        lines = [f"Work state for product '{nl.product()}' ({len(tasks)} open task(s)):"]
        for r in tasks[:25]:
            yt = f" [{r['yt']}]" if r.get("yt") else ""
            lines.append(f"  {r['state']:<12} {r['id']}{yt}  {r['title']}")
        if len(tasks) > 25:
            lines.append(f"  ... and {len(tasks) - 25} more")

        ok2, out2 = nl.cypher(
            "MATCH (e:Escalation) WHERE e.product IN $products AND coalesce(e.resolved,false)=false "
            "RETURN count(*) AS n", use_container=container, timeout=15)
        n = nl.scalar(out2) if ok2 else None
        if n and n != "0":
            lines.append(f"  open escalations needing a decision: {n}")

        # Drift one-liner from the single drift source (wf drift), so the session is told at the top when
        # the work state has slipped. Fails open: any error here injects no drift line and never blocks.
        try:
            import subprocess
            wf = os.path.join(_HERE, "..", "scripts", "wf")
            res = subprocess.run([sys.executable, wf, "drift", "--json"],
                                 capture_output=True, text=True, timeout=20)
            findings = json.loads(res.stdout or "[]")
            if findings:
                highs = sum(1 for f in findings if f.get("severity") == "high")
                suffix = f", {highs} high" if highs else ""
                lines.append(f"  drift: {len(findings)} finding(s){suffix} (run: wf drift)")
        except Exception:
            pass

        lines.append("Resume a task's full context (criteria, evidence, reviews) with: wf pack <id>")
        text = "\n".join(lines)
    except Exception:
        sys.exit(0)

    if len(text) > CAP:
        text = text[:CAP].rstrip() + "\n...(truncated)"
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": text,
        }
    }))
    sys.exit(0)


if __name__ == "__main__":
    main()
