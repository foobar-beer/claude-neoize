#!/usr/bin/env python3
"""Integration test for `wf merge-check`, the gate that judges the MERGE RESULT rather than the branch alone.

It builds a throwaway git repo that reproduces the exact shape of the neoize #32 + #33 break. One branch
(#32) tightens a function's signature and lands on main. A second branch (#33) was cut from the old base.
It is green on its own and adds a caller that still uses the old signature. The two touch disjoint files, so
git merges them without a textual conflict, yet the merged tree is RED. The DONE gate never saw this because
it only ever tested each branch in isolation; `wf merge-check` catches it before either lands.

No graph and no docker are needed. git and python run for real in a temp directory, which is what makes this
a faithful reproduction rather than a mock of git's behaviour. The module is loaded by path because the CLI
file is named `wf` with no .py extension.

Run with: python3 tests/test_wfmergecheck.py
"""
import argparse
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402

# A dependency-free suite runner committed into the fixture repo. It runs every test_*.py in the working
# directory quietly and exits non-zero if any of them fails, standing in for a real project's test command.
RUN_SUITE = (
    "import glob, subprocess, sys\n"
    "rc = 0\n"
    "for f in sorted(glob.glob('check_*.py')):\n"
    "    if subprocess.run([sys.executable, f], capture_output=True).returncode != 0:\n"
    "        rc = 1\n"
    "sys.exit(rc)\n"
)

# Base: review takes one argument. A caller and the suite runner both exist from the start.
APP_BASE = "def review(task):\n    return task\n"
CHECK_APP_BASE = "from app import review\nassert review('t') == 't'\n"

# #32: review now requires a second argument; #32 updates its own caller in the same commit. Green alone.
APP_PR32 = "def review(task, criterion):\n    return (task, criterion)\n"
CHECK_APP_PR32 = "from app import review\nassert review('t', 'c') == ('t', 'c')\n"

# #33: branched from base, adds a new caller that uses the OLD one-argument signature. Green alone, because
# on its own branch app.py still has the old signature.
CHECK_MORE_PR33 = "from app import review\nassert review('t') == 't'\n"

# The fix for #33: adapt the new caller to the signature #32 introduced. Merged, the tree is green again.
CHECK_MORE_PR33_FIXED = "from app import review\nassert review('t', 'c') == ('t', 'c')\n"


def _git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True)


def _write(repo, name, text):
    with open(os.path.join(repo, name), "w", encoding="utf-8") as fh:
        fh.write(text)


def _run_merge_check(repo, branch, base="main", test_cmd=None):
    """Drive cmd_merge_check in-process and return (exit_code, stderr_text)."""
    ns = argparse.Namespace(repo=repo, branch=branch, base=base, fetch=False, task=None,
                            test_cmd=test_cmd or f"{sys.executable} run_suite.py")
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = wf.cmd_merge_check(ns)
    return code, err.getvalue()


