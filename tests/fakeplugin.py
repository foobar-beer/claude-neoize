"""Shared by the tests that run neoize the way another plugin does: as a separate process, against a local
HTTP server that answers like Neo4j and a `docker` command that answers like Docker. No container needed."""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWORD = "secret-pass-4711"
TASK_LAYER = ("wf", "wfgate.py", "wfschema.py")

DOCKER = """#!/bin/sh
case "$1" in
  ps) [ -z "$FAKE_PS_FAILS" ] || { echo "daemon is down" >&2; exit 1; }; printf '%s\\n' $FAKE_RUNNING ;;
  port) [ -n "$FAKE_PORT" ] || exit 1; echo "127.0.0.1:$FAKE_PORT" ;;
  exec) [ -z "$FAKE_SHELL_SLEEP" ] || exec sleep "$FAKE_SHELL_SLEEP"
        { [ ! -f "$FAKE_WATCH" ] || echo "WATCHED FILE EXISTS"; cat; echo; } >> "${FAKE_LOG:-/dev/null}"
        printf '%s' "$FAKE_SHELL"; exit "${FAKE_SHELL_EXIT:-0}" ;;
esac
"""


def copy_plugin(dest, version=None, without=()):
    """An installed copy of the plugin, as in the plugin cache."""
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".git", "assets", "tests", "__pycache__", *without))
    if version:
        path = os.path.join(dest, ".claude-plugin", "plugin.json")
        with open(path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(dict(manifest, version=version), fh)
    return dest


def environment(tmp, **extra):
    """A process environment with the fake docker first on PATH and nothing of this machine's neoize."""
    fake_bin = os.path.join(tmp, "fake-bin")
    os.makedirs(fake_bin, exist_ok=True)
    docker = os.path.join(fake_bin, "docker")
    with open(docker, "w", encoding="utf-8") as fh:
        fh.write(DOCKER)
    os.chmod(docker, 0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NEOIZE_", "CLAUDE_"))}
    env.update(PATH=fake_bin + os.pathsep + env["PATH"], NEOIZE_HOME=os.path.join(tmp, "home"),
               NEOIZE_NEO4J_PASSWORD=PASSWORD, FAKE_RUNNING="neoize-neo4j")
    env.update(extra)
    return env


def call(command, request, env, cwd):
    """(exit status, response, stderr) of one `neoize api` call."""
    text = request if isinstance(request, str) else json.dumps(request)
    p = subprocess.run([*command, "api"], input=text, text=True, capture_output=True, env=env, cwd=cwd, timeout=60)
    return p.returncode, json.loads(p.stdout), p.stderr


PYTHON = sys.executable
