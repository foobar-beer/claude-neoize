#!/usr/bin/env python3
"""
wfschema - validate work-state objects and the Task state machine against templates/workstate.schema.json,
without a dependency. The wf CLI imports this so the enforced contract (required fields, closed enums, the
allowed transitions, the deferral approver, the diff-scan markers) has ONE source of truth: the schema
file. A guard that reads its rules from the schema cannot drift from the schema it claims to enforce. This
mirrors lessonschema.py.

validate(label, obj) returns a list of human-readable problems for ONE object, empty when it is clean.
"""
import json
import os

_SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "templates", "workstate.schema.json",
)


def _schema():
    with open(_SCHEMA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


_S = _schema()
TASK_STATES = _S["task_states"]
TERMINAL_STATES = _S["terminal_states"]
TRANSITIONS = _S["transitions"]
GATED = _S.get("gated_transitions", {})
DEFERRAL_APPROVER = _S["deferral_approver"]
DIFF_SCAN_MARKERS = _S.get("diff_scan_markers", [])
_DEFS = _S.get("$defs", {})


def labels():
    """The work-state node labels the schema defines."""
    return list(_DEFS.keys())


def enum_for(label, field):
    """The closed set of values a property may take, read from the schema. The CLI uses this for its
    argparse choices so a command's accepted values cannot drift from what validate() enforces: the enum
    lives in one place. Returns an empty list when the label or field has no enum."""
    spec = _DEFS.get(label) or {}
    pspec = spec.get("properties", {}).get(field, {})
    return list(pspec.get("enum", []))


def validate(label, obj):
    """Problems with ONE work-state object of the given label, as a list of strings (empty = clean).
    Checks required-field presence and closed-enum membership, read from the schema. Extra fields are
    allowed (timestamps and provenance vary), unlike the lesson taxonomy."""
    out = []
    spec = _DEFS.get(label)
    if spec is None:
        return [f"unknown work-state label '{label}' (known: {', '.join(labels())})"]
    props = spec.get("properties", {})
    for field in spec.get("required", []):
        if field not in obj or obj[field] in (None, ""):
            out.append(f"missing required field '{field}'")
    for field, pspec in props.items():
        if field in obj and "enum" in pspec and obj[field] not in pspec["enum"]:
            out.append(f"{field}={obj[field]!r} is not one of {pspec['enum']}")
    return out


def can_transition(frm, to):
    """True when a Task may move from state frm to state to by the state machine. The gate CHECKS for DONE
    and DEFERRED (evidence, review, approval) are enforced separately by wf; this only answers whether the
    edge exists at all."""
    return to in TRANSITIONS.get(frm, [])