class TestMergeCheck(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="wf-mc-repo-")
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "Test")

        # Base commit, the common ancestor both branches were cut from.
        _write(self.repo, "app.py", APP_BASE)
        _write(self.repo, "check_app.py", CHECK_APP_BASE)
        _write(self.repo, "run_suite.py", RUN_SUITE)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.base_sha = _git(self.repo, "rev-parse", "HEAD").stdout.strip()

        # #33 branches from base and adds a caller on the old signature (green alone).
        _git(self.repo, "checkout", "-q", "-b", "pr33", self.base_sha)
        _write(self.repo, "check_more.py", CHECK_MORE_PR33)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "pr33: new caller")

        # #32 branches from the same base, tightens the signature, updates its own caller then lands on main.
        _git(self.repo, "checkout", "-q", "-b", "pr32", self.base_sha)
        _write(self.repo, "app.py", APP_PR32)
        _write(self.repo, "check_app.py", CHECK_APP_PR32)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "pr32: require criterion")
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "pr32")

    def _suite_rc_on(self, ref):
        """Check out ref into a scratch worktree and run the suite there, returning its exit code."""
        wt = tempfile.mkdtemp(prefix="wf-mc-wt-")
        try:
            _git(self.repo, "worktree", "add", "-q", "--detach", wt, ref)
            return subprocess.run([sys.executable, "run_suite.py"], cwd=wt).returncode
        finally:
            _git(self.repo, "worktree", "remove", "--force", wt)
            shutil.rmtree(wt, ignore_errors=True)

    def test_branch_is_green_alone(self):
        # The premise of the trap is that #33 passes its own suite in isolation, so nothing on the branch warns.
        self.assertEqual(self._suite_rc_on("pr33"), 0)

    def test_merge_check_catches_green_branch_red_merge(self):
        # The same #33 branch merged into current main (which now carries #32) is RED; merge-check refuses
        # before the merge can land.
        code, err = _run_merge_check(self.repo, "pr33")
        self.assertEqual(code, 1, "merge-check must refuse a branch that is green alone but RED once merged")
        self.assertIn("RED", err)
        # The stale base (pr33 does not contain #32) is surfaced too, with the fix.
        self.assertIn("behind current", err)

    def test_merge_check_passes_once_the_conflict_is_fixed(self):
        # Adapt #33's caller to the new signature, then the merged tree is green and merge-check clears it.
        _git(self.repo, "checkout", "-q", "pr33")
        _write(self.repo, "check_more.py", CHECK_MORE_PR33_FIXED)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "pr33: adapt caller to new signature")
        _git(self.repo, "checkout", "-q", "main")
        code, err = _run_merge_check(self.repo, "pr33")
        self.assertEqual(code, 0, f"a clean, green merge must pass merge-check; stderr was:\n{err}")

    def test_merge_conflict_is_reported(self):
        # A branch that edits the same lines as main does not merge cleanly; merge-check reports the conflict
        # rather than running a suite on a half-merged tree.
        _git(self.repo, "checkout", "-q", "-b", "pr_conflict", self.base_sha)
        _write(self.repo, "app.py", "def review(task):\n    return task.upper()\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "conflicting edit")
        _git(self.repo, "checkout", "-q", "main")
        code, err = _run_merge_check(self.repo, "pr_conflict")
        self.assertEqual(code, 1)
        self.assertIn("merge cleanly", err)

    def test_task_records_the_row_wf_done_reads(self):
        # With --task, the RED merge is recorded as a MergeCheck carrying the verdict and the base sha, which
        # is exactly what the DONE gate reads to require a fresh pass. The graph writes are stubbed so no
        # live Neo4j is needed; the real base sha comes from git.
        recorded = []
        originals = {name: getattr(wf, name) for name in
                     ("_require_container", "_node_exists", "_merge_node", "_merge_rel")}
        try:
            wf._require_container = lambda: True
            wf._node_exists = lambda label, nid: True
            wf._merge_node = lambda label, nid, props: (recorded.append((label, props)) or (True, ""))
            wf._merge_rel = lambda *a: (True, "")
            ns = argparse.Namespace(repo=self.repo, branch="pr33", base="main", fetch=False, task="t1",
                                    test_cmd=f"{sys.executable} run_suite.py")
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                code = wf.cmd_merge_check(ns)
        finally:
            for name, fn in originals.items():
                setattr(wf, name, fn)
        self.assertEqual(code, 1)
        rows = [p for label, p in recorded if label == "MergeCheck"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verdict"], "fail")
        self.assertEqual(rows[0]["taskId"], "t1")
        main_sha = _git(self.repo, "rev-parse", "main").stdout.strip()
        pr33_sha = _git(self.repo, "rev-parse", "pr33").stdout.strip()
        self.assertEqual(rows[0]["baseSha"], main_sha)
        # The branch HEAD it actually tested is recorded too, so the DONE gate can refuse a later commit.
        self.assertEqual(rows[0]["branchSha"], pr33_sha)

    def test_missing_git_identity_is_not_reported_as_a_conflict(self):
        # A merge that fails for a missing committer identity merges the trees cleanly but cannot commit. The
        # CLI must report that as itself, not mislabel it a conflict. Identity is stripped by unsetting the
        # repo's config and pointing the global/system config at nowhere for the duration.
        env_keys = ["GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"]
        saved = {k: os.environ.get(k) for k in env_keys}
        _git(self.repo, "config", "--unset", "user.email")
        _git(self.repo, "config", "--unset", "user.name")
        try:
            os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
            os.environ["GIT_CONFIG_SYSTEM"] = os.devnull
            for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
                os.environ.pop(k, None)
            code, err = _run_merge_check(self.repo, "pr33")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            _git(self.repo, "config", "user.email", "t@example.com")
            _git(self.repo, "config", "user.name", "Test")
        self.assertEqual(code, 1)
        self.assertIn("NOT a merge conflict", err)
        self.assertNotIn("(merge conflict)", err)


if __name__ == "__main__":
    unittest.main()
