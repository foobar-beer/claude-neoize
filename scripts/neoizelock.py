#!/usr/bin/env python3
"""
neoizelock - a mutual-exclusion lock that lives IN the graph.

Why in the graph and not a host file: once the Neo4j is detached from the host (a shared or remote
database serving several machines) a filesystem lock such as flock coordinates nothing, because the
clients do not share a filesystem. The one thing every client of a database DOES share is that
database, so the lock is a node in it and the server's own uniqueness guarantee is the arbiter. This
keeps the plugin as portable as it already is: no OS-specific primitive, just more Cypher.

The lock is a single node, (:ApplyLock {scope}). A uniqueness constraint on `scope` makes a second
CREATE while the lock is held fail atomically in the server, not in a client that could race another
client between a read and a write. The node records the holder's token and the SERVER-CLOCK time it
was taken (timestamp()), so staleness is judged on one clock and is immune to client skew: a crashed
holder's lock is reclaimed after a TTL instead of wedging every other client forever. The node carries
NO `product` property, so a product-scoped reset (MATCH (n {product:$product}) ... DETACH DELETE) never
matches it.

Reentrancy is by token in the environment. The outermost acquire stamps NEOIZE_LOCK_TOKEN into the
process environment; a nested neoize call, in the same process (apply calls load-graph) or in a child
it spawns (a symbols_refresh that shells back to neoize), sees the stamp and treats its own acquire as
a no-op. Only the outermost holder talks to the graph and only it releases. Without this, apply holding
the lock and then calling load-graph, which also locks, would deadlock against its own lock.

The cypher callable is injected (signature `cypher(query, params=None) -> (ok, text)`, as neoizelib.cypher
returns): on success text is stdout, on failure it is the error. Callers pass the exact runner their
writes use, so the lock lands in the same container as the work it guards, and tests pass a fake graph.
"""
import contextlib
import os
import socket
import time
import uuid

import neoizelib as nl

ENV_TOKEN = "NEOIZE_LOCK_TOKEN"
CONSTRAINT = "neoize_apply_lock_scope"
LABEL = "ApplyLock"
DEFAULT_SCOPE = "global"


class LockError(RuntimeError):
    """Raised when the lock cannot be taken: a real database error, or a live holder that does not
    release within the wait budget. A stale holder is reclaimed and never raises."""


