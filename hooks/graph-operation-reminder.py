#!/usr/bin/env python3
"""PreToolUse reminder: before a named OPERATION, pull its lessons from the knowledge graph.

The code-lesson layer is retrieved by symbol/file/topic. This is the process layer: a handful of
decision points (closing a ticket, a mutation check, a release) each carry behavioural lessons
anchored to an Operation node, and this hook queries them at the moment the operation fires, so the
check does not depend on the agent remembering to look. Reaching into the node and finding nothing
is the expected case and is strictly better than skipping it and repeating a known mistake, so the
hook ALWAYS reminds on a matched operation, printing "0 lessons" when there are none.

It never blocks: it surfaces the reminder to Claude through the PreToolUse additionalContext channel
and allows the call. It fails OPEN, so a bad payload, no graph, no docker or a slow query never
interrupts the session. Reads the PreToolUse payload on stdin. A stderr note on exit 0 would be
invisible to Claude, so the reminder goes in the JSON additionalContext field instead.

The triggers are DATA, not code: this script is project-agnostic. It reads the trigger table from
`.neoize/triggers.json` in the project, found by the shared resolver that walks up from the cwd (then
$CLAUDE_PROJECT_DIR) to the nearest ancestor project, so a project maps its own tool calls to its own
Operation ids without editing this file. Each trigger
is {"tool": "<ToolName>", "contains": "<substring or null>", "operation": "<operation-id>"}. The
`contains` substring is matched case-insensitively against the JSON-serialised tool_input; null means
"any call to this tool".

Connection comes from the plugin's configured options, which Claude Code exports to a hook process as
CLAUDE_PLUGIN_OPTION_NEO4J_CONTAINER / _USER / _PASSWORD. For a direct (non-plugin) run the matching
NEOIZE_NEO4J_* environment variable is honoured instead, then the local docker-compose default. The
password is a loopback throwaway, never read from an ambient credential the user did not configure.
"""
import base64
import json
import os
import subprocess
import sys
import urllib.request

# Resolve the product through the ONE shared resolver (neoizelib), so the hook, wf, the CLI and the MCP
# server never disagree about which product a session is in. A disagreement would make this reminder pull
# lessons from a different product than the work-state the rest of neoize sees. The hook must fail OPEN,
# so the import is guarded: if the shared lib cannot load (a broken install), the resolvers below fall
# back to the same upward walk inline rather than crash the session or revert to the old cwd-only miss.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
try:
    import neoizelib  # noqa: E402
except Exception:
    neoizelib = None


def _conf(key, legacy_env, default):
    # Prefer the value the user set at plugin-configure time (userConfig), then a hand-set env var for
    # a terminal run, then the shipped default. Empty counts as unset so a blank option falls through.
    return (os.environ.get("CLAUDE_PLUGIN_OPTION_" + key)
            or os.environ.get(legacy_env)
            or default)


CONTAINER = _conf("NEO4J_CONTAINER", "NEOIZE_NEO4J_CONTAINER", "neoize-neo4j")
USER = _conf("NEO4J_USER", "NEOIZE_NEO4J_USER", "neo4j")
PASSWORD = _conf("NEO4J_PASSWORD", "NEOIZE_NEO4J_PASSWORD", "neoize-local")


SHARED = "shared"


def _project_dir():
    """The project root whose .neoize scopes this session, through the ONE shared resolver so the hook
    agrees with wf, the CLI and the MCP server. The inline fallback is used only if the shared lib could
    not be imported: it is the same upward walk to the nearest ancestor .neoize/project.json, skipping the
    server home, so even then the hook resolves the ancestor rather than the old cwd-only miss."""
    if neoizelib is not None:
        return neoizelib.project_dir()
    for start in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")):
        if not start:
            continue
        cur = os.path.abspath(start)
        while True:
            cand = os.path.join(cur, ".neoize")
            if os.path.isfile(os.path.join(cand, "project.json")) and not _fallback_is_server_home(cand):
                return cur
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()


