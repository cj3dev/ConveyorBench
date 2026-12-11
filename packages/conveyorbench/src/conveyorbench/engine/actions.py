from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any

from conveyorbench.canon import canonical_json

from .state import EngineState

ERROR_CODES = (
    "E_SCHEMA",
    "E_UNKNOWN_OP",
    "E_UNKNOWN_ITEM",
    "E_UNKNOWN_NODE",
    "E_UNKNOWN_SEGMENT",
    "E_UNKNOWN_DEST",
    "E_NODE_KIND",
    "E_EXIT_RANGE",
    "E_BAD_ORDER",
    "E_TOO_MANY_ACTIONS",
    "E_NOTE_LIMIT",
)
MAX_SAFE = 2**53 - 1
RETAINED_REJECT_BODY_BYTES = 8 * 1024 * 1024
RETAINED_REJECT_BODY_BYTES_PER_TICK = 2 * 1024 * 1024
KNOWN_OPS = frozenset(("route", "unroute", "set_table", "merge_policy", "segment", "note"))
ROUTE_OPS = frozenset(("route", "unroute"))
MERGE_POLICIES = frozenset(("ROUND_ROBIN", "PRIORITY"))
EXPECTED_FIELDS = {
    "route": (frozenset(("op", "item", "node", "exit")),),
    "unroute": (frozenset(("op", "item", "node")),),
    "set_table": (frozenset(("op", "node", "table")),),
    "segment": (frozenset(("op", "seg", "run")),),
    "note": (frozenset(("op", "text")), frozenset(("op", "text", "anchor"))),
}
MERGE_FIELDS = {
    "ROUND_ROBIN": frozenset(("op", "node", "policy")),
    "PRIORITY": frozenset(("op", "node", "policy", "order")),
}


