from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from conveyorbench.sdk.ops import MergePolicy, Note, Route, Segment, SetTable, Unroute

ROOT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((ROOT / "schemas/conveyorbench-0.1.schema.json").read_text())
ACTION_SCHEMA = {"$ref": "#/$defs/Action", "$defs": SCHEMA["$defs"]}


@pytest.mark.parametrize(
    ("operation", "wire"),
    [
        (Route(item=1, node="DV1", exit=1), {"op": "route", "item": 1, "node": "DV1", "exit": 1}),
        (Unroute(item=1, node="DV1"), {"op": "unroute", "item": 1, "node": "DV1"}),
        (SetTable(node="DV1", table={"D1": 0}), {"op": "set_table", "node": "DV1", "table": {"D1": 0}}),
        (MergePolicy(node="M1"), {"op": "merge_policy", "node": "M1", "policy": "ROUND_ROBIN"}),
        (
            MergePolicy(node="M1", policy="PRIORITY", order=["s1", "s2"]),
            {"op": "merge_policy", "node": "M1", "policy": "PRIORITY", "order": ["s1", "s2"]},
        ),
        (Segment(seg="s1", run=False), {"op": "segment", "seg": "s1", "run": False}),
        (Note(text="look", item=1), {"op": "note", "text": "look", "anchor": {"item": 1}}),
        (Note(text="look", node="DV1"), {"op": "note", "text": "look", "anchor": {"node": "DV1"}}),
        (Note(text="look", seg="s1"), {"op": "note", "text": "look", "anchor": {"seg": "s1"}}),
        (Note(text="look"), {"op": "note", "text": "look"}),
    ],
)
def test_ops_produce_schema_valid_actions(operation: object, wire: dict) -> None:
    actual = operation.to_wire()  # type: ignore[attr-defined]
    assert actual == wire
    jsonschema.Draft202012Validator(ACTION_SCHEMA).validate(actual)


def test_note_rejects_multiple_anchors() -> None:
    with pytest.raises(ValueError, match="one anchor"):
        Note(text="ambiguous", item=1, node="DV1")
