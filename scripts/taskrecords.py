#!/usr/bin/env python3
"""
taskrecords - keeps task records safe when neoize reloads the code graph.

Task records (streams, tasks, evidence, reviews) live only in the graph. They belong to the craftline
plugin, which may not be installed here. The reload deletes a product's nodes except for the labels it is
told to keep, so neoize has to know these labels by itself. A reload that did not know them once wiped a
product's tasks.
"""
import json
import os
from datetime import datetime

import neoizelib as nl

LABELS = ["Stream", "Task", "AcceptanceCriterion", "Evidence", "Review", "Deferral", "Escalation", "Blocker",
          "Contract", "Release", "Session", "UsageSample", "MergeCheck"]


def labels():
    """LABELS plus every label with a wf_<label>_key constraint. `wf migrate` creates one for each of its
    labels, so a label added there later is kept too. Raises when the graph does not answer."""
    found = nl.query_rows("SHOW CONSTRAINTS YIELD name, labelsOrTypes "
                          "WHERE name STARTS WITH 'wf_' AND name ENDS WITH '_key' "
                          "RETURN labelsOrTypes[0] AS label")
    return LABELS + sorted({r["label"] for r in found} - set(LABELS))


def snapshot(keep):
    """Write this product's task records to the file that craftline's `wf export` writes and its `wf import`
    restores. Returns (count, path). Raises when any query fails, so a partial snapshot is never taken for a
    whole one. With no records in the graph nothing is written, so the last good snapshot survives an emptied
    graph."""
    product = nl.product()
    nodes = {}
    for label in keep:
        found = {}
        for r in nl.query_rows(f"MATCH (n:`{label}`) WHERE n.product = $product UNWIND keys(n) AS k "
                               "RETURN elementId(n) AS node, k, toString(n[k]) AS v", timeout=120):
            found.setdefault(r["node"], {})[r["k"]] = r["v"]
        if found:
            nodes[label] = list(found.values())
    home = nl.shared_dir() if nl.mode() == "global" else nl.neoize_dir()
    path = os.path.join(home, "workstate", f"{product}.json")
    count = sum(len(items) for items in nodes.values())
    if count:
        now = datetime.now().astimezone().isoformat(timespec="milliseconds")
        nl.write_atomic(path, json.dumps({"product": product, "exportedAt": now, "nodes": nodes},
                                         indent=2, ensure_ascii=False))
    return count, path
