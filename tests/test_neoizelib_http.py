#!/usr/bin/env python3
"""neoizelib.query_rows over HTTP: typed rows, the cypher-shell fallback and never a second send of a query
that may have run. The HTTP server is a local one written here, so no container is needed."""
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import neoizelib as nl  # noqa: E402


class FakeNeo4j(http.server.BaseHTTPRequestHandler):
    reply, status, delay, drop, received = {}, 200, 0, False, []

    def do_POST(self):
        cls = type(self)
        cls.received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if cls.drop:
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        time.sleep(cls.delay)
        out = cls.reply if isinstance(cls.reply, bytes) else json.dumps(cls.reply).encode()
        try:
            self.send_response(cls.status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        except OSError:
            pass

    def log_message(self, *args):
        pass


def result(columns, *data):
    return {"results": [{"columns": columns, "data": [{"row": list(r)} for r in data]}], "errors": []}


class TestQueryOverHttp(unittest.TestCase):
    def setUp(self):
        FakeNeo4j.reply, FakeNeo4j.status, FakeNeo4j.delay = result([]), 200, 0
        FakeNeo4j.drop, FakeNeo4j.received = False, []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeNeo4j)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        nl._ADDRESSES.clear()
        self.addCleanup(nl._ADDRESSES.clear)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.published = "127.0.0.1:%d\n" % self.server.server_port
        self.shell = []

    def ask(self, query="RETURN 1", params=None, **kw):
        def run(cmd, **_):
            if cmd[:2] == ["docker", "port"]:
                return subprocess.CompletedProcess(cmd, 0 if self.published else 1, self.published, "")
            self.shell.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, 'x\n"from the shell"\n', "")
        with mock.patch.object(nl.subprocess, "run", run), \
                mock.patch.object(nl, "product", lambda: "p1"):
            return nl.query_rows(query, params, use_container="c", **kw)

    def test_values_keep_their_types(self):
        text = 'says "hi", then\nC:\\dir, ěšč'
        FakeNeo4j.reply = result(["s", "i", "f", "t", "n", "e"], [text, 3, 1.5, True, None, ""], ["b", 0, 2.0, False, None, ""])
        self.assertEqual(self.ask(), [
            {"s": text, "i": 3, "f": 1.5, "t": True, "n": None, "e": ""},
            {"s": "b", "i": 0, "f": 2.0, "t": False, "n": None, "e": ""}])
        self.assertEqual(self.shell, [])

    def test_no_rows_is_an_empty_list(self):
        FakeNeo4j.reply = result(["id"])
        self.assertEqual(self.ask(), [])

    def test_product_is_bound_and_a_caller_may_override_it(self):
        self.ask("MATCH (n) RETURN n", {"id": 'a"b', "n": 2})
        sent = FakeNeo4j.received[0]["statements"][0]
        self.assertEqual(sent["statement"], "MATCH (n) RETURN n")
        self.assertEqual(sent["parameters"], {"product": "p1", "products": ["shared", "p1"], "id": 'a"b', "n": 2})
        self.ask(params={"product": "other"})
        self.assertEqual(FakeNeo4j.received[1]["statements"][0]["parameters"]["product"], "other")

    def test_falls_back_when_no_port_is_published(self):
        self.published = ""
        self.assertEqual(self.ask(), [{"x": "from the shell"}])
        self.assertEqual(FakeNeo4j.received, [])

    def test_falls_back_when_the_port_refuses(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.published = "127.0.0.1:%d\n" % s.getsockname()[1]
        self.assertEqual(self.ask(), [{"x": "from the shell"}])

    def test_a_query_that_may_have_run_is_never_sent_again(self):
        FakeNeo4j.delay = 1
        with self.assertRaises(TimeoutError):
            self.ask("CREATE (n)", timeout=0.2)
        FakeNeo4j.delay, FakeNeo4j.drop = 0, True
        with self.assertRaisesRegex(nl.OutcomeUnknown, "connection lost"):
            self.ask("CREATE (n)")
        self.assertEqual(self.shell, [])
        self.assertEqual(len(FakeNeo4j.received), 2)

    def test_a_refused_query_is_an_error_even_beside_a_result(self):
        FakeNeo4j.reply = dict(result(["id"]), errors=[{"code": "Neo.X", "message": "bad query"}])
        with self.assertRaisesRegex(nl.QueryError, "^Neo.X: bad query$"):
            self.ask()
        self.assertEqual(self.shell, [])

    def test_an_answer_that_is_not_neo4j_is_an_error(self):
        for status, reply in ((502, b"<html>"), (200, b"<html>"), (500, {}), (200, {"results": [], "errors": []})):
            FakeNeo4j.status, FakeNeo4j.reply = status, reply
            with self.subTest(status=status, reply=reply), self.assertRaises(nl.QueryError):
                self.ask()

    def test_a_wildcard_bind_is_reached_over_loopback(self):
        for bind in ("0.0.0.0:7474", "[::]:7474", "127.0.0.1:7474"):
            nl._ADDRESSES.clear()
            with mock.patch.object(nl.subprocess, "run",
                                   return_value=subprocess.CompletedProcess([], 0, bind + "\n[::]:9\n", "")):
                self.assertEqual(nl.http_address("c"), ("127.0.0.1", 7474))


if __name__ == "__main__":
    unittest.main()
