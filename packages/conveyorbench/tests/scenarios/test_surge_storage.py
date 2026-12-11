"""Round-three SURGE: physical inventory and FIFO slack, using public draws only."""

import hashlib
import importlib
from unittest.mock import patch

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.surge import surge_errors
from legacy_surge import legacy_surge

CASES = [("dev", i) for i in (4, 12, 15, 21, 22, 24, 26)] + [("hidden-shift", 19), ("hidden-shift", 23)]

OLD_HASHES = [
    "7c15979aaef9889b39fefa68181c37b9315a154767f572e42d39c7c28205fe2f",
    "8c9db53e3583983d04a6afed1ad28e4079faa8052a13f731cd28f913307882f2",
    "2288191a072b6557fe16ff2cc25ab97f3fa1e590f11247790addfde6e2df0768",
    "45302b0956c22dca6efd7ea96c9beaffbe303947e32c6914b8ab7c5f737371e0",
    "88352dfe0d3bc6ec6ca9c382e5da5718d2d977ead3db6587cb01c2ca3e3c8cc6",
    "e1d2e3ce76a6546a32f51cd71ca39774efc84a0a147bb9d6680044e0c39ab1a5",
    "39f39b7ab7dfd05a603de7e3c5b7eb22521be2e03aa7853d76e2fb42c838345c",
    "fc3745466befcd654cf61a46a0acc19203ca6d889ca88cc03b762ebafd6612b7",
    "d34031a7753eeae8b203269f1b78a9aea5c6a05ad9396e5a1318ea0b90562cfb",
]


def old_draw(split, index):
    """Recreate round-one demand and booking cap, preserving its pinned hashes."""
    module = importlib.import_module("conveyorbench.scenarios.generate")
    demand = importlib.import_module("conveyorbench.scenarios.demand")
    build = demand.build_arrivals

    def capped(*args, **kwargs):
        arrivals, forecast = build(*args, **kwargs)
        demand.cap_truck_bookings(arrivals, kwargs["layout"])
        return arrivals, forecast

    with (
        legacy_surge(),
        patch.object(module, "lint", lambda s: []),
        patch.object(module, "GENERATOR_VERSION", "factorybench.scenarios/0.1"),
        patch.object(module, "build_arrivals", capped),
    ):
        return module._generate_once("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")


@pytest.mark.parametrize("split,index", CASES)
def test_old_failures_violate_public_surge_guards(split, index):
    old = old_draw(split, index)
    assert hashlib.sha256(canonical_json(old)).hexdigest() == OLD_HASHES[CASES.index((split, index))]
    errors = surge_errors(old)
    assert any("SURGE FIFO slack" in e or "SURGE return storage" in e for e in errors)
    if (split, index) == ("hidden-shift", 19):
        assert any("SURGE FIFO slack" in e for e in errors)
    else:
        assert any("SURGE return storage" in e for e in errors)
    new = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split, public_practice=split != "dev")
    assert new != old
    assert lint(new) == []


def test_storage_cut_includes_arrivals_before_same_tick_departure():
    from conveyorbench.scenarios.feasibility import _storage_bound

    nodes = {"C": {"kind": "CHUTE", "dest": "D", "capacity": 1}}
    events = [{"t": 2, "dest": "D"}, {"t": 2, "dest": "D"}]
    bounds = _storage_bound(nodes, {}, events, {("D", 0): 2}, 4)
    assert bounds["storage_peak"] == bounds["storage_losses"] == 1


def micro():
    from test_hard_families import tiny

    s = tiny()
    s["provenance"] = {"family": "SURGE"}
    for seg in s["layout"]["segments"]:
        seg["tags"] = []
    # Isolate the pooled guards from the per-dock merge guard's queue cap.
    s["layout"]["nodes"][0]["queue_capacity"] = 10_000
    return s


def test_return_buffer_boundary_and_class_restrictions():
    from conveyorbench.scenarios.surge import surge_errors, surge_pressure
    from test_hard_families import arrival

    s = micro()
    s["events"] = [arrival(i) for i in range(1, 4)]
    assert surge_pressure(s)["storage_peak"] == surge_pressure(s)["return_capacity"] == 2
    assert surge_errors(s) == []
    s["events"].append(arrival(4))
    assert surge_errors(s) == ["generated SURGE return storage guard exceeded"]
    s["events"].pop()
    s["layout"]["segments"][-1]["tags"] = ["light_duty"]
    assert surge_pressure(s)["return_capacity"] == 0
    assert surge_errors(s) == ["generated SURGE return storage guard exceeded"]


def test_fifo_uses_actual_booking_slack_and_exact_class_loss_budget():
    from conveyorbench.scenarios.surge import surge_errors, surge_pressure
    from test_hard_families import arrival

    s = micro()
    s["layout"]["nodes"][-1]["capacity"] = 200
    s["events"] = [arrival(i) for i in range(1, 101)]
    s["trucks"][0]["departs_at"] = 100
    # Services 1..100 plus two suffix ticks: exactly two EXPRESS misses.
    assert surge_pressure(s)["fifo_late"] == {"EXPRESS": 2}
    assert surge_errors(s) == []
    s["trucks"][0]["departs_at"] = 99
    # With one dock, the per-dock longest-queue merge is the pooled FIFO.
    assert surge_errors(s) == [
        "generated SURGE FIFO slack guard exceeded",
        "generated SURGE merge deadline guard exceeded",
    ]
    # A 130-tick ideal wait is legal when truck rounding supplies enough slack.
    s["events"] = [arrival(i) for i in range(1, 132)]
    s["trucks"][0]["departs_at"] = 300
    assert surge_pressure(s)["fifo_wait"] == 130
    assert surge_errors(s) == []


@pytest.mark.parametrize("split,index", CASES)
def test_old_failures_are_not_claimed_impossible(split, index):
    from conveyorbench.scenarios.feasibility import feasibility_errors

    assert feasibility_errors(old_draw(split, index)) == []


def test_storage_guard_spends_exact_dump_allowance_but_no_refusal_allowance():
    from conveyorbench.scenarios.surge import surge_errors, surge_pressure
    from test_hard_families import arrival

    s = micro()
    s["layout"]["nodes"].append({"id": "Other", "kind": "CHUTE", "dest": "X", "capacity": 1000})
    s["trucks"].append({"dest": "X", "index": 0, "departs_at": 450})
    s["events"] = [arrival(i) for i in range(1, 5)] + [arrival(i, 1) | {"dest": "X"} for i in range(5, 201)]
    # All 200 arrivals count, including post-horizon bookings: one allowed dump.
    pressure = surge_pressure(s)
    assert pressure["storage_peak"] == 3
    assert pressure["return_capacity"] == 2
    assert pressure["dump_allowance"] == 1
    assert surge_errors(s) == []
    s["events"][-1]["dest"] = "D"
    assert surge_errors(s) == ["generated SURGE return storage guard exceeded"]
    s["objectives"]["refused_max_per_mille"] = 1000
    assert surge_errors(s) == ["generated SURGE return storage guard exceeded"]
