---
description: Print the work-state and drift dashboard for the current product from the graph.
---

Show the operating-model status for the current product, reading only. Run these two and present the result as one compact dashboard:

1. `wf status` for the open tasks by state, the open escalations, what is awaiting the owner and the drift summary line.
2. `wf drift` for the drift findings in full, most severe first.

Then give a short read: how many tasks are open and in which states, what is parked on the human owner (an open escalation, shown on the awaiting-owner line) against what is still waiting on work, whether an escalation needs a decision and whether there is drift. If there is drift, name the highest-severity finding. If `wf` reports that the Neo4j container is not running, say that and stop. Do not start it. Change nothing.
