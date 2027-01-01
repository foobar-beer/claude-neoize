#!/usr/bin/env python3
"""
neoizelocation - tells other plugins where this neoize is.

Claude Code puts a plugin's bin/ on PATH in the Bash tool only. A hook or an MCP server of another plugin
does not have it there. The plugin folder also changes with every update. So neoize writes its place to
~/.neoize/run/location.json when a session starts and when its MCP server starts. The README section "For
other plugins" says how to read it.
"""
import json
import os
import re

import neoizelib as nl

INTERFACE = 1


def version(root=nl.PLUGIN_ROOT):
    """The version in the plugin manifest under root, or None when there is no readable one."""
    try:
        with open(os.path.join(root, ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            return json.load(fh)["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _order(text):
    return [int(n) for n in re.findall(r"\d+", text)[:3]]


def _published_version(path):
    """The version that works at the published location now, or None. It is read from the plugin found
    there and not from the file, because a git checkout changes its version in place. Claude Code marks a
    version it has replaced with .orphaned_at some days before it deletes the folder."""
    try:
        with open(path, encoding="utf-8") as fh:
            command = json.load(fh)["command"]
        root = os.path.dirname(os.path.dirname(command))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not os.path.isfile(command) or os.path.exists(os.path.join(root, ".orphaned_at")):
        return None
    return version(root)


def publish(root=nl.PLUGIN_ROOT):
    """Write this plugin's location unless a newer neoize that still works is already there. Sessions with
    different versions start at the same time, so the check and the write happen under one file lock."""
    mine = version(root)
    if mine is None:
        return
    import fcntl  # here, because `neoize api` imports this module and does not need it
    run = os.path.join(nl.shared_dir(), "run")
    path = os.path.join(run, "location.json")
    os.makedirs(run, exist_ok=True)
    with open(os.path.join(run, "location.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # The home may be a git repo that `wf backup` pushes. The location holds for this machine only.
        ignore = os.path.join(run, ".gitignore")
        if not os.path.isfile(ignore):
            nl.write_atomic(ignore, "*\n")
        there = _published_version(path)
        if there is None or _order(there) <= _order(mine):
            nl.write_atomic(path, json.dumps({
                "interface": INTERFACE, "version": mine,
                "command": os.path.join(os.path.realpath(root), "bin", "neoize")}, indent=2) + "\n")
