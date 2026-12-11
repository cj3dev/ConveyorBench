import json
from pathlib import Path

import jsonschema

SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "conveyorbench-0.1.schema.json"


def test_schema_bundle_is_valid_draft_2020_12():
    bundle = json.loads(SCHEMA.read_text())
    jsonschema.Draft202012Validator.check_schema(bundle)
    for entry in ["Scenario", "StaticInfo", "Observation", "Action", "ProtocolMessage", "ReplayRecord", "Result"]:
        assert entry in bundle["$defs"]


def test_keyframe_rr_pointer_is_safe_integer_bounded():
    bundle = json.loads(SCHEMA.read_text())
    rr = jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/KeyframeState/properties/rr", "$defs": bundle["$defs"]}
    )
    assert rr.is_valid({"M0": -1}) and rr.is_valid({"M0": 2**53 - 1})
    assert not rr.is_valid({"M0": 2**53 + 1})
    assert not rr.is_valid({"M0": -2})
