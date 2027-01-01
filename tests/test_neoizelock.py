#!/usr/bin/env python3
"""Unit tests for neoizelock, the in-graph apply lock. They run against a fake graph that enforces the
same uniqueness semantics Neo4j does (a second CREATE on a held scope fails), so the lock's logic is
exercised without a live container. The real CREATE/constraint behaviour is covered by the integration
smoke test, not here.

The fake also models the server clock (timestamp()), so staleness and reclaim are testable deterministically."""
import os
import sys
import unittest

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, _SCRIPTS)
import neoizelock  # noqa: E402


class FakeGraph:
    """A minimal stand-in for cypher-shell that honours the uniqueness constraint on ApplyLock.scope and
    a controllable server clock. cypher(query, params) -> (ok, text), the contract neoizelock asks for."""

    def __init__(self, now=1_000_000):
        self.locks = {}          # scope -> {"token", "acquiredAt"}
        self.now = now           # what timestamp() returns
        self.constraint = False
        self.queries = []        # (query, params) for assertions
        self.fail_next_create_with = None  # inject a non-constraint error

    def cypher(self, query, params=None):
        params = params or {}
        self.queries.append((query, params))
        q = query

        if "CREATE CONSTRAINT" in q:
            self.constraint = True
            return True, ""

        if q.startswith("CREATE (l:ApplyLock"):
            if self.fail_next_create_with is not None:
                msg = self.fail_next_create_with
                self.fail_next_create_with = None
                return False, msg
            scope = params["scope"]
            if scope in self.locks:
                return False, ("Neo.ClientError.Schema.ConstraintValidationFailed: Node already exists "
                               "with label `ApplyLock` and property `scope`")
            self.locks[scope] = {"token": params["token"], "acquiredAt": self.now}
            return True, ""

        if "RETURN l.token AS token" in q:
            lk = self.locks.get(params["scope"])
            if not lk:
                return True, ""  # no rows
            header = "token, acquiredAt, now"
            row = '"%s", %d, %d' % (lk["token"], lk["acquiredAt"], self.now)
            return True, header + "\n" + row

        if "WHERE timestamp() - l.acquiredAt > $ttl DETACH DELETE" in q:
            lk = self.locks.get(params["scope"])
            if lk and (self.now - lk["acquiredAt"]) > params["ttl"]:
                del self.locks[params["scope"]]
            return True, ""

        if "{scope:$scope, token:$token}) DETACH DELETE" in q:
            lk = self.locks.get(params["scope"])
            if lk and lk["token"] == params["token"]:
                del self.locks[params["scope"]]
            return True, ""

        return True, ""


class TestAcquireRelease(unittest.TestCase):
    def tearDown(self):
        os.environ.pop(neoizelock.ENV_TOKEN, None)

    def test_acquire_takes_the_lock_and_ensures_the_constraint(self):
        g = FakeGraph()
        token = neoizelock.acquire(g.cypher)
        self.assertTrue(g.constraint, "the uniqueness constraint must be ensured before acquiring")
        self.assertIn("global", g.locks)
        self.assertEqual(g.locks["global"]["token"], token)

    def test_release_frees_the_lock_and_reacquire_succeeds(self):
        g = FakeGraph()
        token = neoizelock.acquire(g.cypher)
        neoizelock.release(g.cypher, token)
        self.assertNotIn("global", g.locks)
        token2 = neoizelock.acquire(g.cypher)
        self.assertIn("global", g.locks)
        self.assertNotEqual(token, token2)

    def test_second_live_holder_blocks_then_times_out(self):
        g = FakeGraph()
        neoizelock.acquire(g.cypher)  # held, fresh
        with self.assertRaises(neoizelock.LockError):
            neoizelock.acquire(g.cypher, wait_s=0, poll_s=0, ttl_ms=10_000_000)

    def test_stale_holder_is_reclaimed(self):
        g = FakeGraph(now=1_000_000)
        neoizelock.acquire(g.cypher)            # acquiredAt = 1_000_000
        g.now = 1_000_000 + 901_000             # 901s later, past a 900s TTL
        logs = []
        token2 = neoizelock.acquire(g.cypher, wait_s=5, poll_s=0, ttl_ms=900_000,
                                    log=logs.append)
        self.assertIn("global", g.locks)
        self.assertEqual(g.locks["global"]["token"], token2)
        self.assertTrue(any("reclaiming a stale apply lock" in m for m in logs),
                        "a reclaim must be announced")

    def test_release_only_deletes_our_own_token(self):
        g = FakeGraph()
        token = neoizelock.acquire(g.cypher)
        neoizelock.release(g.cypher, "someone-elses-token")
        self.assertIn("global", g.locks, "a foreign token must not delete our lock")
        neoizelock.release(g.cypher, token)
        self.assertNotIn("global", g.locks)

    def test_real_database_error_raises_not_treated_as_held(self):
        g = FakeGraph()
        g.fail_next_create_with = "Neo.TransientError.General.DatabaseUnavailable: down"
        with self.assertRaises(neoizelock.LockError) as cm:
            neoizelock.acquire(g.cypher, wait_s=0, poll_s=0)
        self.assertIn("acquiring the apply lock failed", str(cm.exception))

    def test_lock_node_carries_no_product_so_resets_skip_it(self):
        g = FakeGraph()
        neoizelock.acquire(g.cypher)
        create = next(q for q, _ in g.queries if q.startswith("CREATE (l:ApplyLock"))
        self.assertNotIn("product", create,
                         "the lock node must not carry product, or a product-scoped reset would delete it")


class TestHeldContextManager(unittest.TestCase):
    def tearDown(self):
        os.environ.pop(neoizelock.ENV_TOKEN, None)

    def test_outermost_held_acquires_sets_env_and_releases(self):
        g = FakeGraph()
        self.assertNotIn(neoizelock.ENV_TOKEN, os.environ)
        with neoizelock.held(cypher=g.cypher) as took:
            self.assertTrue(took)
            self.assertIn(neoizelock.ENV_TOKEN, os.environ)
            self.assertIn("global", g.locks)
        self.assertNotIn(neoizelock.ENV_TOKEN, os.environ)
        self.assertNotIn("global", g.locks)

    def test_reentrant_held_is_a_noop_and_touches_no_graph(self):
        g = FakeGraph()
        os.environ[neoizelock.ENV_TOKEN] = "outer-token"
        with neoizelock.held(cypher=g.cypher) as took:
            self.assertFalse(took, "a nested held must report it did not take the lock")
        self.assertEqual(g.queries, [], "a reentrant held must not talk to the graph")
        self.assertEqual(os.environ.get(neoizelock.ENV_TOKEN), "outer-token",
                         "a reentrant held must not clear the outer holder's token")

    def test_nested_held_within_an_outer_held_does_not_relock(self):
        g = FakeGraph()
        with neoizelock.held(cypher=g.cypher) as outer:
            self.assertTrue(outer)
            n_after_outer = len(g.queries)
            with neoizelock.held(cypher=g.cypher) as inner:
                self.assertFalse(inner)
            self.assertEqual(len(g.queries), n_after_outer,
                             "the nested held must issue no further graph calls")
        self.assertNotIn("global", g.locks)


if __name__ == "__main__":
    unittest.main()
