#!/usr/bin/env python3
"""
neoizelib - shared connection and product-scoping helpers for neoize tools.

The lifecycle CLI (neoize), its `api` command for other plugins (neoizeapi), the MCP server (neoize-mcp) and
the work-state CLI (wf) all reach the same local Neo4j with the product discriminant bound, so one server holds many products without collision.
cypher() here asks over Neo4j's HTTP endpoint and falls back to `docker exec <container> cypher-shell`. This module is the single home of that plumbing, so a
new tool does not re-derive it. lessonschema.py plays the same role for the lesson taxonomy.

Connection comes from the environment, with local defaults matching the shipped docker-compose:
  NEOIZE_NEO4J_CONTAINER (neoize-neo4j), NEOIZE_NEO4J_USER (neo4j), NEOIZE_NEO4J_PASSWORD (neoize-local)
  NEOIZE_PRODUCT overrides the resolved product; NEOIZE_HOME overrides the shared server location.
No credential is ever logged or returned; it is handed straight to the server or to cypher-shell.
"""
import base64
import http.client
import json
import os
import re
import socket
import subprocess
import time

SHARED = "shared"

_HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.path.dirname(_HERE)  # scripts/ -> plugin root


def _cwd():
    try:
        return os.getcwd()
    except OSError:
        return None


def _within(path, root):
    """True if `path` is `root` or sits inside it, comparing real (symlink-resolved) paths. Used to keep
    the neoize server home out of product resolution on every path, not only on an exact match."""
    if not path or not root:
        return False
    try:
        rp, rr = os.path.realpath(path), os.path.realpath(root)
    except OSError:
        return False
    return rp == rr or rp.startswith(rr + os.sep)


def _is_server_home(neoize_path):
    """True if a candidate `.neoize` directory is the global server home (~/.neoize or NEOIZE_HOME) or
    lives inside it. The server home is never a project, even if a project.json was written there or into
    a nested dir beneath it, so it is never adopted and never captured by the walk."""
    return _within(neoize_path, shared_dir())


def _neoize_root(start):
    """The nearest directory at or above `start` whose `.neoize` holds a `project.json`, or None.

    Walking up (not just checking `start` itself) is what lets a product resolve the same from the repo
    root, a repo subdirectory, a linked git worktree, or a child repo nested inside a multi-repo workspace
    whose `.neoize` sits at the workspace root. A `.neoize` without a `project.json` is not a project, so
    it is skipped and the walk keeps climbing. The global neoize server home (`~/.neoize`, or NEOIZE_HOME)
    is never a project either, even if a `project.json` was written into it by mistake: capturing it would
    make every repo under $HOME with no nearer project read and write that stray product, so it is skipped
    explicitly rather than by the absence of a `project.json`."""
    if not start:
        return None
    try:
        cur = os.path.abspath(start)
    except OSError:
        return None
    while True:
        cand = os.path.join(cur, ".neoize")
        if os.path.isfile(os.path.join(cand, "project.json")) and not _is_server_home(cand):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def project_dir():
    """The project root whose `.neoize/project.json` scopes this run.

    Resolved by walking UP to the nearest ancestor that holds one, first from the current directory and
    then from CLAUDE_PROJECT_DIR. That upward walk is the whole point: a product resolves the same from
    the repo root, a subdirectory, a linked git worktree, or a child repo of a multi-repo workspace whose
    `.neoize` lives at the workspace root, not only from the directory that directly contains `.neoize`.
    The cwd is tried first so a tool that sets its subprocess cwd to the repo under review (grok-review)
    resolves that repo's product even when CLAUDE_PROJECT_DIR still points at the launching session.
    NEOIZE_PRODUCT overrides the product outright in product(). When no ancestor is a neoize project the
    starting directory is returned unchanged, which keeps the old fallback to the git repo name or the
    directory name; if that directory is the server home, project_json refuses to adopt its project.json,
    so the fallback can never capture a stray ~/.neoize/project.json."""
    for start in (_cwd(), os.environ.get("CLAUDE_PROJECT_DIR")):
        root = _neoize_root(start)
        if root is not None:
            return root
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def neoize_dir():
    return os.path.join(project_dir(), ".neoize")


def project_json():
    # The one reader of project.json, so the server-home exclusion lives here and cannot be bypassed by
    # the walk's fallback. When no ancestor is a neoize project, project_dir falls back to the starting
    # directory, which may itself be the server home (running from $HOME, or CLAUDE_PROJECT_DIR=$HOME): a
    # stray ~/.neoize/project.json must NOT become the session product, so a neoize_dir at or inside the
    # server home reads as "not a project". The CLI, the MCP server, the loader and the hook all resolve
    # the product through this function, so the guard covers every reader.
    nd = neoize_dir()
    if _is_server_home(nd):
        return {}
    try:
        return json.load(open(os.path.join(nd, "project.json"), encoding="utf-8"))
    except Exception:
        return {}


