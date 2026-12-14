#!/usr/bin/env python3
"""Regression tests for cwd-independent product resolution.

`wf` and `neoize` resolve the product from `.neoize/project.json`. The resolver used to look only at the
starting directory, so running from a repo subdirectory, a linked git worktree, or a child repo nested
inside a multi-repo workspace (whose single `.neoize` sits at the workspace root) resolved no project
and fell through to the git repo name, a silently WRONG product, and `wf` then reported "no Task".

Two things are proven here with real git repositories and worktrees, no docker needed:

  Resolution (TestResolve*) - neoizelib.product() returns the EXACT workspace product from the repo root,
  a subdirectory, a linked worktree and a child repo of a multi-repo workspace. Each has a companion that
  pins the OLD one-line resolver in place and shows it mis-resolves, so the assertion is genuinely red on
  the old behaviour and green on the walk-up.

  Persistence (TestReviewPersistsFromWorktree) - the path scripts/grok-review drives, `wf review
  --reviewer grok`, run from a worktree / child-repo cwd. The old resolver makes `wf review` exit nonzero
  and record nothing (the 'exit 0 but no review' class of failure: the write never lands); the walk-up
  makes it find the task and persist the Review under the right product. nl.cypher is replaced by a small
  in-memory graph that binds the product exactly as the real one does (via nl.product()), so the real
  resolver stays in the loop.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
import neoizelib as nl  # noqa: E402
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402


def _old_project_dir():
    """The resolver as it was before the walk-up: the starting directory only, no climb."""
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def _git(args, cwd):
    subprocess.run(
        ["git", "-c", "user.email=t@example.test", "-c", "user.name=test",
         "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
        cwd=cwd, check=True, capture_output=True, text=True)


def _write_project(dir_, product):
    nd = os.path.join(dir_, ".neoize")
    os.makedirs(nd, exist_ok=True)
    with open(os.path.join(nd, "project.json"), "w", encoding="utf-8") as fh:
        json.dump({"product": product}, fh)


def _seed_file(dir_, name="README.md"):
    with open(os.path.join(dir_, name), "w", encoding="utf-8") as fh:
        fh.write("seed\n")


class _ResolveBase(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        self._env = {k: os.environ.get(k) for k in ("NEOIZE_PRODUCT", "CLAUDE_PROJECT_DIR")}
        os.environ.pop("NEOIZE_PRODUCT", None)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="wfresolve-"))

    def tearDown(self):
        os.chdir(self._cwd)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    @contextlib.contextmanager
    def old_resolver(self):
        """Pin the pre-fix resolver so a test can show the old behaviour (red) against the new one."""
        saved = nl.project_dir
        nl.project_dir = _old_project_dir
        try:
            yield
        finally:
            nl.project_dir = saved


class TestResolveSingleRepo(_ResolveBase):
    """A repo that owns its own `.neoize` (the common single-repo product)."""

    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "solo")
        os.makedirs(self.repo)
        _git(["init", "-q"], self.repo)
        _write_project(self.repo, "solo-test")
        _seed_file(self.repo)
        os.makedirs(os.path.join(self.repo, "scripts"))
        _seed_file(os.path.join(self.repo, "scripts"), ".keep")  # git tracks files, not empty dirs
        _git(["add", "-A"], self.repo)
        _git(["commit", "-q", "-m", "seed"], self.repo)
        self.worktree = os.path.join(self.tmp, "solo-wt")
        _git(["worktree", "add", "-q", "--detach", self.worktree, "HEAD"], self.repo)

    def test_from_repo_root(self):
        os.chdir(self.repo)
        self.assertEqual(nl.product(), "solo-test")

    def test_from_subdirectory(self):
        os.chdir(os.path.join(self.repo, "scripts"))
        self.assertEqual(nl.product(), "solo-test")

    def test_from_linked_worktree_root(self):
        # The worktree checks out the tracked .neoize, so resolution works from the worktree too.
        os.chdir(self.worktree)
        self.assertEqual(nl.product(), "solo-test")

    def test_from_linked_worktree_subdir(self):
        os.chdir(os.path.join(self.worktree, "scripts"))
        self.assertEqual(nl.product(), "solo-test")

    def test_old_resolver_misresolves_from_subdir(self):
        # Red proof: the old starting-dir-only resolver fell through to the git repo name.
        os.chdir(os.path.join(self.repo, "scripts"))
        with self.old_resolver():
            self.assertEqual(nl.product(), "solo")
            self.assertNotEqual(nl.product(), "solo-test")


class TestResolveMultiRepoWorkspace(_ResolveBase):
    """The layout that actually bit: a workspace root holds the only `.neoize`, and the repo under work is
    a child directory below it with no `.neoize` of its own."""

    def setUp(self):
        super().setUp()
        self.workspace = os.path.join(self.tmp, "CosmicFreedomFunk")
        os.makedirs(self.workspace)
        _write_project(self.workspace, "cff-test")       # the only .neoize, at the workspace root
        self.child = os.path.join(self.workspace, "cff-web")  # a child repo, no .neoize of its own
        os.makedirs(self.child)
        _git(["init", "-q"], self.child)
        _seed_file(self.child)
        os.makedirs(os.path.join(self.child, "src"))
        _seed_file(os.path.join(self.child, "src"), ".keep")  # git tracks files, not empty dirs
        _git(["add", "-A"], self.child)
        _git(["commit", "-q", "-m", "seed"], self.child)
        # A linked worktree of the child, placed inside the workspace so it is still below the workspace
        # .neoize (the way grok-review's `wf review` runs from the repo path, which is under the workspace).
        self.child_wt = os.path.join(self.workspace, "cff-web-wt")
        _git(["worktree", "add", "-q", "--detach", self.child_wt, "HEAD"], self.child)

    def test_from_child_repo_root(self):
        os.chdir(self.child)
        self.assertEqual(nl.product(), "cff-test")

    def test_from_child_subdirectory(self):
        os.chdir(os.path.join(self.child, "src"))
        self.assertEqual(nl.product(), "cff-test")

    def test_from_child_worktree(self):
        os.chdir(self.child_wt)
        self.assertEqual(nl.product(), "cff-test")

    def test_from_child_worktree_subdir(self):
        os.chdir(os.path.join(self.child_wt, "src"))
        self.assertEqual(nl.product(), "cff-test")

    def test_old_resolver_misresolves_to_repo_name(self):
        # Red proof: from the child repo root the old resolver returned the git repo name, not the
        # workspace product. Asserting the exact wrong value shows the walk-up and the project.json read
        # must agree, which a naive "found some .neoize" fix would not guarantee.
        os.chdir(self.child)
        with self.old_resolver():
            self.assertEqual(nl.product(), "cff-web")
            self.assertNotEqual(nl.product(), "cff-test")


class TestEnvOverrideStillWins(_ResolveBase):
    def test_neoize_product_beats_the_walk(self):
        workspace = os.path.join(self.tmp, "ws")
        os.makedirs(workspace)
        _write_project(workspace, "cff-test")
        os.chdir(workspace)
        os.environ["NEOIZE_PRODUCT"] = "override-test"
        self.assertEqual(nl.product(), "override-test")


class _FakeGraph:
    """An in-memory stand-in for the graph that answers the three query shapes `wf review` issues. It
    binds the product discriminant via the real nl.product() exactly as neoizelib.cypher does, so the cwd
    walk-up stays under test: a write lands under whatever product the resolver picks, and a lookup finds
    the task only if the same product was resolved."""

    def __init__(self):
        self.tasks = set()     # (product, task_id)
        self.reviews = []      # recorded Review props, each with its resolved product

    def seed_task(self, product, task_id):
        self.tasks.add((product, task_id))

    def is_running(self, *a, **k):
        return True

    def cypher(self, query, params=None):
        params = params or {}
        product = wf.nl.product()
        if ":Task" in query and "RETURN count(n) AS n" in query:
            n = sum(1 for (p, i) in self.tasks if p == product and i == params.get("id"))
            return True, f"n\n{n}"
        if "MERGE (n:Review" in query and "RETURN n.id AS id" in query:
            rec = {"product": product}
            rec.update(params)
            self.reviews.append(rec)
            return True, 'id\n"%s"' % params.get("id")
        # relationship merge and anything else: a harmless ok (wf review ignores its return value)
        return True, ""


class TestReviewPersistsFromWorktree(_ResolveBase):
    """ac-09af6f44: drive the grok-review recording path (`wf review --reviewer grok`) from a child-repo /
    worktree cwd in a multi-repo workspace. Reproduce the no-persist failure on the old resolver, then
    show the walk-up records the Review under the right product."""

    def setUp(self):
        super().setUp()
        self.workspace = os.path.join(self.tmp, "CosmicFreedomFunk")
        os.makedirs(self.workspace)
        _write_project(self.workspace, "cff-test")
        self.child = os.path.join(self.workspace, "cff-web")
        os.makedirs(self.child)
        _git(["init", "-q"], self.child)
        _seed_file(self.child)
        os.makedirs(os.path.join(self.child, "src"))
        _seed_file(os.path.join(self.child, "src"), ".keep")  # git tracks files, not empty dirs
        _git(["add", "-A"], self.child)
        _git(["commit", "-q", "-m", "seed"], self.child)
        self.child_wt = os.path.join(self.workspace, "cff-web-wt")
        _git(["worktree", "add", "-q", "--detach", self.child_wt, "HEAD"], self.child)
        # The task exists under the workspace product, as it does in the real graph.
        self.graph = _FakeGraph()
        self.graph.seed_task("cff-test", "cff-task")
        self._is_running, self._cypher = wf.nl.is_running, wf.nl.cypher
        wf.nl.is_running = self.graph.is_running
        wf.nl.cypher = self.graph.cypher

    def tearDown(self):
        wf.nl.is_running = self._is_running
        wf.nl.cypher = self._cypher
        super().tearDown()

    def _review(self):
        args = types.SimpleNamespace(
            task="cff-task", reviewer="grok", verdict="inconclusive",
            findings="[public diff base..HEAD] external review", implementer=None, id=None)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wf.cmd_review(args)
        return code, out.getvalue(), err.getvalue()

    def test_old_resolver_records_nothing_from_child_repo(self):
        # Reproduce the failure first: from the child repo the old resolver picks the wrong product, the
        # task is not found there, and wf review records no Review node.
        os.chdir(self.child)
        with self.old_resolver():
            code, _, err = self._review()
        self.assertNotEqual(code, 0)
        self.assertIn("no Task", err)
        self.assertEqual(self.graph.reviews, [])

    def test_review_persists_from_child_repo_root(self):
        os.chdir(self.child)
        code, out, err = self._review()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.graph.reviews), 1)
        rec = self.graph.reviews[0]
        self.assertEqual(rec["product"], "cff-test")
        self.assertEqual(rec["reviewer"], "grok")
        self.assertEqual(rec["verdict"], "inconclusive")

    def test_review_persists_from_child_worktree(self):
        os.chdir(self.child_wt)
        code, out, err = self._review()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.graph.reviews), 1)
        self.assertEqual(self.graph.reviews[0]["product"], "cff-test")

    def test_review_persists_from_child_subdir(self):
        os.chdir(os.path.join(self.child, "src"))
        code, out, err = self._review()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.graph.reviews[0]["product"], "cff-test")


if __name__ == "__main__":
    unittest.main()