def _fallback_is_server_home(neoize_path):
    """Fallback-only: True if a candidate .neoize is the server home or inside it, so the inline walk and
    the inline project.json read skip it exactly as neoizelib does when the shared lib is available."""
    try:
        home = os.path.realpath(os.environ.get("NEOIZE_HOME")
                                or os.path.join(os.path.expanduser("~"), ".neoize"))
        rp = os.path.realpath(neoize_path)
    except OSError:
        return False
    return rp == home or rp.startswith(home + os.sep)


def _triggers_path():
    """Find .neoize/triggers.json in the resolved project root (the walk reaches it from a subdirectory,
    a worktree or a child repo of a multi-repo workspace, not only the directory the harness names)."""
    path = os.path.join(_project_dir(), ".neoize", "triggers.json")
    return path if os.path.isfile(path) else None


def _product():
    """The project's own product, from the shared resolver. The reminder pulls lessons from this product
    AND the shared layer together, so it must match the product the rest of neoize resolves."""
    if neoizelib is not None:
        return neoizelib.product()
    env = os.environ.get("NEOIZE_PRODUCT")
    if env:
        return env
    p = _project_json().get("product")
    if p:
        return p
    proj = _project_dir()
    try:
        top = subprocess.run(["git", "-C", proj, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, check=False).stdout.strip()
        if top:
            return os.path.basename(top)
    except Exception:
        pass
    return os.path.basename(os.path.abspath(proj))


def _read_products():
    """The products the reminder spans: the shared baseline plus this project's own, so an operation pulls
    both its universal lessons (git-push discipline) and this project's own."""
    if neoizelib is not None:
        return neoizelib.read_products()
    cur = _product()
    return [SHARED] if cur == SHARED else [SHARED, cur]


def _project_json():
    if neoizelib is not None:
        return neoizelib.project_json()
    nd = os.path.join(_project_dir(), ".neoize")
    if _fallback_is_server_home(nd):
        return {}
    try:
        return json.load(open(os.path.join(nd, "project.json"), encoding="utf-8"))
    except Exception:
        return {}


def _container():
    """The container to reach. project.json "container" wins; else neoize-<product> in project mode; else
    the configured/global default, so the reminder queries the same graph the rest of neoize uses."""
    pj = _project_json()
    if pj.get("container"):
        return pj["container"]
    if (pj.get("mode") or "global").lower() == "project":
        return f"neoize-{_product()}"
    return CONTAINER


def load_triggers():
    path = _triggers_path()
    if not path:
        return []
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception:
        return []
    rows = data.get("triggers", data) if isinstance(data, dict) else data
    out = []
    for r in rows or []:
        tool = r.get("tool")
        if tool:
            out.append((tool, r.get("contains"), r.get("operation")))
    return out


LESSONS_QUERY = ("MATCH (l:Lesson)-[:ANCHORS_TO]->(o:Operation {id:$op}) "
                 "WHERE l.product IN $products AND o.product IN $products RETURN l.title ORDER BY l.title")

# Together these stay under the 15 s the hook gets in hooks.json.
PORT_TIMEOUT = 2
HTTP_TIMEOUT = 3
SHELL_TIMEOUT = 8

DOWN = "down"
SLOW = "slow"


def _http_address(container):
    """host:port the container publishes Neo4j's HTTP port on, or None. Asked of docker because a
    project-mode server publishes on its own port. A wildcard bind is reached over loopback."""
    out = subprocess.run(["docker", "port", container, "7474/tcp"],
                         capture_output=True, text=True, timeout=PORT_TIMEOUT)
    if out.returncode != 0 or not out.stdout.strip():
        return None
    host, _, port = out.stdout.splitlines()[0].strip().rpartition(":")
    return f"{'127.0.0.1' if host in ('', '0.0.0.0', '[::]') else host}:{port}"


def _titles_http(address, operation):
    """The titles over Neo4j's HTTP endpoint. Milliseconds, where cypher-shell pays for a JVM start."""
    body = json.dumps({"statements": [{
        "statement": LESSONS_QUERY,
        "parameters": {"op": operation, "products": _read_products()},
    }]}).encode()
    auth = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    req = urllib.request.Request(f"http://{address}/db/neo4j/tx/commit", body,
                                 {"Content-Type": "application/json", "Authorization": f"Basic {auth}"})
    # No proxy: this is a loopback call and an http_proxy in the environment must not carry it away.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=HTTP_TIMEOUT) as resp:
        data = json.load(resp)
    if data["errors"]:
        raise RuntimeError(data["errors"][0].get("code"))
    return [row["row"][0] for row in data["results"][0]["data"]]


def _titles_shell(container, operation):
    """The same titles through the container's cypher-shell, for a server whose HTTP port is not published."""
    out = subprocess.run(
        ["docker", "exec", "-i", container, "cypher-shell",
         "-u", USER, "-p", PASSWORD, "--format", "plain",
         "--param", f"products => {json.dumps(_read_products())}",
         "--param", f"op => {json.dumps(operation)}"],
        input=LESSONS_QUERY, text=True, capture_output=True, timeout=SHELL_TIMEOUT,
    )
    if out.returncode != 0:
        raise RuntimeError("cypher-shell failed")
    titles = [line.strip().strip('"') for line in out.stdout.strip().splitlines()]
    return [t for t in titles if t and t != "l.title"]


def lessons_for(operation):
    """(titles, None) for the lessons anchored to this Operation across the shared+project union, or
    (None, SLOW) when the graph did not answer in time and (None, DOWN) when it could not be reached.
    Scoped to $products so other products' reminders never leak in, while the universal (shared) lessons
    for this operation always do."""
    container = _container()
    slow = False
    try:
        address = _http_address(container)
        if address:
            return _titles_http(address, operation), None
    except Exception as exc:
        slow = _timed_out(exc)
    try:
        return _titles_shell(container, operation), None
    except Exception as exc:
        slow = slow or _timed_out(exc)
    return None, SLOW if slow else DOWN


def _timed_out(exc):
    return isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)) \
        or isinstance(getattr(exc, "reason", None), TimeoutError)


