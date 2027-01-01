#!/usr/bin/env python3
"""`neoize load-graph` deletes a product's structural nodes and must never delete its task records. Leaving
the task labels out once let a single rebuild wipe a product's Streams, Tasks, evidence and reviews. These
tests run the command without craftline, because the records must be safe when it is not installed.
test_graph_live.py runs the same command against a real Neo4j."""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeplugin import PASSWORD, ROOT, environment  # noqa: E402

# Labels that hold authored knowledge or the symbol layer.
AUTHORED = ("Lesson", "Topic", "Operation", "Symbol", "File")
# The labels craftline's task schema defines. Written out here, so a label that gets lost in taskrecords fails.
TASKS = ("Stream", "Task", "AcceptanceCriterion", "Evidence", "Review", "Deferral", "Escalation", "Blocker",
         "Contract", "Release", "Session", "UsageSample", "MergeCheck")


class Graph(http.server.BaseHTTPRequestHandler):
    """Answers the queries the snapshot makes. `records` is {label: [props]}, `failing` a part of the query
    that gets an error."""
    records, failing = {}, None

    def do_POST(self):
        query = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["statements"][0]["statement"]
        errors = []
        if self.failing and self.failing in query:
            errors = [{"code": "Neo.X", "message": "no answer"}]
        if "SHOW CONSTRAINTS" in query:
            columns, rows = ["label"], [["Task"], ["Decision"]]
        else:
            columns, rows = ["node", "k", "v"], []
            for label, nodes in self.records.items():
                if f"(n:`{label}`)" in query:
                    rows = [[str(i), k, v] for i, n in enumerate(nodes) for k, v in n.items()]
        out = json.dumps({"results": [{"columns": columns, "data": [{"row": r} for r in rows]}],
                          "errors": errors}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class TestReloadKeepsTaskRecords(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        Graph.failing = None
        Graph.records = {"Stream": [{"id": "s1", "title": 'says "hi"\\'}],
                         "Task": [{"id": "t1", "streamId": "s1"}, {"id": "t2"}], "Decision": [{"id": "d1"}]}
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Graph)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.saved = os.path.join(self.tmp, "home", "workstate", "p1.json")
        self.log = os.path.join(self.tmp, "shell.log")
        self.env = environment(self.tmp, NEOIZE_PRODUCT="p1", FAKE_PORT=str(server.server_port),
                               FAKE_LOG=self.log, FAKE_WATCH=self.saved)
        self.graph = os.path.join(self.tmp, "graph.cypher")
        with open(self.graph, "w", encoding="utf-8") as fh:
            fh.write("MERGE (:Module {product:$product, id:'m'});\n")

    def load_graph(self):
        """(exit status, stderr, the statement that deletes or None). The output is in self.out."""
        p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "neoize"), "load-graph", self.graph],
                           text=True, capture_output=True, env=self.env, cwd=self.tmp)
        self.out = p.stdout
        self.assertNotIn(PASSWORD, p.stdout + p.stderr)
        with open(self.log, encoding="utf-8") as fh:
            runs = fh.read()
        reset = [line for line in runs.splitlines() if line.startswith("MATCH (n {product:$product})")]
        self.assertLessEqual(len(reset), 1)
        if reset and Graph.records:
            self.assertIn("WATCHED FILE EXISTS\n" + reset[0], runs)
        return p.returncode, p.stderr, reset[0] if reset else None

    def read_saved(self):
        with open(self.saved, encoding="utf-8") as fh:
            return json.load(fh)

    def test_every_task_label_is_kept_and_the_records_are_saved_first(self):
        status, err, reset = self.load_graph()
        self.assertEqual((status, err), (0, ""))
        for label in (*AUTHORED, *TASKS, "Decision"):
            self.assertIn(f"n:`{label}`", reset)
        saved = self.read_saved()
        self.assertEqual((saved["product"], saved["nodes"]), ("p1", Graph.records))

    def test_a_session_left_by_an_old_neoize_is_kept_without_a_word_about_tasks(self):
        """The compaction hook of neoize 0.17 wrote a Session node also for a user who never had a task."""
        Graph.records = {"Session": [{"id": "one", "compactCount": "1"}]}
        status, err, reset = self.load_graph()
        self.assertEqual((status, err), (0, ""))
        self.assertIn("n:`Session`", reset)
        self.assertEqual(self.read_saved()["nodes"], Graph.records)
        self.assertIn(f"Saved 1 record(s) that exist only in the graph to {self.saved}", self.out)
        self.assertIn("and the records that exist only in the graph preserved", self.out)
        self.assertNotIn("task", self.out.replace(self.tmp, "").lower())

    def test_the_reset_is_refused_when_any_part_of_the_snapshot_fails(self):
        os.makedirs(os.path.dirname(self.saved))
        with open(self.saved, "w", encoding="utf-8") as fh:
            fh.write('"the last good one"')
        for failing in ("SHOW CONSTRAINTS", "(n:`Stream`)", "(n:`MergeCheck`)", "(n:`Decision`)"):
            with self.subTest(failing):
                Graph.failing = failing
                status, err, reset = self.load_graph()
                self.assertEqual((status, reset), (1, None))
                self.assertIn("Refusing to reset", err)
                self.assertIn("Neo.X: no answer", err)
                self.assertEqual(self.read_saved(), "the last good one")

    def test_the_reset_is_refused_when_the_file_cannot_be_written(self):
        open(os.path.join(self.tmp, "home"), "w").close()
        status, err, reset = self.load_graph()
        self.assertEqual((status, reset), (1, None))
        self.assertIn("Refusing to reset", err)

    def test_an_emptied_graph_does_not_overwrite_the_saved_records(self):
        self.assertEqual(self.load_graph()[0], 0)
        before = self.read_saved()
        os.remove(self.log)
        Graph.records = {}
        status, _, reset = self.load_graph()
        self.assertEqual(status, 0)
        self.assertIsNotNone(reset)
        self.assertEqual(self.read_saved(), before)


if __name__ == "__main__":
    unittest.main()
