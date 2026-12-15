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
_HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks")
sys.path.insert(0, _SCRIPTS)
import neoizelib as nl  # noqa: E402
wf = SourceFileLoader("wf", os.path.join(_SCRIPTS, "wf")).load_module()  # noqa: E402

# The other consumers of the shared resolver, loaded so a test exercises them directly (not only
# neoizelib), which is what catches a pasted copy drifting from the one resolver.
neoize_cli = SourceFileLoader("neoize_cli", os.path.join(_SCRIPTS, "neoize")).load_module()  # noqa: E402
neoize_mcp = SourceFileLoader("neoize_mcp", os.path.join(_SCRIPTS, "neoize-mcp")).load_module()  # noqa: E402
load_lessons = SourceFileLoader("load_lessons", os.path.join(_SCRIPTS, "load-lessons")).load_module()  # noqa: E402
hook = SourceFileLoader("graph_op_reminder",
                        os.path.join(_HOOKS, "graph-operation-reminder.py")).load_module()  # noqa: E402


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
        self._env = {k: os.environ.get(k) for k in ("NEOIZE_PRODUCT", "CLAUDE_PROJECT_DIR", "NEOIZE_HOME")}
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
            findings="[public diff base..HEAD] external review", implementer=None, id=None,
            criterion=None)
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


class TestConsumersUseSharedResolver(_ResolveBase):
    """finding 2: the CLI, the MCP server, the lessons loader and the hook must resolve through the ONE
    shared resolver, so a copy cannot drift from wf while the suite stays green. Each consumer is driven
    directly in the multi-repo layout, not only neoizelib."""

    def setUp(self):
        super().setUp()
        self.workspace = os.path.join(self.tmp, "CosmicFreedomFunk")
        os.makedirs(self.workspace)
        _write_project(self.workspace, "cff-test")
        self.child = os.path.join(self.workspace, "cff-web")
        os.makedirs(self.child)
        _git(["init", "-q"], self.child)

    def test_cli_resolves_ancestor_product(self):
        os.chdir(self.child)
        self.assertEqual(neoize_cli._product(), "cff-test")

    def test_mcp_resolves_ancestor_product(self):
        os.chdir(self.child)
        self.assertEqual(neoize_mcp._product(), "cff-test")

    def test_load_lessons_resolves_ancestor_product(self):
        os.chdir(self.child)
        self.assertEqual(load_lessons._product(), "cff-test")

    def test_hook_resolves_ancestor_product_and_read_union(self):
        os.chdir(self.child)
        self.assertEqual(hook._product(), "cff-test")
        self.assertEqual(hook._read_products(), ["shared", "cff-test"])
        self.assertEqual(hook._project_json().get("product"), "cff-test")

    def test_consumers_call_the_one_project_dir_not_a_copy(self):
        # Drift guard: force the shared resolver to a sentinel and prove every consumer returns it, which
        # it can only do by calling neoizelib.project_dir rather than reimplementing the walk.
        os.chdir(self.child)
        sentinel = os.path.join(self.workspace, "sentinel")
        saved = nl.project_dir
        nl.project_dir = lambda: sentinel
        try:
            self.assertEqual(neoize_cli._project_dir(), sentinel)
            self.assertEqual(neoize_mcp._project_dir(), sentinel)
            self.assertEqual(hook._project_dir(), sentinel)
        finally:
            nl.project_dir = saved


