"""Regression cases from the independent scenario review."""

import base64
from copy import deepcopy
from math import ceil, floor

import pytest
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generate import _event_key


@pytest.fixture(scope="module")
def clean():
    return generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=4, params={"maintenance": 1})


def errors(scenario):
    scenario["events"].sort(key=_event_key)
    return "; ".join(lint(scenario))


@pytest.mark.parametrize(
    "mutation", ["missing_announce", "missing_start", "missing_end", "time", "segments", "duplicate"]
)
def test_h1_lockouts_must_exactly_match_announcement(clean, mutation):
    s = deepcopy(clean)
    a = next(e for e in s["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE")
    start = next(e for e in s["events"] if e["kind"] == "LOCKOUT_START")
    end = next(e for e in s["events"] if e["kind"] == "LOCKOUT_END")
    if mutation.startswith("missing"):
        s["events"].remove({"missing_announce": a, "missing_start": start, "missing_end": end}[mutation])
    elif mutation == "time":
        start["t"] += 1
    elif mutation == "segments":
        start["segments"] = ["SMain0"]
    else:
        s["events"].append(deepcopy(a))
    assert "lockout" in errors(s).lower()


def test_h2_unterminated_block_interferes_with_maintenance(clean):
    s = deepcopy(clean)
    a = next(e for e in s["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE")
    chute = next(seg["to"] for seg in s["layout"]["segments"] if seg["id"] == a["segments"][0])
    s["events"].append({"t": 0, "kind": "CHUTE_BLOCK_START", "event": "Unfinished", "chute": chute})
    assert "maintenance interference" in errors(s)


@pytest.mark.parametrize("mutation", ["orphan", "duplicate", "target"])
def test_h2_event_pair_identity(clean, mutation):
    s = deepcopy(clean)
    start = {"t": 1, "kind": "SEGMENT_FAULT_START", "event": "UniqueFault", "seg": "SMain0"}
    end = {"t": 10, "kind": "SEGMENT_FAULT_END", "event": "UniqueFault", "seg": "SMain0"}
    s["events"] += [end] if mutation == "orphan" else [start, end]
    if mutation == "duplicate":
        s["events"].append(deepcopy(start))
    if mutation == "target":
        end["seg"] = "SMain1"
    assert "event" in errors(s).lower()


def test_h3_nominal_rate_is_relative_to_sorter_not_dock_count():
    for docks in (2, 3):
        s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=2, params={"docks": docks})
        rate = sum(s["forecast"]["base_rate_per_dock_per_1000_ticks"].values())
        assert 550 <= rate <= 750


def test_h4_infeasible_burst_rejected(clean):
    s = deepcopy(clean)
    s["provenance"].update(generator="golden", split="golden")
    # 3 arrivals/tick for 600 ticks, even pooled queues cannot absorb this.
    template = next(e for e in s["events"] if e["kind"] == "ARRIVAL")
    docks = [n["id"] for n in s["layout"]["nodes"] if n["kind"] == "INDUCT"]
    s["events"] = [dict(template, t=t, dock=d, item=1) for t in range(600) for d in docks]
    for i, e in enumerate(s["events"], 1):
        e["item"] = i
        e["prio"] = "EXPRESS" if i % 2 else "STANDARD"
        e["due_truck"] = next(
            t["index"] for t in s["trucks"] if t["dest"] == e["dest"] and 1000 < t["departs_at"] < 3500
        )
    assert "feasibility" in errors(s)


def test_m6_tier_uses_real_peak_load(monkeypatch):
    s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=2, params={"docks": 2, "base_rate": 750})
    assert s["provenance"]["tier"] == "T3"
    # These controls can fail if tiers become constant or ignore concurrency.
    for rate, tier in ((550, "T1"), (650, "T2"), (750, "T3")):
        s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=2, params={"base_rate": rate})
        assert s["provenance"]["tier"] == tier
    # Inject known nonhalting overlaps so the concurrency control is independent
    # of the keyed duration/placement algorithm and the sampled fault targets.
    import importlib

    module = importlib.import_module("conveyorbench.scenarios.generate")
    original = module.build_disruptions

    def overlapping(*args, **kwargs):
        events = [e for e in original(*args, **kwargs) if e["kind"] == "TRUCK_UPDATE"]
        chute = next(n["id"] for n in kwargs["layout"]["nodes"] if n["kind"] == "CHUTE")
        for i in range(3):
            events.extend(
                [
                    {"kind": "CHUTE_BLOCK_START", "event": f"TierFault{i}", "chute": chute, "t": 500 + i},
                    {"kind": "CHUTE_BLOCK_END", "event": f"TierFault{i}", "chute": chute, "t": 620 + i},
                ]
            )
        return events

    monkeypatch.setattr(module, "build_disruptions", overlapping)
    s = generate(
        "DISRUPT",
        key=DEV_KEY,
        key_id=DEV_KEY_ID,
        index=2,
        split="hidden-shift",
        public_practice=True,  # a public shift-column practice day
        params={"base_rate": 550, "faults": 3, "maintenance": 0},
    )
    from conveyorbench.scenarios.generate import _max_concurrent

    assert _max_concurrent(s["events"]) >= 3
    assert s["provenance"]["tier"] == "T3"