def _safe_int(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= MAX_SAFE


def _valid_id(value: Any) -> bool:
    return type(value) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", value) is not None


def _retention_safe(action: Any) -> bool:
    # Count container levels (root = 1) without relying on caller stack depth.
    # Iterator frames bound work and memory even for arbitrarily wide containers.
    # Cycles terminate at level 65, before encoding or copying.
    pending = [(iter((action,)), 1, False)]
    nodes = 0
    while pending:
        children, depth, mapping = pending[-1]
        try:
            value = next(children)
        except StopIteration:
            pending.pop()
            continue
        nodes += 1
        if nodes > 1024:
            return False
        if mapping:
            key, value = value
            if type(key) is not str or len(key) > 1024:
                return False
        if isinstance(value, str) and len(value) > 1024:
            return False
        if isinstance(value, (dict, list, tuple)):
            if depth > 64:
                return False
            mapping = isinstance(value, dict)
            pending.append((iter(value.items() if mapping else value), depth + 1, mapping))
        elif type(value) is int and not -MAX_SAFE <= value <= MAX_SAFE:
            return False
    return True


def _body(action: Any, state: EngineState) -> Any:
    if state._reject_body_budget_exhausted or not _retention_safe(action):
        return None
    try:
        encoded = canonical_json(action)
        size = len(encoded)
        if size > 1024:
            return None
        if state.retained_reject_body_bytes + size > RETAINED_REJECT_BODY_BYTES:
            state._reject_body_budget_exhausted = True
            return None
        if state._tick_reject_body_bytes + size > RETAINED_REJECT_BODY_BYTES_PER_TICK:
            state._tick_reject_body_budget_exhausted = True
        if state._tick_reject_body_budget_exhausted:
            return None
        snapshot = json.loads(encoded)
        state.retained_reject_body_bytes += size
        state._tick_reject_body_bytes += size
        if state.retained_reject_body_bytes == RETAINED_REJECT_BODY_BYTES:
            state._reject_body_budget_exhausted = True
        return snapshot
    except (ValueError, RecursionError, UnicodeEncodeError):
        return None


def _feedback(tick: int, index: int, code: str, detail: str) -> dict:
    clean = "".join(c for c in detail if " " <= c <= "~")[:200]
    return {"tick": tick, "index": index, "code": code, "detail": clean}


def apply_actions(
    state: EngineState, actions: list, tick: int, max_actions: int
) -> tuple[dict, list[dict], list[list]]:
    accepted: list[list] = []
    rejected: list[list] = []
    feedback: list[dict] = []
    notes: list[list] = []
    note_count = 0
    state._tick_reject_body_bytes = 0
    state._tick_reject_body_budget_exhausted = False
    for index, action in enumerate(actions):
        if index >= max_actions:
            code = "E_TOO_MANY_ACTIONS"
            detail = f"action limit {max_actions} exceeded; {len(actions) - max_actions} actions dropped"
            rejected.append([max_actions, code, None])
            feedback.append(_feedback(tick, max_actions, code, detail))
            break
        code, detail, normalized, note = _apply_one(state, action, note_count)
        if code is None:
            accepted.append([index, deepcopy(normalized)])
            if note is not None:
                notes.append(deepcopy(note))
                note_count += 1
            continue
        if note is not None:
            notes.append(deepcopy(note))
            note_count += 1
        rejected.append([index, code, _body(action, state)])
        feedback.append(_feedback(tick, index, code, detail))
    return {"ok": accepted, "rej": rejected}, feedback, notes


def _apply_one(state: EngineState, action: Any, note_count: int):
    none = (None,)
    if not isinstance(action, dict) or not isinstance(action.get("op"), str):
        return "E_SCHEMA", "action must be an object with string op", action, *none
    op = action["op"]
    if op not in KNOWN_OPS:
        return "E_UNKNOWN_OP", f"unsupported op {op}", action, *none
    if op in EXPECTED_FIELDS and action.keys() not in EXPECTED_FIELDS[op]:
        return "E_SCHEMA", "fields do not match action schema", action, *none
    if op == "merge_policy":
        policy = action.get("policy")
        if type(policy) is not str or policy not in MERGE_POLICIES or action.keys() != MERGE_FIELDS[policy]:
            return "E_SCHEMA", "fields do not match merge_policy schema", action, *none
    # Validate the entire wire shape before checking any entity or node kind.
    if not _valid_fields(op, action):
        return "E_SCHEMA", "fields do not match action schema", action, *none

    if op in ROUTE_OPS:
        # In the system = queued or on a belt (spec 04 section 7.1); a binned item's sortation is final.
        location = state.location(action["item"])
        if location is None or location[0] == "bin":
            return "E_UNKNOWN_ITEM", f"item {action['item']} is not in the system", action, *none
        if action["node"] not in state.layout.nodes:
            return "E_UNKNOWN_NODE", f"unknown node {action['node']}", action, *none
        node = state.layout.nodes[action["node"]]
        if node["kind"] != "DIVERT":
            return "E_NODE_KIND", f"node {action['node']} is not DIVERT", action, *none
        if op == "route":
            if not 0 <= action["exit"] < len(node["exits"]):
                return "E_EXIT_RANGE", f"exit {action['exit']} out of range", action, *none
            state.routes[(action["item"], action["node"])] = action["exit"]
        else:
            state.routes.pop((action["item"], action["node"]), None)
        return None, "", action, *none

    if op == "set_table":
        if action["node"] not in state.layout.nodes:
            return "E_UNKNOWN_NODE", f"unknown node {action['node']}", action, *none
        node = state.layout.nodes[action["node"]]
        unknown = sorted(set(action["table"]) - set(state.scenario.destinations))
        if unknown:
            return "E_UNKNOWN_DEST", f"unknown destination {unknown[0]}", action, *none
        if node["kind"] != "DIVERT":
            return "E_NODE_KIND", f"node {action['node']} is not DIVERT", action, *none
        if any(not 0 <= value < len(node["exits"]) for value in action["table"].values()):
            return "E_EXIT_RANGE", "table exit out of range", action, *none
        if action["table"]:
            state.tables[action["node"]] = dict(sorted(action["table"].items()))
        else:
            state.tables.pop(action["node"], None)
        return None, "", action, *none

    if op == "merge_policy":
        if action["node"] not in state.layout.nodes:
            return "E_UNKNOWN_NODE", f"unknown node {action['node']}", action, *none
        node = state.layout.nodes[action["node"]]
        if node["kind"] != "MERGE":
            return "E_NODE_KIND", f"node {action['node']} is not MERGE", action, *none
        if action["policy"] == "PRIORITY":
            order = action.get("order")
            if sorted(order) != sorted(node["in"]):
                return "E_BAD_ORDER", "priority order must be a permutation of merge inputs", action, *none
            state.merge_policy[action["node"]] = ("PRIORITY", tuple(order))
        else:
            state.merge_policy[action["node"]] = ("ROUND_ROBIN", tuple(node["in"]))
        return None, "", action, None

    if op == "segment":
        if action["seg"] not in state.layout.segments:
            return "E_UNKNOWN_SEGMENT", f"unknown segment {action['seg']}", action, *none
        state.ctrl_run[action["seg"]] = action["run"]
        return None, "", action, None

    text = action.get("text")
    anchor = action.get("anchor")
    if note_count >= 5:
        return "E_NOTE_LIMIT", "at most 5 notes per tick", action, *none
    if len(text) > 200:
        return "E_NOTE_LIMIT", "note truncated to 200 characters", action, [text[:200], anchor]
    return None, "", action, [text, anchor]


def _valid_anchor(value: Any) -> bool:
    if not isinstance(value, dict) or len(value) != 1:
        return False
    kind, target = next(iter(value.items()))
    if kind == "item":
        return _safe_int(target, 1)
    return kind in ("node", "seg") and _valid_id(target)


def _valid_fields(op: str, action: dict) -> bool:
    if op in ROUTE_OPS:
        return (
            _safe_int(action["item"], 1)
            and _valid_id(action["node"])
            and (op == "unroute" or _safe_int(action["exit"]))
        )
    if op == "set_table":
        return (
            _valid_id(action["node"])
            and isinstance(action["table"], dict)
            # Table keys are unconstrained JSON property names in the schema.
            and all(type(k) is str and _safe_int(v) for k, v in action["table"].items())
        )
    if op == "merge_policy":
        return _valid_id(action["node"]) and (
            action["policy"] == "ROUND_ROBIN"
            or (
                isinstance(action["order"], list)
                and len(action["order"]) >= 2
                and all(_valid_id(value) for value in action["order"])
            )
        )
    if op == "segment":
        return _valid_id(action["seg"]) and type(action["run"]) is bool
    return (
        type(action["text"]) is str
        and all(" " <= char <= "~" for char in action["text"])
        and ("anchor" not in action or _valid_anchor(action["anchor"]))
    )