def _int_env(name, default):
    try:
        v = int(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def _ttl_ms():
    # A structural apply is minutes at most; a lock older than this is a dead holder, to be reclaimed.
    return _int_env("NEOIZE_LOCK_TTL_S", 900) * 1000


def _wait_s():
    # How long a blocked client waits for a LIVE holder before giving up. It exceeds the TTL so a DEAD
    # holder is always reclaimed through staleness rather than hit as a timeout.
    return _int_env("NEOIZE_LOCK_WAIT_S", 960)


def _poll_s():
    return _int_env("NEOIZE_LOCK_POLL_S", 2)


def _new_token():
    return "%s:%d:%s" % (socket.gethostname(), os.getpid(), uuid.uuid4().hex[:8])


def _is_held_error(text):
    """True when a CREATE failed because the lock is already held (the uniqueness constraint fired),
    as opposed to a real database error. Matches Neo4j 5's constraint-violation wording."""
    t = (text or "").lower()
    return "constraintvalidation" in t or "already exists" in t


def ensure_constraint(cypher):
    """Idempotently create the uniqueness constraint that makes the lock atomic. Safe to call on every
    acquire and safe under concurrency (IF NOT EXISTS)."""
    return cypher(
        "CREATE CONSTRAINT %s IF NOT EXISTS FOR (l:%s) REQUIRE l.scope IS UNIQUE" % (CONSTRAINT, LABEL))


def _try_create(cypher, token, scope):
    return cypher(
        "CREATE (l:%s {scope:$scope, token:$token, host:$host, pid:$pid, acquiredAt: timestamp()})" % LABEL,
        {"scope": scope, "token": token, "host": socket.gethostname(), "pid": os.getpid()})


def _read_lock(cypher, scope):
    ok, out = cypher(
        "MATCH (l:%s {scope:$scope}) RETURN l.token AS token, l.acquiredAt AS acquiredAt, "
        "timestamp() AS now" % LABEL, {"scope": scope})
    if not ok:
        return None
    rows = nl.rows(out)
    return rows[0] if rows else None


def _steal_stale(cypher, scope, ttl_ms):
    # Judge age on the server clock for both ends, so client skew cannot make a live lock look stale.
    return cypher(
        "MATCH (l:%s {scope:$scope}) WHERE timestamp() - l.acquiredAt > $ttl DETACH DELETE l" % LABEL,
        {"scope": scope, "ttl": ttl_ms})


def acquire(cypher, scope=DEFAULT_SCOPE, log=None, ttl_ms=None, wait_s=None, poll_s=None):
    """Block until the lock is held, then return its token. Reclaims a lock older than the TTL. Raises
    LockError on a real database error, or if a live holder does not release within the wait budget."""
    log = log or (lambda _m: None)
    ttl = _ttl_ms() if ttl_ms is None else ttl_ms
    wait = _wait_s() if wait_s is None else wait_s
    poll = _poll_s() if poll_s is None else poll_s

    ok, out = ensure_constraint(cypher)
    if not ok:
        raise LockError("could not ensure the apply-lock constraint: %s" % out)

    token = _new_token()
    deadline = time.monotonic() + wait
    announced = False
    while True:
        ok, out = _try_create(cypher, token, scope)
        if ok:
            return token
        if not _is_held_error(out):
            raise LockError("acquiring the apply lock failed: %s" % out)

        info = _read_lock(cypher, scope)
        if info is None:
            continue  # released between our CREATE and our read; try again at once

        try:
            age_ms = int(info["now"]) - int(info["acquiredAt"])
        except (KeyError, TypeError, ValueError):
            age_ms = -1

        if age_ms > ttl:
            log("neoize: reclaiming a stale apply lock (holder %s, idle %ds > TTL %ds)"
                % (info.get("token"), age_ms // 1000, ttl // 1000))
            _steal_stale(cypher, scope, ttl)
            continue

        if time.monotonic() >= deadline:
            raise LockError(
                "another apply holds the graph lock (holder %s, running %ds); gave up after %ds. "
                "If that holder has died, the lock is reclaimed automatically after %ds."
                % (info.get("token"), max(age_ms, 0) // 1000, wait, ttl // 1000))

        if not announced:
            log("neoize: another apply is running (holder %s); waiting for the graph lock..."
                % info.get("token"))
            announced = True
        time.sleep(poll)


def release(cypher, token, scope=DEFAULT_SCOPE):
    """Delete only our own lock. If ours was reclaimed as stale and another client now holds it, the
    token no longer matches and this leaves theirs untouched."""
    cypher("MATCH (l:%s {scope:$scope, token:$token}) DETACH DELETE l" % LABEL,
           {"scope": scope, "token": token})


@contextlib.contextmanager
def held(cypher=None, scope=DEFAULT_SCOPE, log=None, ttl_ms=None, wait_s=None, poll_s=None):
    """Context manager around a critical section. Reentrant by env token: if this process, or a parent
    that spawned it, already holds the lock, the body runs with no second acquire and no release. Yields
    True when this is the outermost holder that actually took the lock, False when the call is reentrant."""
    cypher = cypher or nl.cypher
    if os.environ.get(ENV_TOKEN):
        yield False
        return
    token = acquire(cypher, scope=scope, log=log, ttl_ms=ttl_ms, wait_s=wait_s, poll_s=poll_s)
    os.environ[ENV_TOKEN] = token
    try:
        yield True
    finally:
        try:
            release(cypher, token, scope=scope)
        finally:
            if os.environ.get(ENV_TOKEN) == token:
                os.environ.pop(ENV_TOKEN, None)
