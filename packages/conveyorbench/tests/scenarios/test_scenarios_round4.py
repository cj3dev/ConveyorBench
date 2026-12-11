"""Published-contract mutants from the round-3 re-check; no changed draws."""

import importlib
from copy import deepcopy

import pytest
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generate import _event_key


@pytest.fixture(scope="module")
def draws():
    return {
        family: generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
        for family in ("NOMINAL", "SURGE", "DISRUPT")
    }


@pytest.mark.parametrize(
    "mutation,fragment",
    [
        ("objectives", "objectives must equal"),
        ("horizon", "horizon must be 3600"),
        ("chute", "chute capacity must be 100"),
        ("tier_surge", "tier disagrees"),
        ("tier_disrupt", "tier disagrees"),
        ("booking_late", "booking rule"),
        ("booking_early", "booking rule"),
        ("dest_share_low", "destination share outside"),
        ("dest_share_high", "destination share outside"),
        ("dock_share_low", "dock share outside"),
        ("dock_share_high", "dock share outside"),
        ("maintenance_short", "maintenance duration"),
        ("maintenance_long", "maintenance duration"),
        ("maintenance_lead", "maintenance lead"),
        ("maintenance_tagged", "maintenance target"),
        ("maintenance_idle", "busiest predicted feeds"),
        ("maintenance_window", "window disagrees with departure draw"),
        ("maintenance_distinct", "distinct untagged chute feed"),
        ("truck_offset", "first departure"),
        ("unknown_param", "unexpected parameter"),
        ("key_array", "unexpected parameter"),
        ("param_bool", "parameter express_lanes"),
        ("attempt_negative", "generation_attempt"),
        ("attempt_limit", "generation_attempt"),
        ("attempt_bool", "generation_attempt"),
        ("attempt_string", "generation_attempt"),
        ("attempt_missing", "generation_attempt"),
        ("index", "index disagrees"),
        ("windows_outside_surge", "unexpected parameter"),
    ],
)
def test_recheck_contract_mutants(draws, mutation, fragment):
    family = (
        "SURGE"
        if mutation == "tier_surge"
        else "DISRUPT"
        if mutation.startswith("maintenance") or mutation == "tier_disrupt"
        else "NOMINAL"
    )
    s = deepcopy(draws[family])
    if mutation == "maintenance_distinct":
        s = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=2)
    p = s["provenance"]["params"]
    if mutation == "objectives":
        s["objectives"].update(
            on_time_min_per_mille={"EXPRESS": 0, "STANDARD": 0},
            missort_max_per_mille=1000,
            refused_max_per_mille=1000,
        )
    elif mutation == "horizon":
        s["horizon"] = 7200
    elif mutation == "chute":
        next(n for n in s["layout"]["nodes"] if n["kind"] == "CHUTE")["capacity"] = 201
    elif mutation.startswith("tier"):
        s["provenance"]["tier"] = "T1"
    elif mutation.startswith("booking"):
        event = next(e for e in s["events"] if e["kind"] == "ARRIVAL" and e["due_truck"] == 1)
        event["due_truck"] += 2 if mutation == "booking_late" else -1
    elif "share" in mutation:
        dest = mutation.startswith("dest")
        shares = s["forecast"]["dest_mix_per_mille" if dest else "base_rate_per_dock_per_1000_ticks"]
        names = list(shares)
        total = sum(shares.values())
        if mutation.endswith("high"):
            shares.update(dict.fromkeys(names, 0))
            shares[names[0]] = total
        else:
            shares[names[1]] += shares[names[0]]
            shares[names[0]] = 0
    elif mutation.startswith("maintenance"):
        announce = next(e for e in s["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE")
        group = [e for e in s["events"] if e.get("event") == announce["event"]]
        if mutation in ("maintenance_short", "maintenance_long"):
            duration = 1 if mutation.endswith("short") else 1500
            announce["end"] = announce["start"] + duration
            next(e for e in group if e["kind"] == "LOCKOUT_END")["t"] = announce["end"]
        elif mutation == "maintenance_lead":
            announce["t"] = 0
        elif mutation == "maintenance_window":
            from conveyorbench.scenarios.lint import longest_free_flow_transit

            warning = longest_free_flow_transit(s["layout"], s["destinations"]) + 60
            announce.update(t=1, start=warning + 1, end=warning + 61)
            next(e for e in group if e["kind"] == "LOCKOUT_START")["t"] = announce["start"]
            next(e for e in group if e["kind"] == "LOCKOUT_END")["t"] = announce["end"]
        elif mutation == "maintenance_distinct":
            second = next(
                e
                for e in s["events"]
                if e["kind"] == "ANNOUNCE_MAINTENANCE" and e["event"] != announce["event"]
            )
            for event in group:
                event["segments"] = list(second["segments"])
        else:
            from collections import Counter

            demand = Counter(e["dest"] for e in s["events"] if e["kind"] == "ARRIVAL")
            untagged = {seg["id"] for seg in s["layout"]["segments"] if not seg["tags"]}
            idle = min(
                (n for n in s["layout"]["nodes"] if n["kind"] == "CHUTE" and n["in"] in untagged),
                key=lambda n: (demand[n["dest"]], n["id"]),
            )
            target = "SX1" if mutation.endswith("tagged") else idle["in"]
            for event in group:
                event["segments"] = [target]
    elif mutation == "truck_offset":
        trucks = [t for t in s["trucks"] if t["dest"] == s["destinations"][0]["id"]]
        period = trucks[1]["departs_at"] - trucks[0]["departs_at"]
        for truck in trucks:
            truck["departs_at"] += period
    elif mutation in ("unknown_param", "key_array"):
        p["layout_variant"] = list(DEV_KEY) if mutation == "key_array" else 1
    elif mutation == "param_bool":
        assert p["express_lanes"] == 1
        p["express_lanes"] = True
    elif mutation.startswith("attempt"):
        if mutation.endswith("missing"):
            del p["generation_attempt"]
        else:
            p["generation_attempt"] = {
                "attempt_negative": -1,
                "attempt_limit": 64,
                "attempt_bool": True,
                "attempt_string": "0",
            }[mutation]
    elif mutation == "index":
        s["provenance"]["index"] += 1
    else:
        p["surge_windows"] = []
    s["events"].sort(key=_event_key)
    assert any(fragment in error for error in lint(s))


def test_lint_detects_generator_contract_regression(monkeypatch):
    """Generation's self-lint is disabled, so an invalid draw reaches external lint."""
    module = importlib.import_module("conveyorbench.scenarios.generate")
    monkeypatch.setattr(module, "lint", lambda scenario: [])
    original = module.build_layout

    def mutant(*args, **kwargs):
        built = original(*args, **kwargs)
        next(n for n in built["layout"]["nodes"] if n["kind"] == "CHUTE")["capacity"] = 201
        return built

    monkeypatch.setattr(module, "build_layout", mutant)
    scenario = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    assert any("chute capacity must be 100" in error for error in lint(scenario))
