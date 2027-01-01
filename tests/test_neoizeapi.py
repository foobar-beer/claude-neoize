#!/usr/bin/env python3
"""`neoize api` and bin/neoize, called the way another plugin calls them: a separate process, JSON in and
JSON out."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeplugin import PASSWORD, ROOT, call, copy_plugin, environment  # noqa: E402
from test_neoizelib_http import FakeNeo4j, result  # noqa: E402

BIN = os.path.join(ROOT, "bin", "neoize")


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.project = os.path.join(self.tmp, "work")
        self.write_project({"product": "p1", "approver": "jane"})
        FakeNeo4j.reply, FakeNeo4j.status, FakeNeo4j.delay = result([]), 200, 0
        FakeNeo4j.drop, FakeNeo4j.received = False, []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeNeo4j)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env = environment(self.tmp, FAKE_PORT=str(server.server_port))

    def write_project(self, data):
        os.makedirs(os.path.join(self.project, ".neoize"), exist_ok=True)
        with open(os.path.join(self.project, ".neoize", "project.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def api(self, request=None, command=(BIN,), cwd=None, **env):
        status, response, err = call(command, {"interface": 1, **(request or {})} if not isinstance(request, str)
                                     else request, dict(self.env, **env), cwd or self.project)
        self.assertNotIn(PASSWORD, json.dumps(response) + err)
        self.assertEqual(status == 0, "error" not in response)
        if status:
            self.assertEqual(err, f"neoize: {response['error']['message']}\n")
        return response


class TestContext(ApiCase):
    def test_says_what_the_session_resolves_to(self):
        sub = os.path.join(self.project, "a", "b")
        os.makedirs(sub)
        r = self.api(cwd=sub)
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            version = json.load(fh)["version"]
        self.assertEqual(r, {
            "interface": 1, "version": version, "product": "p1", "products": ["shared", "p1"], "mode": "global",
            "project_dir": self.project, "neoize_dir": os.path.join(self.project, ".neoize"),
            "project": {"product": "p1", "approver": "jane"}, "home": os.path.join(self.tmp, "home"),
            "server": "project", "container": "neoize-neo4j", "running": True, "results": []})

    def test_server_picks_the_container(self):
        self.write_project({"product": "p1", "mode": "project"})
        self.assertEqual(self.api()["container"], "neoize-p1")
        r = self.api({"server": "global"}, NEOIZE_NEO4J_CONTAINER="mine", FAKE_RUNNING="mine")
        self.assertEqual((r["container"], r["running"], r["mode"]), ("mine", True, "project"))

    def test_a_stopped_server_is_an_answer_without_queries_and_an_error_with_them(self):
        r = self.api(FAKE_RUNNING="other")
        self.assertIs(r["running"], False)
        r = self.api({"queries": [{"query": "RETURN 1"}]}, FAKE_RUNNING="other")
        self.assertEqual(r["error"], {"code": "not_running", "may_have_run": False, "message":
                         "Neo4j container 'neoize-neo4j' is not running. Start it with: neoize up"})
        self.assertEqual(r["product"], "p1")

    def test_a_docker_that_does_not_answer_is_named(self):
        r = self.api({"queries": [{"query": "RETURN 1"}]}, FAKE_PS_FAILS="1")
        self.assertEqual(r["error"]["message"], "docker does not answer: daemon is down")
        only_python = os.path.join(self.tmp, "only-python")
        os.makedirs(only_python)
        os.symlink(sys.executable, os.path.join(only_python, "python3"))
        r = self.api({"queries": [{"query": "RETURN 1"}]}, PATH=only_python)
        self.assertIn("docker not found", r["error"]["message"])


class TestQueries(ApiCase):
    def test_several_queries_in_order_with_parameters_and_typed_rows(self):
        FakeNeo4j.reply = result(["s", "i", "f", "t", "n", "l", "m"],
                                 ['says "hi",\n\\', 3, 2.0, True, None, [1, "a"], {"k": [None]}])
        r = self.api({"queries": [{"query": "RETURN $x", "params": {"x": "ě\n\""}},
                                  {"query": "RETURN 2", "params": {"products": ["p9"]}}]})
        row = {"s": 'says "hi",\n\\', "i": 3, "f": 2.0, "t": True, "n": None, "l": [1, "a"], "m": {"k": [None]}}
        self.assertEqual(r["results"], [{"rows": [row]}, {"rows": [row]}])
        self.assertIs(type(r["results"][0]["rows"][0]["f"]), float)
        self.assertEqual([x["statements"][0] for x in FakeNeo4j.received], [
            {"statement": "RETURN $x", "parameters": {"product": "p1", "products": ["shared", "p1"], "x": "ě\n\""}},
            {"statement": "RETURN 2", "parameters": {"product": "p1", "products": ["p9"]}}])

    def test_the_first_failure_stops_the_rest(self):
        FakeNeo4j.reply = dict(result([]), errors=[{"code": "Neo.X", "message": f"bad query {PASSWORD}"}])
        r = self.api({"queries": [{"query": "BAD"}, {"query": "CREATE (n)"}]})
        self.assertEqual(r["error"], {"code": "query_failed", "message": "Neo.X: bad query ***", "query": 0,
                                      "may_have_run": False})
        self.assertEqual((r["results"], len(FakeNeo4j.received)), ([], 1))

    def test_a_query_without_an_answer_may_have_run(self):
        FakeNeo4j.delay = 3
        r = self.api({"timeout": 1, "queries": [{"query": "CREATE (n)"}, {"query": "CREATE (m)"}]})
        self.assertEqual([r["error"][k] for k in ("code", "query", "may_have_run")], ["timeout", 0, True])
        FakeNeo4j.delay, FakeNeo4j.drop = 0, True
        r = self.api({"queries": [{"query": "CREATE (n)"}]})
        self.assertEqual([r["error"][k] for k in ("code", "may_have_run")], ["query_failed", True])
        self.assertEqual(len(FakeNeo4j.received), 2)

    def test_cypher_shell_is_the_fallback_and_gives_the_same_types(self):
        text = ('s, i, f, t, n, l, m, x\n"says \\"hi\\",\n\\", 3, 1.0E30, TRUE, NULL, [1, "a", []], '
                '{`a b`: [NULL], k: {}}, (:Task {id: "t"})\n"b", -1, 2.0, FALSE, "", [], {}, 2024-01-02T03:04Z\n')
        r = self.api({"queries": [{"query": "RETURN 1", "params": {"m": {"a b": 1}}}]}, FAKE_PORT="", FAKE_SHELL=text)
        self.assertEqual(r["results"][0]["rows"], [
            {"s": 'says "hi",\n\\', "i": 3, "f": 1e30, "t": True, "n": None, "l": [1, "a", []],
             "m": {"a b": [None], "k": {}}, "x": {"id": "t"}},
            {"s": "b", "i": -1, "f": 2.0, "t": False, "n": "", "l": [], "m": {}, "x": "2024-01-02T03:04Z"}])
        self.assertEqual(self.api({"queries": [{"query": "MATCH (n) RETURN n"}]}, FAKE_PORT="")["results"],
                         [{"rows": []}])

    def test_fallback_failures_do_not_print_the_command(self):
        one = {"timeout": 1, "queries": [{"query": "RETURN 1"}]}
        r = self.api(one, FAKE_PORT="", FAKE_SHELL="refused", FAKE_SHELL_EXIT="1")
        self.assertEqual([r["error"][k] for k in ("code", "message")], ["query_failed", "refused"])
        r = self.api(one, FAKE_PORT="", FAKE_SHELL_SLEEP="5")
        self.assertEqual([r["error"][k] for k in ("code", "may_have_run")], ["timeout", True])
        r = self.api(one, FAKE_PORT="", FAKE_SHELL="a, b\n1\n")
        self.assertEqual([r["error"][k] for k in ("code", "may_have_run")], ["query_failed", True])


class TestBadRequests(ApiCase):
    def test_each_is_refused_before_anything_is_sent(self):
        one = [{"query": "RETURN 1"}]
        for request, code, words in (
                ("", "bad_request", "not JSON"), ("[]", "bad_request", "JSON object"),
                ("{}", "bad_request", "interface version"),
                ({"interface": 2, "queries": one}, "unsupported_interface", "speaks interface 1"),
                ({"querys": one}, "bad_request", "querys"), ({"server": "x"}, "bad_request", "server"),
                ({"timeout": 0, "queries": one}, "bad_request", "timeout"),
                ({"queries": ["RETURN 1"]}, "bad_request", "queries[0]"),
                ({"queries": [{"query": "RETURN 1", "params": [1]}]}, "bad_request", "params")):
            with self.subTest(request):
                error = self.api(request)["error"]
                self.assertEqual((error["code"], error["may_have_run"]), (code, False))
                self.assertIn(words, error["message"])
        self.assertEqual(FakeNeo4j.received, [])


class TestBareCommand(ApiCase):
    def test_runs_from_a_cache_copy_through_a_symlink_and_through_the_old_link(self):
        cache = copy_plugin(os.path.join(self.tmp, "cache", "neoize", "9.9.9"), "9.9.9")
        links = os.path.join(self.tmp, "links")
        os.makedirs(links)
        os.symlink(os.path.join(cache, "bin", "neoize"), os.path.join(links, "neoize"))
        os.symlink(os.path.join(cache, "scripts", "neoize"), os.path.join(links, "old-neoize"))
        for command in ((os.path.join(cache, "bin", "neoize"),), ("neoize",), ("old-neoize",),
                        (sys.executable, os.path.join(cache, "bin", "neoize"))):
            with self.subTest(command):
                r = self.api(command=command, PATH=links + os.pathsep + self.env["PATH"])
                self.assertEqual((r["version"], r["product"]), ("9.9.9", "p1"))


if __name__ == "__main__":
    unittest.main()
