"""Schema string patterns must mean the same in Python as in the JSON Schema (audit finding IN-08).

The schema's patterns are written `^...$`. In ECMAScript, and so in the viewer and in any JSON Schema
validator, `$` matches only at the very end. In Python `$` also matches before a final newline, so an id,
key label or zone name ending in "\\n" passed the Python checks and failed everywhere else.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from conveyorbench.cli import reading
from conveyorbench.scenarios.validation import validate_scenario

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def scenario() -> dict:
    return json.loads((ROOT / "scenarios" / "dev" / "dev-nominal-001.json").read_text(encoding="utf-8"))


def test_the_unmodified_scenario_is_valid(scenario):
    assert validate_scenario(scenario) == []


def _id(s):
    s["id"] += "\n"


def _key_id(s):
    s["provenance"]["key_id"] += "\n"


def _zone_name(s):
    s["layout"]["zones"][0]["name"] += "\n"


def _node_id(s):
    s["layout"]["nodes"][0]["id"] += "\n"


def _event_dest(s):
    next(e for e in s["events"] if e["kind"] == "ARRIVAL")["dest"] += "\n"


@pytest.mark.parametrize("mutate", [_id, _key_id, _zone_name, _node_id, _event_dest],
                         ids=lambda f: f.__name__.lstrip("_"))
def test_a_trailing_newline_is_refused_by_the_scenario_check(scenario, mutate):
    changed = copy.deepcopy(scenario)
    mutate(changed)
    assert validate_scenario(changed), "a string ending in a newline matched a ^...$ schema pattern"


@pytest.mark.parametrize("name", ["Id", "Sha256", "PrintableText"])
@pytest.mark.parametrize("tail", ["\n", "\r\n", "\n\n", " \n"])
def test_a_trailing_newline_is_refused_by_the_replay_reader(name, tail):
    good = {"Id": "S-dev-nominal-001", "Sha256": "ab" * 32, "PrintableText": "Sort floor"}[name]
    rule = {"$ref": f"#/$defs/{name}"}
    assert reading._matches(good, rule)
    assert not reading._matches(good + tail, rule)


def test_every_schema_pattern_is_fully_anchored_in_python():
    """Guard for patterns added later: each one, as the two Python checkers apply it, must refuse value + LF
    whenever it accepts value."""
    schema = json.loads((ROOT / "schemas" / "conveyorbench-0.1.schema.json").read_text(encoding="utf-8"))
    patterns = sorted(set(re.findall(r'"pattern": "((?:[^"\\]|\\.)*)"', json.dumps(schema))))
    assert len(patterns) >= 9
    samples = ["a", "A1", "ab" * 32, "ab" * 20, "ab" * 8, "sha256:" + "ab" * 32, "hello world", "x_y", ""]
    for raw in patterns:
        pattern = json.loads(f'"{raw}"')
        accepted = [s for s in samples if re.fullmatch(pattern.removeprefix("^").removesuffix("$"), s)]
        assert accepted, f"no sample matches {pattern!r}; extend the samples"
        for sample in accepted:
            rule = {"type": "string", "pattern": pattern}
            assert reading._matches(sample, rule)
            assert not reading._matches(sample + "\n", rule), pattern
            from conveyorbench.scenarios import validation

            assert validation._check(sample, rule, "$") == []
            assert validation._check(sample + "\n", rule, "$"), pattern
