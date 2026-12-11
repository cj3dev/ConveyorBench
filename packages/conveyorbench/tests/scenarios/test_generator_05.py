"""Generator 0.5: maintenance ids follow announcement order, and the key policy (docs/generator-0.5.md).

Audit finding F2: up to 0.4 a maintenance event was numbered by the rank of its feed's predicted load. The id
is sent to the controller with the announcement, so a first announcement named `Maint2` revealed a second,
later window on a busier feed before it was announced (9 of 23 two-window days for public indices 9..39).

Audit finding IN-07: `generate` took any key for any split, including the public practice key for an exam split.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.disruptions import number_maintenance_by_announcement
from conveyorbench.scenarios.generate import (
    GENERATOR_VERSION,
    PUBLIC_PRACTICE_KEY,
    _generate_once,
    generate,
)
from conveyorbench.scenarios.generated_checks import generated_errors
from conveyorbench.scenarios.lint import lint

ROOT = Path(__file__).resolve().parents[4]
DEV = ROOT / "scenarios" / "dev"
# A throwaway key for hidden-style splits in tests: 32 bytes, fixed so failures reproduce, used nowhere else.
THROWAWAY_KEY = hashlib.sha256(b"test_generator_05 throwaway key, not an exam key").digest()


def test_0_5_is_a_supported_generator_version():
    # Current since 2026-11-23: 0.6 (test_generator_06.py). 0.5 days stay valid under their contract.
    assert GENERATOR_VERSION in {"conveyorbench.scenarios/0.5", "conveyorbench.scenarios/0.6"}


def test_the_public_practice_key_bytes_are_unchanged():
    assert DEV_KEY == PUBLIC_PRACTICE_KEY == b"factorybench-public-dev-key-2026.1"
    assert DEV_KEY_ID == "dev-2026-1"


# ------------------------------------------------------------------ F2: ids in announcement order


def _announcements(scenario: dict) -> list[dict]:
    found = [e for e in scenario["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE"]
    return sorted(found, key=lambda e: (e["t"], e["start"], e["end"], e["segments"]))


def _days():
    for index in range(9, 33):
        yield "dev", index, DEV_KEY, DEV_KEY_ID
    for index in range(14):
        yield "hidden-shift", index, THROWAWAY_KEY, "throwaway-test"
    for index in range(10):
        yield "hidden-id", index, THROWAWAY_KEY, "throwaway-test"


def test_the_first_announced_maintenance_event_always_has_the_lowest_number():
    two_windows = 0
    busier_feed_announced_second = 0
    for split, index, key, key_id in _days():
        scenario = generate("DISRUPT", key=key, key_id=key_id, index=index, split=split)
        ordered = _announcements(scenario)
        where = f"{split} DISRUPT {index}"
        assert [e["event"] for e in ordered] == [f"Maint{n}" for n in range(1, len(ordered) + 1)], where
        assert scenario["provenance"]["params"]["maintenance"] == len(ordered), where
        for event in scenario["events"]:  # the three records of one window still share its id
            if event["kind"] in ("LOCKOUT_START", "LOCKOUT_END"):
                partner = next(a for a in ordered if a["event"] == event["event"])
                assert event["segments"] == partner["segments"], where
                assert event["t"] == (partner["start"] if event["kind"] == "LOCKOUT_START" else partner["end"])
        if len(ordered) == 2:
            two_windows += 1
            assert ordered[0]["t"] <= ordered[1]["t"]
            busier_feed_announced_second += _feed_arrivals(scenario, ordered[1]) > _feed_arrivals(scenario, ordered[0])
        assert lint(scenario) == [], where
    # The sample must contain what the rule is about: two-window days, and among them days where the
    # busier feed is serviced second (those are the days on which 0.4 announced `Maint2` first).
    assert two_windows >= 20
    assert busier_feed_announced_second >= 5


def _feed_arrivals(scenario: dict, announcement: dict) -> int:
    """Parcels of the destination served by the maintained chute feed: a public proxy for 'busier feed'."""
    (segment,) = announcement["segments"]
    chute = next(s["to"] for s in scenario["layout"]["segments"] if s["id"] == segment)
    dest = next(n["dest"] for n in scenario["layout"]["nodes"] if n["id"] == chute)
    return sum(e["kind"] == "ARRIVAL" and e["dest"] == dest for e in scenario["events"])


def test_renumbering_is_a_pure_relabelling():
    def window(event, segment, announced, start, end):
        return [
            {"t": announced, "kind": "ANNOUNCE_MAINTENANCE", "event": event, "segments": [segment],
             "start": start, "end": end},
            {"t": start, "kind": "LOCKOUT_START", "event": event, "segments": [segment]},
            {"t": end, "kind": "LOCKOUT_END", "event": event, "segments": [segment]},
        ]

    fault = [{"t": 5, "kind": "SEGMENT_FAULT_START", "event": "Fault1", "seg": "SMain0"},
             {"t": 90, "kind": "SEGMENT_FAULT_END", "event": "Fault1", "seg": "SMain0"}]
    # By load rank: Maint1 is announced last, Maint3 first; Maint2 and Maint3 tie on the announcement tick.
    events = window("Maint1", "SC09", 900, 1500, 1700) + fault + window("Maint2", "SC02", 300, 800, 990)
    events += window("Maint3", "SC05", 300, 700, 950)
    before = json.loads(json.dumps(events))
    number_maintenance_by_announcement(events)
    by_segment = {e["segments"][0]: e["event"] for e in events if "segments" in e}
    assert by_segment == {"SC05": "Maint1", "SC02": "Maint2", "SC09": "Maint3"}
    assert [e["event"] for e in events if e["kind"].startswith("SEGMENT_FAULT")] == ["Fault1", "Fault1"]
    for old, new in zip(before, events, strict=True):  # nothing but the id moved, and nothing was reordered
        assert {k: v for k, v in old.items() if k != "event"} == {k: v for k, v in new.items() if k != "event"}
    again = json.loads(json.dumps(events))
    number_maintenance_by_announcement(again)
    assert again == events


def test_the_generated_checks_refuse_load_rank_ids_under_0_5_and_accept_them_under_0_4():
    scenario = None
    for index in range(9, 40):
        candidate = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
        if len(_announcements(candidate)) == 2:
            scenario = candidate
            break
    assert scenario is not None
    assert generated_errors(scenario) == []
    swap = {"Maint1": "Maint2", "Maint2": "Maint1"}
    for event in scenario["events"]:
        if event.get("event") in swap:
            event["event"] = swap[event["event"]]
    assert "generated maintenance ids must be Maint1..MaintN in announcement order" in generated_errors(scenario)
    scenario["provenance"]["generator"] = "factorybench.scenarios/0.4"  # a 0.4 scenario may be numbered that way
    assert generated_errors(scenario) == []


# ------------------------------------------------------------------ the 24 practice days are the same days

HASHES_0_4 = Path(__file__).with_name("dev-set-0.4.SCENARIO-HASHES.sha256")
HASHES_0_5 = Path(__file__).with_name("dev-set-0.5.SCENARIO-HASHES.sha256")  # scenarios/dev as of 0.5


def generate_as(version, family, index):
    """A practice day as generator `version` made it (the version only switches the booking rule)."""
    import importlib

    module = importlib.import_module("conveyorbench.scenarios.generate")
    current = module.GENERATOR_VERSION
    module.GENERATOR_VERSION = version
    try:
        return generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
    finally:
        module.GENERATOR_VERSION = current


def test_the_practice_days_equal_their_0_4_form_except_for_the_generator_label():
    """Each committed practice day, with only `provenance.generator` set back to 0.4, has exactly the canonical
    hash it had under generator 0.4 (the hash list as of commit 19302f2). Maintenance ids need no normalising
    here: in these 24 days the 0.4 load rank happened to agree with the announcement order."""
    old = dict(line.split("  ") for line in HASHES_0_4.read_text(encoding="ascii").splitlines())
    as_0_5 = dict(line.split("  ") for line in HASHES_0_5.read_text(encoding="ascii").splitlines())
    assert len(old) == len(as_0_5) == 24
    seen = set()
    for family in ("NOMINAL", "SURGE", "DISRUPT"):
        for index in range(1, 9):
            scenario = generate_as("conveyorbench.scenarios/0.5", family, index)
            assert hashlib.sha256(canonical_json(scenario)).hexdigest() == as_0_5[scenario["id"]], scenario["id"]
            scenario["provenance"]["generator"] = "factorybench.scenarios/0.4"
            assert hashlib.sha256(canonical_json(scenario)).hexdigest() == old[scenario["id"]], scenario["id"]
            seen.add(scenario["id"])
    assert seen == set(old)


# ------------------------------------------------------------------ IN-07: key policy


@pytest.mark.parametrize("split", ["hidden-id", "hidden-shift"])
def test_the_public_practice_key_is_refused_for_hidden_splits(split):
    with pytest.raises(ValueError, match="public practice key must not generate"):
        generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split=split)
    with pytest.raises(ValueError, match="public practice key must not generate"):
        _generate_once("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split=split)


@pytest.mark.parametrize("split", ["hidden-id", "hidden-shift"])
@pytest.mark.parametrize("length", [16, 31])
def test_a_key_under_32_bytes_is_refused_for_hidden_splits(split, length):
    with pytest.raises(ValueError, match="at least 32 bytes"):
        generate("NOMINAL", key=THROWAWAY_KEY[:length], key_id="k", index=1, split=split)


def test_a_32_byte_key_generates_a_hidden_split_and_a_16_byte_key_still_generates_dev():
    assert generate("NOMINAL", key=THROWAWAY_KEY, key_id="k", index=1, split="hidden-id")["id"] == (
        "S-hidden-id-nominal-001")
    assert generate("NOMINAL", key=THROWAWAY_KEY[:16], key_id="k", index=1)["id"] == "S-dev-nominal-001"


def test_public_shift_practice_is_an_explicit_statement_by_the_caller():
    day = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split="hidden-shift", public_practice=True)
    assert day["id"] == "S-hidden-shift-nominal-001"
    assert day["provenance"]["key_id"] == DEV_KEY_ID  # recognisable as public, never an exam day


def test_public_practice_cannot_be_claimed_for_anything_else():
    with pytest.raises(ValueError, match="public_practice is only for"):
        generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split="hidden-id", public_practice=True)
    with pytest.raises(ValueError, match="public_practice is only for"):
        generate("NOMINAL", key=THROWAWAY_KEY, key_id="k", index=1, split="hidden-shift", public_practice=True)
    with pytest.raises(ValueError, match="public_practice is only for"):
        generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split="dev", public_practice=True)