class TestServerHomeNotCaptured(_ResolveBase):
    """finding 3: the global neoize server home (~/.neoize or NEOIZE_HOME) is never a project, even if a
    project.json ends up there, and the write path refuses to create one there."""

    def test_server_home_project_json_is_not_captured(self):
        homedir = os.path.join(self.tmp, "fakehome")
        home_neoize = os.path.join(homedir, ".neoize")
        os.makedirs(home_neoize)
        with open(os.path.join(home_neoize, "project.json"), "w", encoding="utf-8") as fh:
            json.dump({"product": "server-home-product"}, fh)
        os.environ["NEOIZE_HOME"] = home_neoize
        child = os.path.join(homedir, "somerepo")
        os.makedirs(child)
        os.chdir(child)
        # The walk must climb past the server home, never capture its stray product.
        self.assertNotEqual(nl.product(), "server-home-product")
        self.assertIsNone(nl._neoize_root(child))

    def test_bare_neoize_without_project_json_is_skipped(self):
        ws = os.path.join(self.tmp, "ws")
        os.makedirs(ws)
        _write_project(ws, "ws-test")
        mid = os.path.join(ws, "mid")
        os.makedirs(os.path.join(mid, ".neoize"))  # a bare .neoize, no project.json
        os.chdir(mid)
        self.assertEqual(nl.product(), "ws-test")

    def test_cwd_beats_claude_project_dir(self):
        a = os.path.join(self.tmp, "A")
        os.makedirs(a)
        _write_project(a, "A-test")
        b = os.path.join(self.tmp, "B")
        os.makedirs(b)
        _write_project(b, "B-test")
        os.chdir(a)
        os.environ["CLAUDE_PROJECT_DIR"] = b
        self.assertEqual(nl.product(), "A-test")

    def test_claude_project_dir_used_when_cwd_has_no_project(self):
        b = os.path.join(self.tmp, "B")
        os.makedirs(b)
        _write_project(b, "B-test")
        nowhere = os.path.join(self.tmp, "nowhere")
        os.makedirs(nowhere)
        os.chdir(nowhere)
        os.environ["CLAUDE_PROJECT_DIR"] = b
        self.assertEqual(nl.product(), "B-test")

    def test_product_set_refuses_to_write_into_server_home(self):
        homedir = os.path.join(self.tmp, "fakehome")
        home_neoize = os.path.join(homedir, ".neoize")
        os.makedirs(home_neoize)
        os.environ["NEOIZE_HOME"] = home_neoize
        os.chdir(homedir)  # no project ancestor, so the resolver falls back to cwd == the server home
        args = types.SimpleNamespace(set="sneaky-product", mode=None)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = neoize_cli.cmd_product(args)
        self.assertEqual(code, 1)
        self.assertIn("server home", err.getvalue())
        self.assertFalse(os.path.isfile(os.path.join(home_neoize, "project.json")))

    def _server_home_with_stray(self):
        """A server home holding a stray project.json, plus NEOIZE_HOME pointed at it. Returns (homedir,
        home_neoize)."""
        homedir = os.path.join(self.tmp, "fakehome")
        home_neoize = os.path.join(homedir, ".neoize")
        os.makedirs(home_neoize)
        with open(os.path.join(home_neoize, "project.json"), "w", encoding="utf-8") as fh:
            json.dump({"product": "server-home-product"}, fh)
        os.environ["NEOIZE_HOME"] = home_neoize
        return homedir, home_neoize

    def test_stray_not_adopted_when_claude_project_dir_is_server_home_parent(self):
        # Hole 1: the walk finds no ancestor, so project_dir falls back to CLAUDE_PROJECT_DIR. If that is
        # the server-home parent, the fallback must still not read its stray project.json.
        homedir, _ = self._server_home_with_stray()
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        os.chdir(empty)
        os.environ["CLAUDE_PROJECT_DIR"] = homedir
        self.assertNotEqual(nl.product(), "server-home-product")
        # every delegating reader agrees
        self.assertNotEqual(neoize_cli._product(), "server-home-product")
        self.assertNotEqual(neoize_mcp._product(), "server-home-product")
        self.assertNotEqual(hook._product(), "server-home-product")

    def test_stray_not_adopted_when_cwd_is_server_home_parent(self):
        # Hole 1 via cwd: fallback lands on the cwd when CLAUDE_PROJECT_DIR is unset.
        homedir, _ = self._server_home_with_stray()
        os.chdir(homedir)
        self.assertNotEqual(nl.product(), "server-home-product")
        self.assertEqual(nl.project_json(), {})

    def test_product_set_refuses_when_cwd_is_the_server_home(self):
        # Hole 2: from the server home itself project_dir falls back to it and the target .neoize is a
        # nested server-home/.neoize, which the parent-only guard missed and then created.
        homedir, home_neoize = self._server_home_with_stray()
        os.remove(os.path.join(home_neoize, "project.json"))  # start clean so a write would be visible
        os.chdir(home_neoize)
        args = types.SimpleNamespace(set="sneaky-product", mode=None)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = neoize_cli.cmd_product(args)
        self.assertEqual(code, 1)
        self.assertIn("server home", err.getvalue())
        # neither the server home nor a nested server-home/.neoize got a project.json
        self.assertFalse(os.path.isfile(os.path.join(home_neoize, "project.json")))
        self.assertFalse(os.path.isfile(os.path.join(home_neoize, ".neoize", "project.json")))


if __name__ == "__main__":
    unittest.main()