def mode():
    return (project_json().get("mode") or "global").lower()


def product():
    """The product this project's nodes belong to, resolved in order: NEOIZE_PRODUCT, the `product` in
    the nearest ancestor `.neoize/project.json` (see project_dir), the git repo name, the dir name. Bound
    as $product on every call."""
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


def why_not_running(name=None, timeout=None):
    """None when the container is running, else one readable sentence that says why it cannot be used."""
    name = name or container()
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=False, timeout=timeout)
    except FileNotFoundError:
        return "docker not found on PATH. Is Docker installed and running?"
    except subprocess.TimeoutExpired:
        return f"docker did not answer within {timeout:.0f}s."
    if name in out.stdout.split():
        return None
    if out.returncode != 0:
        return f"docker does not answer: {out.stderr.strip()}"
    return f"Neo4j container '{name}' is not running. Start it with: neoize up"


def is_running(name=None):
    return why_not_running(name) is None


def write_atomic(path, text):
    """Replace a file in one step, so a reader never sees half of it and a failed write keeps the old one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class NotSent(Exception):
    """The HTTP endpoint could not be reached, so the query never left this process. The one case where
    running it again another way is safe, because many callers write."""


class QueryError(Exception):
    """The server answered and refused the query."""


class OutcomeUnknown(QueryError):
    """The query was sent and no usable answer came back, so it may have run."""


_ADDRESSES = {}


def http_address(name, timeout=5):
    """(host, port) the container publishes Neo4j's HTTP port on. Asked of docker because a project-mode
    server publishes on its own port, and kept for the life of the process. Raises NotSent when there is
    none. A wildcard bind is reached over loopback."""
    if name not in _ADDRESSES:
        try:
            out = subprocess.run(["docker", "port", name, "7474/tcp"],
                                 capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NotSent(str(exc))
        if out.returncode != 0 or not out.stdout.strip():
            raise NotSent(f"{name} publishes no HTTP port")
        host, _, port = out.stdout.splitlines()[0].strip().rpartition(":")
        _ADDRESSES[name] = ("127.0.0.1" if host in ("", "0.0.0.0", "[::]") else host.strip("[]"), int(port))
    return _ADDRESSES[name]


def http_query(address, query, params, user, pw, timeout):
    """Run one statement in its own transaction over HTTP, returning (columns, rows). Milliseconds, where
    cypher-shell starts a JVM for every query. Raises NotSent, QueryError or TimeoutError. After a
    TimeoutError the statement may still have run, so it must never be sent again. http.client is used on
    its own because it ignores the proxy environment, and a loopback call must not leave through a proxy."""
    conn = http.client.HTTPConnection(*address, timeout=timeout)
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise NotSent(str(exc))
        auth = base64.b64encode(f"{user}:{pw}".encode()).decode()
        body = json.dumps({"statements": [{"statement": query, "parameters": params}]}).encode()
        try:
            conn.request("POST", "/db/neo4j/tx/commit", body,
                         {"Content-Type": "application/json", "Authorization": f"Basic {auth}"})
            resp = conn.getresponse()
            raw = resp.read()
        except socket.timeout:  # its own class before Python 3.10, which macOS still ships
            raise TimeoutError("no answer") from None
        except (OSError, http.client.HTTPException) as exc:
            raise OutcomeUnknown(f"connection lost: {exc}")
        try:
            data = json.loads(raw)
        except ValueError:
            raise QueryError(f"HTTP {resp.status} from Neo4j")
        if data.get("errors"):
            err = data["errors"][0]
            raise QueryError(f"{err.get('code')}: {err.get('message')}")
        if resp.status >= 300 or not data.get("results"):
            raise QueryError(f"HTTP {resp.status} from Neo4j")
        result = data["results"][0]
        return result["columns"], [row["row"] for row in result["data"]]
    finally:
        conn.close()


def _plain_value(v):
    """One value as cypher-shell --format plain prints it, except that a float past 1e16 reads 1e+30 and
    not 1.0E30."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, str):
        return '"' + v.replace('"', '\\"') + '"'
    if isinstance(v, list):
        return "[" + ", ".join(_plain_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_plain_value(x)}" for k, x in v.items()) + "}"
    return repr(v)


