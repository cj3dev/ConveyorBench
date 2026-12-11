"""Confirmation-review mutants for the newly published generated draw rules."""

import json
from copy import deepcopy
from itertools import pairwise
from pathlib import Path

import pytest
from conveyorbench.scenarios import lint
from conveyorbench.scenarios.generate import _event_key

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def draws():
    return {
        (family, index): json.loads(
            (ROOT / f"scenarios/dev/dev-{family.lower()}-{index:03d}.json").read_text()
        )
        for family, index in (("DISRUPT", 1), ("DISRUPT", 2), ("DISRUPT", 4), ("NOMINAL", 1))
    }


CASES = [
    ("segment_SMain4", "segment-fault target must be SMain0, SMain1 or SMain2"),
    ("segment_SIn1", "segment-fault target must be SMain0, SMain1 or SMain2"),
    ("segment_SLoop", "segment-fault target must be SMain0, SMain1 or SMain2"),
    ("stuck_2", "at most one stuck fault per diverter"),
    ("stuck_4", "at most one stuck fault per diverter"),
    ("block_outside_window", "chute blocks must exclude maintained feeds for the whole episode"),
    ("block_inside_window", "chute blocks must exclude maintained feeds for the whole episode"),
    ("truck_after_horizon", "truck updates require an initial departure within the horizon"),
    ("duplicate_dock_tick", "at most one arrival per dock per tick"),
    ("item_dock_order", "arrival item ids must follow tick then dock order"),
]


@pytest.mark.parametrize("mutation,fragment", CASES)
def test_published_rule_mutants(draws, mutation, fragment):
    family = "NOMINAL" if mutation in {"duplicate_dock_tick", "item_dock_order"} else "DISRUPT"
    index = int(mutation[-1]) if mutation.startswith("stuck_") else 1
    s = deepcopy(draws[family, index])
    assert lint(s) == []
    if mutation.startswith("segment_"):
        for event in s["events"]:
            if event["kind"].startswith("SEGMENT_FAULT_"):
                event["seg"] = mutation.removeprefix("segment_")
    elif mutation.startswith("stuck_"):
        starts = [e for e in s["events"] if e["kind"] == "DIVERTER_STUCK_START"]
        first, second = starts
        for event in s["events"]:
            if event.get("event") == second["event"]:
                event["node"] = first["node"]
                if "exit" in event:
                    event["exit"] = first["exit"]
    elif mutation.startswith("block_"):
        announce = next(e for e in s["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE")
        chute = next(n for n in s["layout"]["nodes"] if n.get("in") in announce["segments"])
        for event in s["events"]:
            if event["kind"].startswith("CHUTE_BLOCK_"):
                event["chute"] = chute["id"]
                if mutation == "block_inside_window":
                    event["t"] = announce["start"] + (120 if event["kind"].endswith("END") else 0)
    elif mutation == "truck_after_horizon":
        truck = next(t for t in s["trucks"] if t["departs_at"] >= s["horizon"])
        update = next(e for e in s["events"] if e["kind"] == "TRUCK_UPDATE")
        update.update(dest=truck["dest"], index=truck["index"], departs_at=truck["departs_at"] + 1)
    else:
        arrivals = [e for e in s["events"] if e["kind"] == "ARRIVAL"]
        first, second = next(
            (a, b) for a, b in pairwise(arrivals) if a["t"] == b["t"] and a["dock"] != b["dock"]
        )
        if mutation == "duplicate_dock_tick":
            second["dock"] = first["dock"]
        else:
            first["item"], second["item"] = second["item"], first["item"]
    s["events"].sort(key=_event_key)
    assert any(fragment in error for error in lint(s))
