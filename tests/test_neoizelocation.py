#!/usr/bin/env python3
"""The published location: another plugin's hook finds neoize through it, a removed version is never used and
an older neoize never replaces a newer one that works."""
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakeplugin import ROOT, call, copy_plugin, environment  # noqa: E402


def documented_lookup():
    """The lookup from the README, so the text other plugins copy is the code under test."""
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        code = re.search(r"```python\n(.*?def find_neoize.*?)```", fh.read(), re.S).group(1)
    scope = {}
    exec(code, scope)
    return scope["find_neoize"]


class TestPublishedLocation(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = environment(self.tmp)
        self.path = os.path.join(self.tmp, "home", "run", "location.json")

    def install(self, version):
        return copy_plugin(os.path.join(self.tmp, "cache", version), version)

    def start_session(self, root):
        p = subprocess.run([sys.executable, os.path.join(root, "hooks", "publish-location.py")], input="{}",
                           text=True, capture_output=True, env=self.env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def published(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def find(self):
        with mock.patch.dict(os.environ, {"NEOIZE_HOME": self.env["NEOIZE_HOME"], "PATH": "/nonexistent"}):
            return documented_lookup()()

    def test_a_hook_without_path_finds_it_and_gets_an_answer(self):
        self.assertIsNone(self.find())
        root = self.install("1.0.0")
        self.start_session(root)
        self.assertEqual(self.published(), {"interface": 1, "version": "1.0.0",
                                            "command": os.path.join(root, "bin", "neoize")})
        status, response, _ = call([self.find()], {"interface": 1}, self.env, self.tmp)
        self.assertEqual((status, response["version"]), (0, "1.0.0"))

    def test_the_session_start_hook_is_registered(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
            self.assertIn("/hooks/publish-location.py", json.dumps(json.load(fh)["hooks"]["SessionStart"]))

    def test_an_update_moves_it_and_an_older_session_does_not_move_it_back(self):
        old, new = self.install("1.9.0"), self.install("1.10.0")
        for root, expected in ((old, "1.9.0"), (new, "1.10.0"), (old, "1.10.0")):
            self.start_session(root)
            self.assertEqual(self.published()["version"], expected)

    def test_a_removed_version_is_not_used_and_is_replaced(self):
        old, new = self.install("1.0.0"), self.install("2.0.0")
        self.start_session(new)
        shutil.rmtree(new)
        self.assertIsNone(self.find())
        self.start_session(old)
        self.assertEqual(self.find(), os.path.join(old, "bin", "neoize"))

    def test_a_version_claude_code_has_replaced_gives_way_to_an_older_one(self):
        old, new = self.install("1.0.0"), self.install("2.0.0")
        self.start_session(new)
        open(os.path.join(new, ".orphaned_at"), "w").close()
        self.start_session(old)
        self.assertEqual(self.published()["version"], "1.0.0")

    def test_a_broken_file_is_replaced(self):
        root = self.install("1.0.0")
        os.makedirs(os.path.dirname(self.path))
        for text in ("", "{", "[]", '{"command": 3}'):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.start_session(root)
            self.assertEqual(self.published()["version"], "1.0.0")

    def test_sessions_that_start_together_leave_the_newest(self):
        roots = [self.install(f"1.{n}.0") for n in range(6)]
        for _ in range(4):
            if os.path.exists(self.path):
                os.remove(self.path)
            running = [subprocess.Popen([sys.executable, os.path.join(r, "hooks", "publish-location.py")],
                                        stdin=subprocess.DEVNULL, env=self.env) for r in reversed(roots)]
            self.assertEqual([p.wait() for p in running], [0] * 6)
            self.assertEqual(self.published()["version"], "1.5.0")

    def test_the_check_and_the_write_wait_for_another_session_that_is_publishing(self):
        root = self.install("1.0.0")
        self.start_session(root)
        with open(os.path.join(os.path.dirname(self.path), "location.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            p = subprocess.Popen([sys.executable, os.path.join(root, "hooks", "publish-location.py")],
                                 stdin=subprocess.DEVNULL, env=self.env)
            with self.assertRaises(subprocess.TimeoutExpired):
                p.wait(timeout=2)
        self.assertEqual(p.wait(timeout=30), 0)

    def test_the_mcp_server_publishes_too_and_survives_a_home_it_cannot_write(self):
        root = self.install("1.0.0")
        ping = '{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n'
        for home in (self.env["NEOIZE_HOME"], "/dev/null/home"):
            p = subprocess.run([sys.executable, os.path.join(root, "scripts", "neoize-mcp")], input=ping, text=True,
                               capture_output=True, env=dict(self.env, NEOIZE_HOME=home))
            self.assertEqual(json.loads(p.stdout), {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(self.published()["version"], "1.0.0")

    def test_a_home_that_is_a_git_repo_stays_clean(self):
        home = self.env["NEOIZE_HOME"]
        subprocess.run(["git", "init", "-q", home], check=True)
        self.start_session(self.install("1.0.0"))
        self.assertEqual(subprocess.run(["git", "-C", home, "status", "--porcelain"], capture_output=True,
                                        text=True).stdout, "")


if __name__ == "__main__":
    unittest.main()
