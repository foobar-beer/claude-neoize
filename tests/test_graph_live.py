#!/usr/bin/env python3
"""The reload and `neoize api` against a real Neo4j. Skipped unless NEOIZE_TEST_CONTAINER names a throwaway
container, because these tests delete nodes:

  docker run -d --name neoize-test -e NEO4J_AUTH=neo4j/neoize-test-pw -p 127.0.0.1:17474:7474 \\
      neo4j:5.26.0-community
  NEOIZE_TEST_CONTAINER=neoize-test NEOIZE_TEST_PASSWORD=neoize-test-pw python3 tests/test_graph_live.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeplugin import ROOT, TASK_LAYER, call, copy_plugin  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import wfschema  # noqa: E402

CONTAINER = os.environ.get("NEOIZE_TEST_CONTAINER")
RECORDS = "MATCH (n {product:$product}) WHERE NOT n:Module AND NOT n:Lesson "


@unittest.skipUnless(CONTAINER and CONTAINER != "neoize-neo4j", "needs NEOIZE_TEST_CONTAINER, a throwaway Neo4j")
class TestRealGraph(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("NEOIZE_", "CLAUDE_"))}
        self.env.update(NEOIZE_HOME=os.path.join(self.tmp, "home"), NEOIZE_PRODUCT="p1",
                        NEOIZE_NEO4J_CONTAINER=CONTAINER,
                        NEOIZE_NEO4J_PASSWORD=os.environ.get("NEOIZE_TEST_PASSWORD") or "neoize-local")
        self.alone = copy_plugin(os.path.join(self.tmp, "neoize"), without=(*TASK_LAYER, "workstate.schema.json"))
        self.query("MATCH (n) DETACH DELETE n")
        self.addCleanup(self.query, "DROP CONSTRAINT wf_decision_key IF EXISTS")

    def run_tool(self, *argv):
        p = subprocess.run([sys.executable, *argv], text=True, capture_output=True, env=self.env, cwd=self.tmp)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def wf(self, *argv):
        return self.run_tool(os.path.join(ROOT, "scripts", "wf"), *argv)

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

    def seed(self):
        self.wf("migrate")
        self.query("CREATE CONSTRAINT wf_decision_key FOR (n:Decision) REQUIRE (n.product, n.id) IS UNIQUE")
        self.wf("stream", "s1", "--title", 'Says "hi", C:\\dir')
        self.wf("task", "t1", "--stream", "s1", "--title", "First\nline two")
        self.wf("criterion", "--task", "t1", "--kind", "test", "--text", "it works")
        crit = self.query("MATCH (c:AcceptanceCriterion {product:$product}) RETURN c.id AS id")[0]["id"]
        self.wf("evidence", "--task", "t1", "--criterion", crit, "--kind", "command", "--ref", 'run "x", exit 0')
        self.wf("start", "t1", "--model", "opus")
        for label in (*wfschema.labels(), "Decision"):
            self.query(f"MERGE (n:{label} {{product:$product, id:$id}})", id="one-" + label)
        self.query("CREATE (:Module {product:$product, id:'old'}), (:Lesson {product:$product, id:'l'}), "
                   "(:Module {product:'p2', id:'other'})")

    def load_graph(self):
        path = os.path.join(self.tmp, "graph.cypher")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("MERGE (:Module {product:$product, id:'new'});\n")
        return self.run_tool(os.path.join(self.alone, "bin", "neoize"), "load-graph", path)

    def test_a_reload_without_the_task_layer_keeps_every_record_and_wf_import_restores_them(self):
        self.seed()
        before = self.records()
        self.assertEqual({n["label"] for n in before[0]}, {*wfschema.labels(), "Decision"})
        self.assertGreaterEqual(len(before[1]), 4)
        self.load_graph()
        self.assertEqual(self.records(), before)
        self.assertEqual(self.query("MATCH (m:Module) RETURN m.product AS p, m.id AS id ORDER BY p"),
                         [{"p": "p1", "id": "new"}, {"p": "p2", "id": "other"}])
        self.assertEqual(len(self.query("MATCH (l:Lesson {product:$product}) RETURN l.id AS id")), 1)

        saved = os.path.join(self.tmp, "home", "workstate", "p1.json")
        with open(saved, encoding="utf-8") as fh:
            mine = json.load(fh)["nodes"]
        self.wf("export", "--out", os.path.join(self.tmp, "wf.json"))
        with open(os.path.join(self.tmp, "wf.json"), encoding="utf-8") as fh:
            theirs = json.load(fh)["nodes"]
        by_id = {label: sorted(nodes, key=lambda n: n["id"]) for label, nodes in mine.items()}
        del by_id["Decision"]  # a label this wf does not know yet
        self.assertEqual(by_id, {label: sorted(nodes, key=lambda n: n["id"]) for label, nodes in theirs.items()})

        self.query(RECORDS + "AND NOT n:Decision DETACH DELETE n")
        self.wf("import")
        self.assertEqual(self.records(), before)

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