def _plain_text(columns, data):
    """A result in the text form rows() reads, so a caller cannot tell which way the query went. Like
    cypher-shell, no rows prints nothing at all."""
    if not data:
        return ""
    return "\n".join([", ".join(columns)] + [", ".join(_plain_value(v) for v in row) for row in data])


def _bind(params):
    """The caller's params with product and products added, unless the caller set them."""
    params = dict(params or {})
    if "product" not in params:
        params["product"] = product()
    if "products" not in params:
        params["products"] = read_products()
    return params


def cypher(query, params=None, timeout=30, use_container=None):
    """Run one query, returning (ok, text) with text as cypher-shell --format plain prints it. product and
    products are bound on every call, so a query scopes with {product:$product} or
    `WHERE n.product IN $products`. A caller may override either or add params. use_container forces a
    specific container (shared ops use the global one). The password is never returned.

    HTTP first. cypher-shell runs only when the query was never sent, so a write cannot run twice."""
    user, pw = creds()
    cname = use_container or container()
    merged = _bind(params)
    try:
        try:
            return True, _plain_text(*http_query(http_address(cname), query, merged, user, pw, timeout))
        except NotSent:
            return True, _cypher_shell(query, merged, timeout, cname, user, pw)
    except TimeoutError:
        return False, f"query timed out after {timeout}s."
    except QueryError as exc:
        return False, str(exc)


def query_rows(query, params=None, timeout=30, use_container=None):
    """Run one query the way cypher() does and return its rows as dicts with typed values: a number is a
    number, true is True, null is None and a list or a map keeps its shape. Raises QueryError when the query
    failed, OutcomeUnknown or TimeoutError when it may have run. timeout covers the fallback too."""
    deadline = time.monotonic() + timeout
    user, pw = creds()
    cname = use_container or container()
    merged = _bind(params)
    try:
        columns, data = http_query(http_address(cname, min(5, timeout)), query, merged, user, pw, timeout)
    except NotSent:
        left = max(0.1, deadline - time.monotonic())
        columns, data = _typed_table(_cypher_shell(query, merged, left, cname, user, pw))
    return [dict(zip(columns, row)) for row in data]