@pytest.mark.parametrize("encoding", ["raw", "hex", "hex_upper", "base64", "escaped"])
def test_m7_key_material_values_are_rejected(monkeypatch, encoding):
    import importlib

    module = importlib.import_module("conveyorbench.scenarios.generate")
    original = module.build_layout
    key = (
        b'confidential-"quote"-key-01234567'
        if encoding == "escaped"
        else b"confidential-key-material-01234567"
    )
    value = {
        "raw": key.decode(),
        "hex": key.hex(),
        "hex_upper": key.hex().upper(),
        "escaped": key.decode(),
        "base64": base64.b64encode(key).decode(),
    }[encoding]

    def injected(*args, **kwargs):
        built = original(*args, **kwargs)
        built["layout"]["zones"][0]["name"] = value
        return built

    monkeypatch.setattr(module, "build_layout", injected)
    with pytest.raises(ValueError, match="key material"):
        module.generate("NOMINAL", key=key, key_id="test-key", index=1)


def test_m7_key_id_exception_is_narrow(clean):
    s = deepcopy(clean)
    s["provenance"]["params"]["key_id"] = "leak"
    assert "key material" in errors(s)


def test_m8_two_chute_share_and_no_destination_skew():
    for index in range(10):
        s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
        n = len(s["destinations"])
        assert ceil(n * 0.2) <= sum(len(d["chutes"]) == 2 for d in s["destinations"]) <= floor(n * 0.3)
    s = generate(
        "DISRUPT",
        key=DEV_KEY,
        key_id=DEV_KEY_ID,
        index=1,
        split="hidden-shift",
        public_practice=True,  # a public shift-column practice day
        params={"destinations": 8, "diverters": 16},
    )
    assert len(s["destinations"]) == 8
    assert lint(s) == []


def test_m9_disruption_draws_are_not_fixed_by_index():
    from conveyorbench.rng import KeyedRng
    from conveyorbench.scenarios.disruptions import build_disruptions

    s = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=4, params={"faults": 1, "maintenance": 1})
    schedules = [
        dict(
            s,
            events=build_disruptions(
                KeyedRng(DEV_KEY, f"review-{i}"),
                family="DISRUPT",
                horizon=s["horizon"],
                layout=s["layout"],
                destinations=s["destinations"],
                trucks=s["trucks"],
                params=s["provenance"]["params"],
            ),
        )
        for i in range(80)
    ]
    first = [
        next(e for e in s["events"] if e["kind"].endswith("_START") and e["kind"] != "LOCKOUT_START")
        for s in schedules
    ]
    assert len({e["kind"] for e in first}) == 3
    assert min(e["t"] for e in first) < 300
    assert max(e["t"] for e in first) > 2400
    assert (
        len({next(e["t"] for e in s["events"] if e["kind"] == "ANNOUNCE_MAINTENANCE") for s in schedules}) > 4
    )
    delays = []
    for s in schedules:
        for e in s["events"]:
            if e["kind"] == "TRUCK_UPDATE":
                old = next(
                    t["departs_at"] for t in s["trucks"] if (t["dest"], t["index"]) == (e["dest"], e["index"])
                )
                delays.append(e["departs_at"] - old)
    assert len(set(delays)) > 4


