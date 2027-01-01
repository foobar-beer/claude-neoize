#!/usr/bin/env python3
"""SessionStart hook: publish where this neoize is, so hooks and MCP servers of other plugins find it.
Prints nothing and never blocks the session."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
try:
    import neoizelocation
    neoizelocation.publish()
except Exception as exc:
    print(f"neoize: location not published: {exc}", file=sys.stderr)
