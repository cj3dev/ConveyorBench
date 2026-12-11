"""Generator 0.6: NOMINAL days never book a truck beyond its destination's bins (docs/generator-0.6.md)."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generate import GENERATOR_VERSION, generate
from conveyorbench.scenarios.generated_checks import generated_errors
from conveyorbench.scenarios.lint import lint

ROOT = Path(__file__).resolve().parents[4]
DEV = ROOT / "scenarios" / "dev"
HASHES_0_5 = Path(__file__).with_name("dev-set-0.5.SCENARIO-HASHES.sha256")
THROWAWAY_KEY = hashlib.sha256(b"test_generator_06 throwaway key, not an exam key").digest()


def worst_booking(scenario):
    """Largest number of parcels booked on one truck, divided by its destination's bin capacity."""
    bins = Counter()
    for node in scenario["layout"]["nodes"]:
        if node["kind"] == "CHUTE":
            bins[node["dest"]] += node["capacity"]
    booked = Counter((e["dest"], e["due_truck"]) for e in scenario["events"] if e["kind"] == "ARRIVAL")
    return max(count / bins[dest] for (dest, _), count in booked.items())


def as_version(version, family, index, **kw):
    import importlib

    module = importlib.import_module("conveyorbench.scenarios.generate")
    current = module.GENERATOR_VERSION
    module.GENERATOR_VERSION = version
    try:
        return generate(family, **kw, index=index)
    finally:
        module.GENERATOR_VERSION = current


def test_the_generator_identity_is_0_6():
    assert GENERATOR_VERSION == "conveyorbench.scenarios/0.6"


@pytest.mark.parametrize("split", ["dev", "hidden-id", "hidden-shift"])
def test_no_normal_day_books_a_truck_beyond_its_bins(split):
    key = DEV_KEY if split == "dev" else THROWAWAY_KEY
    for index in range(12):
        scenario = generate("NOMINAL", key=key, key_id="t", index=index, split=split)
        assert worst_booking(scenario) <= 1, (split, index)
        assert generated_errors(scenario) == [] and lint(scenario) == []


def test_the_rule_bites_on_days_that_0_5_overbooked_and_changes_nothing_else():
    kw = {"key": THROWAWAY_KEY, "key_id": "t", "split": "hidden-id"}
    changed = 0
    for index in range(30):
        old = as_version("conveyorbench.scenarios/0.5", "NOMINAL", index, **kw)
        new = generate("NOMINAL", index=index, **kw)
        if old["provenance"]["params"]["generation_attempt"] != new["provenance"]["params"]["generation_attempt"]:
            # 0.5 rejected an overbooked first candidate that 0.6 caps and accepts: a different, legal draw.
            assert new["provenance"]["params"]["generation_attempt"] < old["provenance"]["params"]["generation_attempt"]
            assert worst_booking(new) <= 1
            changed += 1
            continue
        if worst_booking(old) <= 1:
            old["provenance"]["generator"] = new["provenance"]["generator"]
            assert canonical_json(old) == canonical_json(new), index
            continue
        changed += 1
        assert worst_booking(new) <= 1
        # Only bookings move: same parcels, same times, docks and destinations, never an earlier truck.
        a = [e for e in old["events"] if e["kind"] == "ARRIVAL"]
        b = [e for e in new["events"] if e["kind"] == "ARRIVAL"]
        assert [(e["t"], e["dock"], e["dest"]) for e in a] == [(e["t"], e["dock"], e["dest"]) for e in b]
        assert all(y["due_truck"] >= x["due_truck"] for x, y in zip(a, b))
    assert changed > 0, "the sample must contain days the rule changes"


@pytest.mark.parametrize("family", ["SURGE", "DISRUPT"])
def test_surge_and_disrupt_days_are_unchanged(family):
    kw = {"key": THROWAWAY_KEY, "key_id": "t", "split": "hidden-id"}
    for index in range(6):
        old = as_version("conveyorbench.scenarios/0.5", family, index, **kw)
        new = generate(family, index=index, **kw)
        old["provenance"]["generator"] = new["provenance"]["generator"]
        assert canonical_json(old) == canonical_json(new), (family, index)


def test_the_checks_refuse_an_overbooked_0_6_normal_day_and_accept_it_as_0_5():
    kw = {"key": THROWAWAY_KEY, "key_id": "t", "split": "hidden-id"}
    index = next(i for i in range(60) if worst_booking(as_version("conveyorbench.scenarios/0.5", "NOMINAL", i, **kw)) > 1)
    old = as_version("conveyorbench.scenarios/0.5", "NOMINAL", index, **kw)
    assert generated_errors(old) == []
    old["provenance"]["generator"] = "conveyorbench.scenarios/0.6"
    assert "generated per-truck booking capacity exceeded" in generated_errors(old)


def test_practice_days_within_their_bins_are_the_same_days():
    """Each practice day whose 0.5 form kept every truck within its bins is byte-for-byte its 0.5 form apart from
    the generator label; the others are the only ones that changed."""
    as_0_5 = dict(line.split("  ") for line in HASHES_0_5.read_text(encoding="ascii").splitlines())
    files = sorted(DEV.glob("dev-*.json"))
    assert len(files) == 24
    changed = []
    for path in files:
        scenario = json.loads(path.read_bytes())
        assert scenario["provenance"]["generator"] == "conveyorbench.scenarios/0.6"
        family, index = scenario["provenance"]["family"], scenario["provenance"]["index"]
        old = as_version("conveyorbench.scenarios/0.5", family, index, key=DEV_KEY, key_id=DEV_KEY_ID)
        assert hashlib.sha256(canonical_json(old)).hexdigest() == as_0_5[scenario["id"]]
        relabelled = dict(scenario, provenance=dict(scenario["provenance"], generator="conveyorbench.scenarios/0.5"))
        if hashlib.sha256(canonical_json(relabelled)).hexdigest() != as_0_5[scenario["id"]]:
            changed.append(scenario["id"])
            assert family == "NOMINAL" and worst_booking(old) > 1
        assert worst_booking(scenario) <= 1 or family == "SURGE"
    print("changed practice days:", changed)