@pytest.mark.parametrize("mutation", ["same", "announced_after_old", "new_before_announcement"])
def test_m10_truck_updates_obey_engine_rules(clean, mutation):
    s = deepcopy(clean)
    s["events"] = [e for e in s["events"] if e["kind"] != "TRUCK_UPDATE"]
    truck = next(t for t in s["trucks"] if 20 < t["departs_at"] < 1000)
    old = truck["departs_at"]
    t, new = {
        "same": (0, old),
        "announced_after_old": (old + 1, old + 100),
        "new_before_announcement": (old + 101, old + 100),
    }[mutation]
    s["events"].append(
        {"kind": "TRUCK_UPDATE", "t": t, "dest": truck["dest"], "index": truck["index"], "departs_at": new}
    )
    assert "TRUCK_UPDATE" in errors(s)


@pytest.mark.parametrize("field,value", [("length", 0), ("length", True), ("tags", ["bogus"]), ("power", -1)])
def test_m11_invalid_segment_attributes_rejected(clean, field, value):
    s = deepcopy(clean)
    s["layout"]["segments"][0][field] = value
    assert "schema" in errors(s)


def test_m11_invalid_item_attribute_rejected(clean):
    s = deepcopy(clean)
    next(e for e in s["events"] if e["kind"] == "ARRIVAL")["hazmat"] = "yes"
    assert "schema" in errors(s)


def test_m11_negative_length_rejected_before_search(clean):
    from conveyorbench.scenarios import free_flow_transit

    layout = deepcopy(clean["layout"])
    layout["segments"][0]["length"] = -1
    with pytest.raises(ValueError, match="length"):
        free_flow_transit(layout, "IN1", "D01", {})


def test_maintenance_targets_used_feed_instead_of_unused_duplicate():
    from conveyorbench.rng import KeyedRng
    from conveyorbench.scenarios import build_layout, default_params
    from conveyorbench.scenarios.demand import build_trucks
    from conveyorbench.scenarios.disruptions import build_disruptions

    p = {n: b[1] for n, b in default_params("DISRUPT", "dev").items()}
    p.update(light_duty=0, maintenance=1, faults=1)
    built = build_layout(KeyedRng(DEV_KEY, "busy-feed"), p)
    trucks, _ = build_trucks(KeyedRng(DEV_KEY, "busy-trucks"), built["destinations"], (600, 1200), 3600)
    arrivals = [{"dest": "D01", "dock": "IN1", "hazmat": False, "weight": "L"} for _ in range(100)]
    for i in range(10):
        events = build_disruptions(
            KeyedRng(DEV_KEY, f"busy-maint-{i}"),
            family="DISRUPT",
            horizon=3600,
            **built,
            trucks=trucks,
            params=p,
            arrivals=arrivals,
        )
        announce = next(e for e in events if e["kind"] == "ANNOUNCE_MAINTENANCE")
        assert announce["segments"] == ["SC01"]


def test_fault_end_at_horizon_is_rejected():
    s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    s["events"].extend(
        [
            {"t": 3599, "kind": "SEGMENT_FAULT_START", "event": "Boundary", "seg": "SLoop"},
            {"t": 3600, "kind": "SEGMENT_FAULT_END", "event": "Boundary", "seg": "SLoop"},
        ]
    )
    assert "tick must be within horizon" in errors(s)
