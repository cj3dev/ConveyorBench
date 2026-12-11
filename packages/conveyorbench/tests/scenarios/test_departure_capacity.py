"""Public-key regressions for the optimistic bin/departure matching bound."""

import hashlib
import importlib
from functools import lru_cache

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.feasibility import feasibility_lower_bounds
from hypothesis import given
from hypothesis import strategies as st
from legacy_surge import legacy_surge

CASES = [
    ("dev", "DISRUPT", 9, 105, 85, "163ca50caa7b58bcf1f23a21098d9a32acd7a40f31e2630af96dba4d6992c940"),
    ("dev", "SURGE", 12, 248, 106, "1fe3df6343ed7b2f7a887e8ffcd20e91bf7fb4e3e8626eaae869d041504e7899"),
    ("dev", "SURGE", 21, 137, 110, "d96f598679637ae6af2cf160634da802d57452391ac37fe9480124eacb5ebcb2"),
    ("dev", "SURGE", 22, 179, 91, "265bd79f975ee9143de35f1c7e6fcd04111c56a71b01c5da2f54446ef7648638"),
    ("dev", "SURGE", 26, 123, 108, "4e202e3f9ba5a2130b5c9e333e635cb900853376c4b0748639efba8133a19c32"),
    (
        "hidden-shift",
        "SURGE",
        23,
        236,
        131,
        "4546fca0ac60eacc337eb7431957f97aaab81f0259a96f539bbf30c47b98c9fe",
    ),
]


@pytest.mark.parametrize("split,family,index,minimum,allowed,digest", CASES)
def test_public_infeasibility_certificates(monkeypatch, split, family, index, minimum, allowed, digest):
    # Recreate the original attempt, bypassing only its final feasibility check.
    # Pin its canonical hash so retries cannot silently replace the regression.
    module = importlib.import_module("conveyorbench.scenarios.generate")
    with monkeypatch.context() as patch, legacy_surge():
        # Historical certificates pin pre-redesign draws. Reconstruct original
        # demand and bypass the subsequent guards plus final lint.
        patch.setattr(module, "lint", lambda s: [])
        patch.setattr(module, "GENERATOR_VERSION", "factorybench.scenarios/0.1")
        demand = importlib.import_module("conveyorbench.scenarios.demand")
        disrupt = importlib.import_module("conveyorbench.scenarios.disruptions")
        patch.setattr(demand, "cap_truck_bookings", lambda arrivals, layout: 0)
        patch.setattr(disrupt, "bound_induction_halts", lambda *args: None)
        original = module._generate_once(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")
    assert hashlib.sha256(canonical_json(original)).hexdigest() == digest
    bound = feasibility_lower_bounds(original)
    assert bound["departure_capacity_losses"]["ALL"] == minimum
    assert bound["late_or_lost_total"] >= minimum
    budgets = sum(
        (1000 - original["objectives"]["on_time_min_per_mille"][p]) * n // 1000
        for p, n in bound["eligible"].items()
    )
    assert budgets == allowed < minimum
    if (split, family, index) == ("dev", "SURGE", 12):
        assert bound["late_or_lost"]["STANDARD"] >= 134
    from conveyorbench.scenarios.feasibility import feasibility_errors

    assert any("feasibility: combined" in e for e in feasibility_errors(original))
    replacement = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")
    assert lint(replacement) == []


def _tiny_scenario():
    # Two slots per destination departure, contributed by separate chutes.
    return {
        "horizon": 40,
        "layout": {
            "nodes": [
                {"id": "I", "kind": "INDUCT", "out": "s", "queue_capacity": 100},
                {"id": "C1", "kind": "CHUTE", "dest": "D", "capacity": 1},
                {"id": "C2", "kind": "CHUTE", "dest": "D", "capacity": 1},
            ],
            "segments": [{"id": "s", "from": "I", "to": "C1", "length": 1}],
        },
        "trucks": [{"dest": "D", "index": i, "departs_at": t} for i, t in enumerate((10, 20, 40))],
        "events": [
            {
                "kind": "ARRIVAL",
                "item": i,
                "t": t,
                "due_truck": due,
                "prio": p,
                "dock": "I",
                "dest": "D",
                "hazmat": False,
                "weight": "L",
            }
            for i, (t, due, p) in enumerate(
                [
                    (0, 1, "STANDARD"),  # flexible; EDF must save early slots
                    (0, 0, "EXPRESS"),
                    (0, 0, "STANDARD"),
                    (11, 1, "EXPRESS"),
                    (11, 1, "STANDARD"),
                    (21, 2, "STANDARD"),  # post-horizon booking is ineligible
                ],
                1,
            )
        ],
    }


def test_tight_matching_shares_departures_and_honours_release_due_and_delay():
    s = _tiny_scenario()
    bounds = feasibility_lower_bounds(s)
    assert bounds["departure_capacity_losses"] == {"EXPRESS": 0, "STANDARD": 0, "ALL": 1}
    assert bounds["late_or_lost_total"] == 1
    # Move one arrival beyond the first departure: idle early slots cannot
    # serve it, even if total destination capacity equals eligible demand.
    s["events"][1]["t"] = 11
    assert feasibility_lower_bounds(s)["departure_capacity_losses"]["EXPRESS"] == 1
    # Delaying its booked truck makes that parcel matchable again.
    s["events"].append({"kind": "TRUCK_UPDATE", "t": 9, "dest": "D", "index": 0, "departs_at": 12})
    assert feasibility_lower_bounds(s)["departure_capacity_losses"]["EXPRESS"] == 0
    # Same-tick arrivals are allowed by this zero-transit relaxation.
    s["events"][1]["t"] = 12
    assert feasibility_lower_bounds(s)["departure_capacity_losses"]["EXPRESS"] == 0


def test_matching_cannot_borrow_another_destinations_slots():
    s = _tiny_scenario()
    s["layout"]["nodes"].append({"id": "Other", "kind": "CHUTE", "dest": "X", "capacity": 100})
    s["trucks"].append({"dest": "X", "index": 0, "departs_at": 20})
    assert feasibility_lower_bounds(s)["departure_capacity_losses"]["ALL"] == 1


@given(st.lists(st.tuples(st.integers(0, 25), st.integers(0, 1), st.booleans()), max_size=7))
def test_interval_matching_equals_exhaustive_assignment(parcels):
    s = _tiny_scenario()
    template = s["events"][0]
    s["events"] = [
        template | {"item": i, "t": t, "due_truck": due, "prio": "EXPRESS" if express else "STANDARD"}
        for i, (t, due, express) in enumerate(parcels, 1)
    ][::-1]
    losses = feasibility_lower_bounds(s)["departure_capacity_losses"]
    for prio in ("EXPRESS", "STANDARD", "ALL"):
        population = [e for e in s["events"] if prio == "ALL" or e["prio"] == prio]

        @lru_cache(None)
        def maximum_matching(cursor, capacities, population=population):
            if cursor == len(population):
                return 0
            event = population[cursor]
            best = maximum_matching(cursor + 1, capacities)  # leave unmatched
            for index, tick in enumerate((10, 20)):
                if capacities[index] and event["t"] <= tick and index <= event["due_truck"]:
                    remaining = list(capacities)
                    remaining[index] -= 1
                    best = max(best, 1 + maximum_matching(cursor + 1, tuple(remaining)))
            return best

        assert losses[prio] == len(population) - maximum_matching(0, (2, 2))
