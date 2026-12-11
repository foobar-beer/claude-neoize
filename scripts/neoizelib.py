#!/usr/bin/env python3
"""
neoizelib - shared connection and product-scoping helpers for neoize tools.

The lifecycle CLI (neoize), the MCP server (neoize-mcp) and the work-state CLI (wf) all reach the same
local Neo4j the same way: `docker exec <container> cypher-shell`, with the product discriminant bound so
one server holds many products without collision. This module is the single home of that plumbing, so a
new tool does not re-derive it. lessonschema.py plays the same role for the lesson taxonomy.

Connection comes from the environment, with local defaults matching the shipped docker-compose:
  NEOIZE_NEO4J_CONTAINER (neoize-neo4j), NEOIZE_NEO4J_USER (neo4j), NEOIZE_NEO4J_PASSWORD (neoize-local)
  NEOIZE_PRODUCT overrides the resolved product; NEOIZE_HOME overrides the shared server location.
No credential is ever logged or returned; it is handed straight to cypher-shell.
"""
import csv
import io
import json
import os
import subprocess

SHARED = "shared"

_HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(_HERE)  # scripts/ -> plugin root


def project_dir():
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def neoize_dir():
    return os.path.join(project_dir(), ".neoize")


def project_json():
    try:
        return json.load(open(os.path.join(neoize_dir(), "project.json"), encoding="utf-8"))
    except Exception:
        return {}


def mode():
    return (project_json().get("mode") or "global").lower()


def product():
    """The product this project's nodes belong to, resolved in order: NEOIZE_PRODUCT, project.json,
    the git repo name, the dir name. Bound as $product on every call."""
    env = os.environ.get("NEOIZE_PRODUCT")
    if env:
        return env
    p = project_json().get("product")
    if p:
        return p
    proj = project_dir()
    try:
        top = subprocess.run(["git", "-C", proj, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, check=False).stdout.strip()
        if top:
            return os.path.basename(top)
    except Exception:
        pass
    return os.path.basename(os.path.abspath(proj))


def read_products():
    """The products a read spans: the shared baseline plus this project's own, bound as $products."""
    cur = product()
    return [SHARED] if cur == SHARED else [SHARED, cur]


def container():
    """The container to reach: project.json "container" wins; else neoize-<product> in project mode; else
    the configured or global default."""
    pj = project_json()
    if pj.get("container"):
        return pj["container"]
    if (pj.get("mode") or "global").lower() == "project":
        return f"neoize-{product()}"
    return os.environ.get("NEOIZE_NEO4J_CONTAINER") or "neoize-neo4j"


def global_container():
    """The one global server. Work-state and the shared layer always live here, never in a project-mode
    container, so a cross-project release view is possible."""
    return os.environ.get("NEOIZE_NEO4J_CONTAINER") or "neoize-neo4j"


def creds():
    return (os.environ.get("NEOIZE_NEO4J_USER") or "neo4j",
            os.environ.get("NEOIZE_NEO4J_PASSWORD") or "neoize-local")


def shared_dir():
    return os.environ.get("NEOIZE_HOME") or os.path.join(os.path.expanduser("~"), ".neoize")


def is_running(name=None):
    name = name or container()
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False
    return name in out.stdout.split()


def cypher(query, params=None, timeout=30, use_container=None):
    """Run one query through the container's cypher-shell, returning (ok, text). product and products are
    bound on every call, so a query scopes with {product:$product} or `WHERE n.product IN $products`. A
    caller may override either or add params. use_container forces a specific container (shared ops use the
    global one). The password is passed to cypher-shell and never returned."""
    user, pw = creds()
    cname = use_container or container()
    cmd = ["docker", "exec", "-i", cname, "cypher-shell", "-u", user, "-p", pw, "--format", "plain"]
    merged = {"product": product(), "products": read_products()}
    if params:
        merged.update(params)
    for k, v in merged.items():
        # cypher-shell parameter form: "name => <cypher literal>". A JSON-encoded scalar or list is a valid
        # literal (a string becomes quoted, a number stays bare), which is exactly what is wanted.
        cmd += ["--param", f"{k} => {json.dumps(v, ensure_ascii=False)}"]
    try:
        proc = subprocess.run(cmd, input=query, text=True, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return False, "docker not found on PATH. Is Docker installed and running?"
    except subprocess.TimeoutExpired:
        return False, f"query timed out after {timeout}s."
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "cypher-shell failed").strip()
    return True, proc.stdout.strip()


def rows(text):
    """Parse cypher-shell --format plain output into a list of dicts. The first line is the comma-joined
    header; each later line is one row, with string values double-quoted. cypher-shell escapes a quote
    inside a value as backslash-quote and a backslash as a double backslash, so the reader is configured
    for backslash escaping (doublequote off, escapechar backslash), not CSV quote-doubling. Without that,
    a value holding a quote followed by a comma parses to the wrong number of fields: the misread comma
    becomes a field separator. skipinitialspace handles the comma-space between fields. A quoted value may
    span physical lines (an embedded newline); csv.reader keeps it as one record. Empty output is no rows.
    Collection values (lists, maps) do not round-trip through this and must not be returned by queries
    parsed here; return flat scalar columns instead.

    A row whose field count does not match the header is a parse failure, not a row to skip. Returning
    partial data here once let the DONE gate pass a task while one acceptance criterion, dropped in
    parsing, was invisible to it. So this now raises rather than drop a row: the gate and every other
    reader fail closed instead of silently losing a record."""
    text = (text or "").strip()
    if not text:
        return []
    reader = csv.reader(io.StringIO(text), skipinitialspace=True, doublequote=False, escapechar="\\")
    parsed = list(reader)
    if not parsed:
        return []
    header = parsed[0]
    out = []
    for r in parsed[1:]:
        if len(r) != len(header):
            raise ValueError(
                "cypher-shell output row parsed to %d fields, header has %d: %r. Refusing to drop it; "
                "a query parsed here must return flat scalar columns." % (len(r), len(header), r)
            )
        out.append(dict(zip(header, r)))
    return out


def scalar(text):
    """The first value of the first row, or None. For a single-value query such as RETURN count(*) AS n."""
    rs = rows(text)
    if not rs:
        return None
    return next(iter(rs[0].values()), None)