def _emit(note):
    """Surface the reminder to Claude and allow the call. A PreToolUse hook's exit-0 stderr is invisible
    to Claude, so the note goes in hookSpecificOutput.additionalContext (well under the 10k cap here)."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "additionalContext": note,
    }}))
    sys.exit(0)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    tool = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input") or {}
    blob = json.dumps(tool_input, ensure_ascii=False).lower()

    operation = None
    for name, needle, op in load_triggers():
        if tool == name and (needle is None or str(needle).lower() in blob):
            operation = op
            break
    if operation is None:
        sys.exit(0)

    titles, why = lessons_for(operation)
    if why == SLOW:
        _emit(f'Before "{operation}" there are graph lessons to pull, but the graph did not answer in time. '
              f'It may be up on a busy machine, so do not report it as down. Query it yourself before you act.')
    if titles is None:
        _emit(f'Before "{operation}" there are graph lessons to pull, but the graph is not reachable '
              f'right now (check it is up). Proceeding.')

    query = (f"MATCH (l:Lesson)-[:ANCHORS_TO]->(o:Operation {{id:'{operation}'}}) "
             f"WHERE l.product IN $products AND o.product IN $products RETURN l.title, l.body")
    if titles:
        listing = "".join(f"\n  - {t}" for t in titles)
        _emit(f'Before "{operation}" the graph has {len(titles)} lesson(s):{listing}\n'
              f'Pull the bodies before you act:  {query}')
    else:
        _emit(f'Before "{operation}" the graph has 0 lessons (none yet, which is fine). '
              f'If this operation just bit you, author one anchored to Operation {{id:"{operation}"}}.')


if __name__ == "__main__":
    main()