def _cypher_literal(v):
    """A parameter value as Cypher. JSON is valid Cypher except for the keys of a map."""
    if isinstance(v, dict):
        return "{" + ", ".join("`" + str(k).replace("`", "``") + "`: " + _cypher_literal(x)
                               for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_cypher_literal(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)


def _cypher_shell(query, params, timeout, cname, user, pw):
    """Run one query through the container's cypher-shell and return its plain text. Raises QueryError or
    TimeoutError, never with the command in the message, because the command holds the password."""
    cmd = ["docker", "exec", "-i", cname, "cypher-shell", "-u", user, "-p", pw, "--format", "plain"]
    for k, v in params.items():
        cmd += ["--param", f"{k} => {_cypher_literal(v)}"]
    try:
        proc = subprocess.run(cmd, input=query, text=True, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise QueryError("docker not found on PATH. Is Docker installed and running?")
    except subprocess.TimeoutExpired:
        raise TimeoutError("cypher-shell") from None
    if proc.returncode != 0:
        raise QueryError((proc.stderr or proc.stdout or "cypher-shell failed").strip())
    return proc.stdout.strip()


_STRING = re.compile(r'"((?:[^"\\]|\\"|\\)*)"(?=, |[\]})\n]|$)')
_KEY = re.compile(r"(?:`((?:[^`]|``)*)`|(\w+)): ")
_BARE = re.compile(r'[^"\[\]{}(),\n]+')
_NODE = re.compile(r"\((?::[^{}\"]*?)? ?(?=[{)])")
_INT = re.compile(r"-?\d+$")
_FLOAT = re.compile(r"-?\d+\.\d+(E-?\d+)?$")


def _typed_table(text):
    """(columns, rows) with typed values from cypher-shell --format plain output. The shell does not escape a
    backslash, so a string that ends with one looks like an escaped quote and is told apart by what follows.
    Output that does not parse raises OutcomeUnknown, because the query did run."""
    if not text:
        return [], []
    header, _, body = text.partition("\n")
    columns = header.split(", ")
    rows_, pos = [], 0
    try:
        while pos < len(body):
            row = []
            while True:
                value, pos = _typed_value(body, pos)
                row.append(value)
                if not body.startswith(", ", pos):
                    break
                pos += 2
            if len(row) != len(columns) or (pos < len(body) and body[pos] != "\n"):
                raise ValueError(pos)
            rows_.append(row)
            pos += 1
    except ValueError:
        raise OutcomeUnknown("the query ran but the cypher-shell output could not be read.") from None
    return columns, rows_


def _typed_value(text, pos):
    """(value, next position) for the one value that starts at pos. A node reads as the map of its
    properties, as it does over HTTP. Raises ValueError when there is none."""
    if text.startswith('"', pos):
        m = _STRING.match(text, pos)
        if not m:
            raise ValueError(pos)
        return m.group(1).replace('\\"', '"'), m.end()
    node = _NODE.match(text, pos)
    if node:
        pos = node.end()
        props, pos = _typed_value(text, pos) if text.startswith("{", pos) else ({}, pos)
        if not text.startswith(")", pos):
            raise ValueError(pos)
        return props, pos + 1
    opening = text[pos:pos + 1]
    if opening in ("[", "{"):
        closing = {"[": "]", "{": "}"}[opening]
        items, keys = [], []
        pos += 1
        while not text.startswith(closing, pos):
            if items:
                if not text.startswith(", ", pos):
                    raise ValueError(pos)
                pos += 2
            if opening == "{":
                key = _KEY.match(text, pos)
                if not key:
                    raise ValueError(pos)
                keys.append(key.group(2) or key.group(1).replace("``", "`"))
                pos = key.end()
            value, pos = _typed_value(text, pos)
            items.append(value)
        return (dict(zip(keys, items)) if opening == "{" else items), pos + 1
    m = _BARE.match(text, pos)
    if not m:
        raise ValueError(pos)
    word = m.group()
    if word in ("NULL", "TRUE", "FALSE"):
        return {"NULL": None, "TRUE": True, "FALSE": False}[word], m.end()
    if _INT.match(word):
        return int(word), m.end()
    return (float(word) if _FLOAT.match(word) else word), m.end()


def _plain_records(text):
    """Split cypher-shell --format plain output into records, each a list of raw field strings, by
    reversing that format's quoting exactly rather than trusting a general CSV dialect.

    cypher-shell's plain format, verified against the live shell, joins a row's fields with a
    comma-space. A string field is wrapped in double quotes; inside it each double quote is escaped
    as backslash-quote and every other character, a backslash included, is left literal. Crucially it
    does NOT double a backslash, so an earlier reading of this output as backslash-escaped CSV was
    wrong twice over. It halved a literal backslash. On a value holding a backslash-quote pair it lost
    the quote's escape, so the following comma split the field and the row's column count no longer
    matched the header. A non-string field (a number, NULL) is bare. A quoted field may hold
    commas and embedded newlines, so a record can span physical lines; only a newline met outside
    quotes ends a record. Collection values (lists, maps) are not representable here and must not be
    returned by queries parsed through rows(); return flat scalar columns instead."""
    records = []
    record = []
    field = []
    in_quotes = False
    open_field = False  # a field is currently being accumulated (even an empty bare one)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if in_quotes:
            if c == "\\" and i + 1 < n and text[i + 1] == '"':
                field.append('"')      # backslash-quote is an escaped quote -> one literal quote
                i += 2
            elif c == '"':
                in_quotes = False       # the field's closing quote
                i += 1
            else:
                field.append(c)         # any other char, backslash included, is literal
                i += 1
            continue
        if c == '"':
            in_quotes = True
            open_field = True
            i += 1
        elif c in "\n\r":
            if open_field or record:
                record.append("".join(field))
                records.append(record)
                record, field, open_field = [], [], False
            i += 1
        elif c == "," and i + 1 < n and text[i + 1] == " ":
            record.append("".join(field))  # comma-space field separator
            field, open_field = [], False
            i += 2
        elif c == ",":
            record.append("".join(field))
            field, open_field = [], False
            i += 1
        else:
            field.append(c)
            open_field = True
            i += 1
    if open_field or record:
        record.append("".join(field))
        records.append(record)
    return records


def rows(text):
    """Parse cypher-shell --format plain output into a list of dicts. The first record is the header;
    each later record is one row. _plain_records reverses cypher-shell's quoting so a value holding
    quotes, backslashes and commas round-trips intact. Empty output is no rows.

    A row whose field count does not match the header is a parse failure, not a row to skip. Returning
    partial data here once let the DONE gate pass a task while one acceptance criterion, dropped in
    parsing, was invisible to it. So this raises rather than drop a row: the gate and every other
    reader fail closed instead of silently losing a record."""
    text = (text or "").strip()
    if not text:
        return []
    records = _plain_records(text)
    if not records:
        return []
    header = records[0]
    out = []
    for r in records[1:]:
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
