---
name: cypher-help
description: Print a cheat-sheet of ready-to-paste Cypher queries TAILORED to this project's actual graph, for the user to run in the Neo4j Browser. Opens with a short primer on how a Cypher query is put together, then walks the live model (the labels, relationships and properties that are really there) and emits example queries with a one-line explanation each, so a human can both read the examples and write their own without knowing Cypher.
when_to_use: The user asks how to query the graph, wants example Cypher, asks "what can I ask the graph", wants to explore it in the Neo4j Browser, or says cypher-help.
---

# cypher-help

You are producing a cheat-sheet of Cypher queries the user can paste into the **Neo4j Browser**
(http://localhost:7474) to explore their own graph. The point is that it is TAILORED to what the graph
actually contains, not a generic list: you read the live model first, then emit only examples for the
labels and relationships that are really present, with real ids as sample values so each query runs as
written.

The emitted cheat-sheet ALWAYS opens with the primer below, printed verbatim, before any query group. It
teaches a reader who does not know Cypher how to read the examples and compose their own. Do not skip it or
paraphrase it: it is the part the user asked for when they could not remember how a query is built.

## The primer to print first (verbatim)

> ### How a Cypher query is put together
>
> A Cypher query is a sentence with three parts: find a pattern, filter it, then say what to return.
>
> ```
> MATCH (t:Task {product: $product})      // FIND: every Task node in this project
> WHERE t.state = 'IN_REVIEW'             // FILTER: keep only those in review
> RETURN t.id, t.state                    // RETURN: show these columns
> ```
>
> - **Nodes** sit in round brackets: `(t:Task)`. The `t` is a short name you pick so you can refer back to that node; `:Task` is its label (the kind of thing). To match on a property, put it in curly braces: `(t:Task {state: 'DONE'})`.
> - **Relationships** are arrows with the type in square brackets. `(t:Task)-[:HAS_CRITERION]->(c:AcceptanceCriterion)` reads "a Task that HAS_CRITERION an AcceptanceCriterion". The arrow points the way the relationship runs.
> - **MATCH** is the pattern to find. **WHERE** adds filters the pattern cannot express (ranges, `CONTAINS`, lists). **RETURN** lists what you want back. **ORDER BY** sorts it. **LIMIT** caps how many rows come back.
> - **A table or a picture?** `RETURN l.title, t.id` gives a table of values. Name the relationship and return the nodes with it instead (`RETURN l, a, t`) to make the Browser draw a graph with the links. Reach for the picture when you want to see how things connect.
> - Text values go in single quotes (`'DONE'`). Numbers and `true`/`false` do not.
> - While you are exploring, end a query with `LIMIT 25` so a large graph does not flood the screen.
>
> **Scoping by product.** Every node carries a `product`, so a query must say which products it spans. A work-state or structural query stays on this project with `{product: $product}` in the node, or `WHERE n.product = $product`. A knowledge query (lessons) spans this project plus the shared layer with `WHERE n.product IN $products`. Set both parameters once with the two `:param` lines below, then paste any query as-is.

## Driving neoize: call the tools, not a shell path

Every neoize operation runs as a **plugin MCP tool**, so drive it by calling the tool, with nothing on
PATH and no script for the human to run. The `neoize ...` commands named below are the exact CLI the
tools wrap, kept as an optional terminal fallback. The map:

- `graph_status` / `graph_up` / `graph_down`: is the graph up, start it, stop it.
- `load_lessons`: load the authored lessons (`neoize load-lessons`).
- `load_graph`: load the structural .cypher (`neoize load-graph`).
- `rebuild_structure`: regenerate the structure from the code (runs `.neoize/collect.py`).
- `check_lessons` / `check_graph`: the offline validations (`neoize check` / `neoize check-graph`).
- `read_neo4j_cypher` / `get_neo4j_schema`: query the graph and read its shape.

## Step 1 - confirm the graph is up, note the product, read its model

Run `neoize status` (or a query through the MCP server). If it is down, tell the user to `neoize up`
first and stop. `status` prints the **product** this project resolves to and the **read union** this
session uses: the shared layer plus this product, `['shared', '<product>']`. The user reads that union, so
a knowledge query spans both (this project's lessons AND the universal shared ones), while a structural
query stays on this product (the shared layer holds no code). Read the model for the union:

- labels and their counts: `MATCH (n) WHERE n.product IN ['shared','<product>'] RETURN labels(n)[0] AS label, count(*) AS n ORDER BY n DESC`
- relationship types: `CALL db.relationshipTypes()`
- property keys: `CALL db.propertyKeys()`

Do NOT invent examples for a label or relationship that is not in this list. If the product has only the
knowledge layer (Lesson/Topic/Operation) and no structural layer yet, say so and show only the knowledge
queries.

The Neo4j Browser does not bind `$products` or `$product` for you, so open the cheat-sheet by telling the
user to run these two lines ONCE in the Browser, after which every query below runs as pasted:

```
:param products => ['shared', '<product>']
:param product => '<product>'
```

Knowledge queries then scope with `WHERE n.product IN $products` (the shared+project union); structural
queries scope with `{product:$product}` (this project only).

Also tell the user how to make the picture readable, because this trips people up: the Browser labels each
node bubble with one property it picks for the whole label, which is often `product`, the same on every
bubble, so a graph of Topics reads as a wall of "claude-neoize". This is a viewer setting, not something a
query can change. Fix it once per label: run any query that returns nodes, click the label chip (for
example `Topic`) in the legend above the picture, then in the style popup set the caption to `id`. The
Browser remembers the choice per label.

## Step 2 - pick real sample values

So every query runs as-is, pull a couple of real ids to drop into the examples: a Topic id
(`MATCH (t:Topic) RETURN t.id LIMIT 3`), an Operation id and, if a structural layer exists, one id of
the busiest structural label. If a work-state layer exists (a `Task` node), also pull a real Task id
(`MATCH (t:Task {product:$product}) RETURN t.id LIMIT 3`) and a Stream id. Use those actual values in the
examples rather than a placeholder.

## Step 3 - emit the cheat-sheet, grouped, each query explained

Print copy-paste blocks, each with a one-line "what it answers" above it. Group them. Only include a
group whose nodes/edges exist.

Two rules for how the queries are written, both so the result is pleasant to look at:

- **Draw a graph, not a table, whenever the answer is nodes.** Name the relationship in the pattern and
  RETURN the nodes together with that relationship, for example
  `MATCH (l:Lesson)-[a:ANCHORS_TO]->(t:Topic ...) RETURN l, a, t`. The Browser then draws the picture with
  its links, which reads as complete rather than a bare list. Fall back to a table (scalar columns) only
  when the answer really is a number, a date or a short list to read: a count, the oldest-by-date, a set of
  verdicts. Say which one it is in the one-liner.
- **Scope by product.** Knowledge queries span the union with `WHERE n.product IN $products`; work-state and
  structural queries stay on this project with `{product:$product}`. Return `l.product` on the table-style
  knowledge queries, so the user sees which rows are shared and which are this project's.

Before the groups, print this short orientation so the reader knows what the graph holds and which query to
reach for:

> **What is in the graph and where to look**
>
> There are two layers.
> - **Knowledge**, what has been learned. A **Lesson** is one note. A **Topic** groups lessons by subject (verification, git, voice). An **Operation** groups them by action (deploy, open-pr, content-audit). To see a topic with everything on it, run "a topic with all its lessons". For an action, run "an operation with all its lessons". To search by word, run "lessons that mention a term".
> - **Work-state**, what is being done. A **Stream** holds **Task**s. A Task carries **AcceptanceCriterion**s, the **Evidence** that satisfies them and the **Review**s behind its DONE. An **Escalation** or a **Blocker** hangs off a Task that is stuck. To see the board, run "every stream with its tasks". For one task's gate, run "a task with its criteria and evidence". For who reviewed it, run "every review on a task".
> - To just look at the shape, run a whole-picture query at the end.

**Knowledge layer (always, if any Lesson exists), union of shared and this project:**
- every Topic and how many lessons it carries, the map of what the graph knows (a table, it is a count): `MATCH (l:Lesson)-[:ANCHORS_TO]->(t:Topic) WHERE l.product IN $products AND t.product IN $products RETURN t.id, count(l) AS lessons ORDER BY lessons DESC`
- a topic with all its lessons, drawn (use a real topic id): `MATCH (l:Lesson)-[a:ANCHORS_TO]->(t:Topic {id:'<real-topic>'}) WHERE l.product IN $products RETURN l, a, t`
- an operation with all its lessons, drawn (use a real operation id): `MATCH (l:Lesson)-[a:ANCHORS_TO]->(o:Operation {id:'<real-op>'}) WHERE l.product IN $products RETURN l, a, o`
- lessons that mention a term you care about, with what they anchor to (change the term): `MATCH (l:Lesson)-[a:ANCHORS_TO]->(x) WHERE l.product IN $products AND l.body CONTAINS '<term>' RETURN l, a, x`
- the oldest lessons, reconcile candidates (a table, you want the dates): `MATCH (l:Lesson) WHERE l.product IN $products RETURN l.product, l.title, l.prov_date ORDER BY l.prov_date LIMIT 15`

**Work-state layer (only when a `Task` node exists), this project only:** the tasks, their gates and the
reviews behind a DONE. Drop in the real Task id from Step 2 where `'<task>'` appears.
- the board, every stream with its tasks, drawn: `MATCH (s:Stream {product:$product})-[h:HAS_TASK]->(t:Task) RETURN s, h, t`
- a task with its criteria and the evidence satisfying each, drawn: `MATCH (t:Task {product:$product, id:'<task>'})-[hc:HAS_CRITERION]->(c:AcceptanceCriterion) OPTIONAL MATCH (e:Evidence)-[sat:SATISFIES]->(c) RETURN t, hc, c, sat, e`
- every review on a task, newest first, so you see who passed and who dissented (a table, you want the verdicts): `MATCH (r:Review)-[:OF]->(t:Task {product:$product, id:'<task>'}) RETURN r.reviewer, r.verdict, r.at ORDER BY r.at DESC`
- the external second opinions outside the Claude family, Grok today, with their verdicts (a table): `MATCH (r:Review {product:$product}) WHERE NOT any(fam IN ['claude','opus','sonnet','haiku','fable'] WHERE toLower(r.reviewer) CONTAINS fam) RETURN r.taskId, r.reviewer, r.verdict, r.at ORDER BY r.at DESC`
- the high-risk tasks, the ones a bigger-task external review is required on before DONE (a table): `MATCH (t:Task {product:$product}) WHERE t.highRisk = true RETURN t.id, t.state`
- a DONE task with no acceptance criteria, the vacuous-pass hole the gate now closes, expect no rows (a table): `MATCH (t:Task {product:$product}) WHERE t.state='DONE' AND NOT (t)-[:HAS_CRITERION]->() RETURN t.id`
- open escalations waiting on the owner, with their task, drawn: `MATCH (e:Escalation {product:$product})-[o:OF_TASK]->(t:Task) WHERE coalesce(e.resolved,false)=false RETURN e, o, t`
- what blocks a task, drawn: `MATCH (t:Task {product:$product})-[b:BLOCKED_BY]->(bl:Blocker) RETURN t, b, bl`

**Structural layer (only for the labels/edges that exist), this project only:** for each relationship type
present, draw one traversal, naming the relationship, for example "which <From> links to which <To>":
`MATCH (a:<FromLabel> {product:$product})-[r:<REL>]->(b:<ToLabel> {product:$product}) RETURN a, r, b`. If a
transitive dependency-style edge exists (a self-referential edge on one label, e.g. DEPENDS_ON), draw a
blast-radius walk as a path: `MATCH path = (x {product:$product, id:'<real>'})<-[:<REL>*]-(d {product:$product}) RETURN path`.
If the structural nodes carry lessons, draw the lessons for a node:
`MATCH (l:Lesson {product:$product})-[a:ANCHORS_TO]->(n {product:$product, id:'<real>'}) RETURN l, a, n`.

**The whole picture (for a demo, or a look at the shape):**
- show me everything, the authored graph (knowledge and work-state together) as one view, with the large machine-generated structural layer left out so it does not swamp the draw: `MATCH (n)-[r]->(m) WHERE n.product IN $products AND m.product IN $products AND any(lbl IN labels(n) WHERE lbl IN ['Lesson','Topic','Operation','Stream','Task','AcceptanceCriterion','Evidence','Review','Escalation','Blocker']) AND any(lbl IN labels(m) WHERE lbl IN ['Lesson','Topic','Operation','Stream','Task','AcceptanceCriterion','Evidence','Review','Escalation','Blocker']) RETURN n, r, m LIMIT 300`
- the knowledge map, backbone first: every Topic and Operation this project knows, with the lessons pinned on each (an OPTIONAL match, so a topic with no lessons yet still shows): `MATCH (a) WHERE (a:Topic OR a:Operation) AND a.product IN $products OPTIONAL MATCH (l:Lesson)-[r:ANCHORS_TO]->(a) WHERE l.product IN $products RETURN a, r, l`
- just the work-state (wf) graph for this project: `MATCH (n {product:$product})-[r]->(m {product:$product}) WHERE any(lbl IN labels(n)+labels(m) WHERE lbl IN ['Stream','Task','AcceptanceCriterion','Evidence','Review','Escalation','Blocker']) RETURN n, r, m`

The structural layer is left out of the "show me everything" draw on purpose: it runs to many thousands of
symbols and DECLARES edges, far past what the Browser shows at once, so drawing it raw would bury the
knowledge and the work-state under code structure. For its shape use the schema overview below. For a slice
use the structural-layer queries above with a real id. To include a raw structural sample anyway, drop the
two label filters from the first query and keep the `LIMIT`.

If any query returns more nodes than the Browser draws at once (its default cap is 300), raise the cap in
the Browser settings under "Initial Node Display", or keep the `LIMIT` and narrow the pattern.

**Schema overview (always):** the whole-graph shape, for orientation:
`CALL db.schema.visualization()`, plus the label-count query from Step 1.

## Finish

Tell the user these go in the Neo4j Browser at http://localhost:7474 (login neo4j / the local password,
default `neoize-local`). Point them at `.neoize/queries/` for the same queries saved as files. Offer
to add any query they find useful there so it is kept. Keep the whole thing paste-ready: a human who does
not know Cypher should be able to copy a block, run it and get an answer back.
