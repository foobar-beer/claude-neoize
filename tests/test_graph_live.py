#!/usr/bin/env python3
"""neoize without craftline against a real Neo4j. Skipped unless NEOIZE_TEST_CONTAINER names a throwaway
container, because these tests delete nodes:

  docker run -d --name neoize-test -e NEO4J_AUTH=neo4j/neoize-test-pw -p 127.0.0.1:17474:7474 \\
      neo4j:5.26.0-community
  NEOIZE_TEST_CONTAINER=neoize-test NEOIZE_TEST_PASSWORD=neoize-test-pw python3 tests/test_graph_live.py

NEOIZE_TEST_CRAFTLINE=/path/to/claude-craftline adds the test that craftline's `wf import` reads the saved
task records.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeplugin import ROOT, call, copy_plugin  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import taskrecords  # noqa: E402

CONTAINER = os.environ.get("NEOIZE_TEST_CONTAINER")
CRAFTLINE = os.environ.get("NEOIZE_TEST_CRAFTLINE")
RECORDS = "MATCH (n {product:$product}) WHERE NOT n:Module AND NOT n:Lesson "

# Task records the way craftline writes them, with the foreign keys its links come from.
SEED = {
    "Stream": [{"id": "s1", "title": 'Says "hi", C:\\dir', "status": "open"}],
    "Task": [{"id": "t1", "streamId": "s1", "title": "First\nline two", "state": "IN_PROGRESS", "highRisk": True}],
    "AcceptanceCriterion": [{"id": "c1", "taskId": "t1", "kind": "test", "text": "it works"}],
    "Evidence": [{"id": "e1", "taskId": "t1", "criterionId": "c1", "kind": "command", "ref": 'run "x", exit 0\\'}],
    "Session": [{"id": "one", "compactCount": 3}],
}
LINKS = [("Stream", "HAS_TASK", "Task", "b.streamId = a.id"),
         ("Task", "HAS_CRITERION", "AcceptanceCriterion", "b.taskId = a.id"),
         ("Task", "HAS_EVIDENCE", "Evidence", "b.taskId = a.id"),
         ("Evidence", "SATISFIES", "AcceptanceCriterion", "a.criterionId = b.id")]
TASK_WORDS = re.compile(r"\btasks?\b|\bwf\b|wf_|work.?state|craftline", re.IGNORECASE)


@unittest.skipUnless(CONTAINER and CONTAINER != "neoize-neo4j", "needs NEOIZE_TEST_CONTAINER, a throwaway Neo4j")
class TestRealGraph(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("NEOIZE_", "CLAUDE_"))}
        self.env.update(HOME=self.tmp, NEOIZE_PRODUCT="p1", NEOIZE_NEO4J_CONTAINER=CONTAINER,
                        NEOIZE_NEO4J_PASSWORD=os.environ.get("NEOIZE_TEST_PASSWORD") or "neoize-local")
        self.saved = os.path.join(self.tmp, ".neoize", "workstate", "p1.json")
        self.query("MATCH (n) DETACH DELETE n")
        self.addCleanup(self.query, "DROP CONSTRAINT wf_decision_key IF EXISTS")

    def run_tool(self, *argv, **kw):
        p = subprocess.run([sys.executable, *argv], text=True, capture_output=True, env=self.env, cwd=self.tmp, **kw)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def query(self, query, env=None, **params):
        status, response, err = call([os.path.join(ROOT, "bin", "neoize")],
                                     {"interface": 1, "queries": [{"query": query, "params": params}]},
                                     env or self.env, self.tmp)
        self.assertEqual(status, 0, err)
        return response["results"][0]["rows"]

    def records(self):
        nodes = self.query(RECORDS + "RETURN labels(n)[0] AS label, properties(n) AS props ORDER BY label, n.id")
        links = self.query(RECORDS + "MATCH (n)-[r]->(m) RETURN n.id AS a, type(r) AS r, m.id AS b ORDER BY a, r, b")
        return nodes, links

    def write_records(self, nodes):
        for label, items in nodes.items():
            self.query(f"UNWIND $items AS props CREATE (n:{label} {{product:$product}}) SET n += props", items=items)
        for a, rel, b, key in LINKS:
            self.query(f"MATCH (a:{a} {{product:$product}}), (b:{b} {{product:$product}}) WHERE {key} "
                       f"MERGE (a)-[:{rel}]->(b)")

    def seed(self, **more):
        self.write_records({**SEED, **more})
        self.query("CREATE (:Module {product:$product, id:'old'}), (:Lesson {product:$product, id:'l'}), "
                   "(:Module {product:'p2', id:'other'})")

    def graph_file(self):
        path = os.path.join(self.tmp, "graph.cypher")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("MERGE (:Module {product:$product, id:'new'});\n")
        return path

    def load_graph(self):
        return self.run_tool(os.path.join(ROOT, "bin", "neoize"), "load-graph", self.graph_file())

    def test_a_reload_keeps_every_task_record_and_the_saved_file_is_enough_to_restore_them(self):
        self.query("CREATE CONSTRAINT wf_decision_key FOR (n:Decision) REQUIRE (n.product, n.id) IS UNIQUE")
        rest = {label: [{"id": "one-" + label}] for label in (*taskrecords.LABELS, "Decision") if label not in SEED}
        self.seed(**rest)
        before = self.records()
        self.assertEqual({n["label"] for n in before[0]}, {*taskrecords.LABELS, "Decision"})
        self.assertEqual(len(before[1]), len(LINKS))
        self.load_graph()
        self.assertEqual(self.records(), before)
        self.assertEqual(self.query("MATCH (m:Module) RETURN m.product AS p, m.id AS id ORDER BY p"),
                         [{"p": "p1", "id": "new"}, {"p": "p2", "id": "other"}])
        self.assertEqual(len(self.query("MATCH (l:Lesson {product:$product}) RETURN l.id AS id")), 1)

        self.query(RECORDS + "DETACH DELETE n")
        with open(self.saved, encoding="utf-8") as fh:
            self.write_records(json.load(fh)["nodes"])
        nodes, links = self.records()
        # The file holds every value as text. `wf import` gives true/false and numbers their type back.
        as_text = {True: "true", 3: "3"}
        text = [{"label": n["label"], "props": {k: v if isinstance(v, str) else as_text[v]
                                                for k, v in n["props"].items()}} for n in before[0]]
        self.assertEqual((nodes, links), (text, before[1]))

    @unittest.skipUnless(CRAFTLINE, "needs NEOIZE_TEST_CRAFTLINE, a craftline checkout")
    def test_craftline_restores_the_saved_records(self):
        self.seed()
        before = self.records()
        self.load_graph()
        self.query(RECORDS + "DETACH DELETE n")
        self.env["PATH"] = os.path.join(ROOT, "bin") + os.pathsep + self.env["PATH"]
        self.run_tool(os.path.join(CRAFTLINE, "bin", "wf"), "import")
        self.assertEqual(self.records(), before)

    def test_neoize_alone_works_and_never_mentions_tasks(self):
        # Left by the compaction hook of neoize 0.17, which a user without tasks had as well.
        self.write_records({"Session": SEED["Session"]})
        plugin = copy_plugin(os.path.join(self.tmp, "plugin"))
        os.makedirs(os.path.join(self.tmp, "project", ".neoize", "lessons"))
        shutil.copy(os.path.join(plugin, "templates", "lessons.example.json"),
                    os.path.join(self.tmp, "project", ".neoize", "lessons"))
        with open(os.path.join(plugin, "hooks", "hooks.json"), encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        self.assertEqual(set(hooks), {"SessionStart", "PreToolUse"})
        said = [self.run_tool(*(a.replace("${CLAUDE_PLUGIN_ROOT}", plugin) for a in h["args"]), input="{}")
                for group in hooks["SessionStart"] for h in group["hooks"]]
        self.assertEqual(said, [""])

        calls = [("load_graph", {"file": self.graph_file()}),
                 ("load_lessons", {"paths": [os.path.join(self.tmp, "project", ".neoize", "lessons")]}),
                 ("graph_status", {}),
                 ("read_neo4j_cypher", {"query": "MATCH (l:Lesson) WHERE l.product IN $products RETURN count(l) AS n"})]
        requests = [{"id": 0, "method": "initialize"}, {"id": 1, "method": "tools/list"}]
        requests += [{"id": i, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                     for i, (name, arguments) in enumerate(calls, 2)]
        out = self.run_tool(os.path.join(plugin, "scripts", "neoize-mcp"),
                            input="".join(json.dumps(r) + "\n" for r in requests))
        answers = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([a["id"] for a in answers], list(range(len(requests))))
        for (name, _), answer in zip(calls, answers[2:]):
            self.assertFalse(answer["result"]["isError"], (name, answer))
        self.assertEqual(answers[-1]["result"]["content"][0]["text"], "n\n2")
        self.assertIn("Saved 1 record(s) that exist only in the graph", out)
        out = out.replace(self.saved, "")  # the folder is called workstate
        self.assertIsNone(TASK_WORDS.search(out), out)

    def test_http_and_cypher_shell_give_the_same_rows(self):
        query = ("UNWIND [1, 2] AS i RETURN i, 2.0 AS f, 1e30 AS big, 'a\\\\' AS slash, 'x\\ny, \"z\"' AS text, "
                 "[1, 'a, b', null, [true]] AS list, {k: 1, `we ird`: 'v', m: {z: []}} AS map, null AS none, "
                 "datetime('2026-01-02T03:04:05Z') AS at, $p AS p")
        shim = os.path.join(self.tmp, "shim")
        os.makedirs(shim)
        with open(os.path.join(shim, "docker"), "w", encoding="utf-8") as fh:
            fh.write(f'#!/bin/sh\n[ "$1" != port ] || exit 1\nexec {shutil.which("docker")} "$@"\n')
        os.chmod(os.path.join(shim, "docker"), 0o755)
        no_port = dict(self.env, PATH=shim + os.pathsep + self.env["PATH"])
        value = {"a b": [1, None, {"c": 'q"\\n\n'}]}
        over_http = self.query(query, p=value)
        self.assertEqual(over_http[1]["p"], value)
        self.assertEqual(self.query(query, no_port, p=value), over_http)


if __name__ == "__main__":
    unittest.main()
