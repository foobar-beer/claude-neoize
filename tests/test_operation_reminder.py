#!/usr/bin/env python3
"""The operation reminder's graph read: HTTP first, cypher-shell as the fallback, and a slow graph never
reported as a graph that is down. The HTTP server is a local one written here, so no container is needed."""
import http.server
import importlib.util
import json
import os
import subprocess
import threading
import time
import unittest
from unittest import mock

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "graph-operation-reminder.py")
spec = importlib.util.spec_from_file_location("graph_operation_reminder", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class FakeNeo4j(http.server.BaseHTTPRequestHandler):
    reply = {"results": [], "errors": []}
    delay = 0
    seen = None

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).seen = (self.path, json.loads(body), self.headers["Authorization"])
        time.sleep(self.delay)
        out = json.dumps(self.reply).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        except OSError:
            pass  # the client gave up, which is what the timeout test is for

    def log_message(self, *args):
        pass


class TestLessonsFor(unittest.TestCase):
    def setUp(self):
        FakeNeo4j.delay, FakeNeo4j.seen = 0, None
        FakeNeo4j.reply = {"results": [{"columns": ["l.title"], "data": [{"row": ['Say "why", then act']}]}], "errors": []}
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeNeo4j)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = "127.0.0.1:%d" % self.server.server_port
        hook.neoizelib._ADDRESSES.clear()
        self.addCleanup(hook.neoizelib._ADDRESSES.clear)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_with(self, port=None, shell=None):
        """lessons_for() with docker faked: `port` answers `docker port`, `shell` answers cypher-shell."""
        self.shell_calls = 0

        def run(cmd, **kw):
            if cmd[:2] == ["docker", "port"]:
                result = port
            else:
                self.shell_calls += 1
                result = shell
            if isinstance(result, Exception):
                raise result
            code, text = result if result else (1, "")
            return subprocess.CompletedProcess(cmd, code, text, "")
        with mock.patch.object(hook.subprocess, "run", run):
            return hook.lessons_for("git-push")

    def test_reads_over_http_without_starting_cypher_shell(self):
        self.assertEqual(self.run_with(port=(0, self.address + "\n")), (['Say "why", then act'], None))
        self.assertEqual(self.shell_calls, 0)
        path, body, auth = FakeNeo4j.seen
        self.assertEqual(path, "/db/neo4j/tx/commit")
        self.assertEqual(body["statements"][0]["parameters"]["op"], "git-push")
        self.assertIn("shared", body["statements"][0]["parameters"]["products"])
        self.assertTrue(auth.startswith("Basic "))

    def test_a_proxy_in_the_environment_is_ignored(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertEqual(self.run_with(port=(0, self.address))[1], None)
        self.assertEqual(self.shell_calls, 0)

    def test_falls_back_to_cypher_shell_when_http_is_not_published(self):
        self.assertEqual(self.run_with(port=(1, ""), shell=(0, 'l.title\n"A lesson"\n')), (["A lesson"], None))

    def test_a_query_error_is_not_read_as_zero_lessons(self):
        # Neo4j can send an empty or partial result beside the error, so the error has to win.
        FakeNeo4j.reply = {"results": [{"columns": ["l.title"], "data": []}], "errors": [{"code": "Neo.ClientError.Statement.SyntaxError"}]}
        self.assertEqual(self.run_with(port=(0, self.address)), (None, hook.DOWN))

    def test_a_slow_graph_is_reported_slow_not_down(self):
        FakeNeo4j.delay = 1
        slow_shell = subprocess.TimeoutExpired("cypher-shell", 8)
        with mock.patch.object(hook, "HTTP_TIMEOUT", 0.2):
            self.assertEqual(self.run_with(port=(0, self.address), shell=slow_shell), (None, hook.SLOW))
            self.assertEqual(self.run_with(port=(0, self.address), shell=(1, "")), (None, hook.SLOW))
        hook.neoizelib._ADDRESSES.clear()
        self.assertEqual(self.run_with(port=(1, ""), shell=slow_shell), (None, hook.SLOW))

    def test_a_missing_container_is_down(self):
        self.assertEqual(self.run_with(), (None, hook.DOWN))

    def test_a_broken_shared_library_still_reads_through_cypher_shell(self):
        with mock.patch.object(hook, "neoizelib", None):
            self.assertEqual(self.run_with(shell=(0, 'l.title\n"A lesson"\n')), (["A lesson"], None))

    def test_the_timeouts_fit_inside_the_hook_budget(self):
        with open(os.path.join(os.path.dirname(HOOK), "hooks.json"), encoding="utf-8") as fh:
            entries = json.load(fh)["hooks"]["PreToolUse"]
        budget = min(h["timeout"] for e in entries for h in e["hooks"])
        self.assertLess(hook.PORT_TIMEOUT + hook.HTTP_TIMEOUT + hook.SHELL_TIMEOUT, budget)


if __name__ == "__main__":
    unittest.main()
