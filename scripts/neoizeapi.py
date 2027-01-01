#!/usr/bin/env python3
"""
neoizeapi - `neoize api`, the interface another plugin uses to reach the graph.

One JSON request on stdin, one JSON response on stdout. The README section "For other plugins" is the
contract. INTERFACE changes only when a caller written for the old number would break. A new optional field
does not change it.
"""
import json
import time

import neoizelib as nl
import neoizelocation

INTERFACE = neoizelocation.INTERFACE
DEFAULT_TIMEOUT = 30
SERVERS = {"project": nl.container, "global": nl.global_container}


class Refused(Exception):
    """A failure the caller is told about: error.code, error.message and the optional fields."""

    def __init__(self, code, message, query=None, may_have_run=False):
        super().__init__(message)
        self.error = {"code": code, "message": message, "may_have_run": may_have_run}
        if query is not None:
            self.error["query"] = query


def answer(request_text):
    """The response to one request, as a dict. It has an "error" key when the request failed."""
    response = {"interface": INTERFACE, "version": neoizelocation.version()}
    try:
        server, timeout, queries = _parse(request_text)
        _run(response, server, timeout, queries)
    except Refused as exc:
        response["error"] = exc.error
    except Exception as exc:
        # The type only. The text of a subprocess error holds the command and so the password.
        response["error"] = {"code": "internal", "message": f"neoize failed unexpectedly: {type(exc).__name__}",
                             "may_have_run": True}
    if "error" in response:
        response["error"]["message"] = response["error"]["message"].replace(nl.creds()[1], "***")
    return response


def _parse(text):
    def bad(message):
        return Refused("bad_request", message)

    try:
        request = json.loads(text)
    except ValueError as exc:
        raise bad(f"the request on stdin is not JSON: {exc}")
    if not isinstance(request, dict):
        raise bad("the request must be a JSON object.")
    if "interface" not in request:
        raise bad(f'the request must name the interface version, for example {{"interface": {INTERFACE}}}.')
    if request["interface"] != INTERFACE:
        raise Refused("unsupported_interface", f"this neoize speaks interface {INTERFACE} and the request "
                      f"asks for {request['interface']}. Update the older of the two plugins.")
    unknown = sorted(set(request) - {"interface", "server", "timeout", "queries"})
    if unknown:
        raise bad(f"unknown field in the request: {', '.join(unknown)}")
    server = request.get("server", "project")
    if server not in ("project", "global"):
        raise bad('server must be "project" or "global".')
    timeout = request.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise bad("timeout must be a number of seconds above 0.")
    queries = request.get("queries", [])
    if not isinstance(queries, list):
        raise bad("queries must be a list.")
    for i, q in enumerate(queries):
        if not isinstance(q, dict) or not isinstance(q.get("query"), str) or not q["query"].strip():
            raise bad(f'queries[{i}] must be an object with a "query" string.')
        if set(q) - {"query", "params"} or not isinstance(q.get("params", {}), dict):
            raise bad(f'queries[{i}] may hold only "query" and a "params" object.')
    return server, timeout, queries


def _run(response, server, timeout, queries):
    deadline = time.monotonic() + timeout
    scope = {"product": nl.product(), "products": nl.read_products()}
    name = SERVERS[server]()
    response.update(scope, mode=nl.mode(), project_dir=nl.project_dir(), neoize_dir=nl.neoize_dir(),
                    project=nl.project_json(), home=nl.shared_dir(), server=server, container=name)
    why = nl.why_not_running(name, timeout)
    response["running"] = why is None
    response["results"] = []
    if why and queries:
        raise Refused("not_running", why)
    for i, q in enumerate(queries):
        left = deadline - time.monotonic()
        if left <= 0:
            raise Refused("timeout", f"out of time after {timeout}s, before queries[{i}] was sent.", i)
        try:
            rows = nl.query_rows(q["query"], {**scope, **q.get("params", {})}, left, name)
        except TimeoutError:
            raise Refused("timeout", f"queries[{i}] got no answer within {timeout}s and may have run.", i, True)
        except nl.OutcomeUnknown as exc:
            raise Refused("query_failed", str(exc), i, True)
        except nl.QueryError as exc:
            raise Refused("query_failed", str(exc), i)
        response["results"].append({"rows": rows})
