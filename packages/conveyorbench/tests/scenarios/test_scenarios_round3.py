"""Failing-first regressions for Claude's third generator review."""

import base64
import importlib
from copy import deepcopy

import pytest
from conveyorbench.scenarios import default_params, generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generate import _event_key


@pytest.fixture(scope="module")
def disrupt():
    return generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)


@pytest.mark.parametrize("name", list(default_params("DISRUPT", "dev")))
def test_declared_parameters_must_be_in_published_ranges(disrupt, name):
    s = deepcopy(disrupt)
    s["provenance"]["params"][name] = default_params("DISRUPT", "dev")[name][1] + 1
    assert any(f"parameter {name}" in e for e in lint(s))


@pytest.mark.parametrize(
    "mutation,fragment",
    [
        ("five_faults", "parameter faults disagrees with content"),
        ("loop_90", "loop_length"),
        ("main_length", "main_length"),
        ("dock_count", "docks"),
        ("diverter_count", "diverters"),
        ("destination_count", "destinations"),
        ("express_count", "express_lanes"),
        ("light_count", "light_duty"),
        ("maintenance_count", "maintenance"),
        ("truck_period", "truck_period"),
        ("forecast_dock", "forecast docks"),
        ("forecast_dest", "forecast destinations"),
        ("mix_sum", "sum to 1000"),
        ("base_sum", "base_rate"),
        ("share", "hazmat_per_mille"),
        ("family", "forecast family"),
        ("duplicate_share", "two-chute"),
        ("missing_param", "parameter docks"),
    ],
)
def test_content_must_match_generated_provenance(disrupt, mutation, fragment):
    s = deepcopy(disrupt)
    p, f = s["provenance"]["params"], s["forecast"]
    if mutation == "five_faults":
        for i in range(5 - p["faults"]):
            s["events"] += [
                {"t": 3300, "kind": "SEGMENT_FAULT_START", "event": f"Extra{i}", "seg": "SLoop"},
                {"t": 3500, "kind": "SEGMENT_FAULT_END", "event": f"Extra{i}", "seg": "SLoop"},
            ]
    elif mutation == "loop_90":
        next(x for x in s["layout"]["segments"] if x["id"] == "SLoop")["length"] = 90
    elif mutation == "main_length":
        s["layout"]["segments"][0]["length"] = 90
    elif mutation.endswith("_count"):
        name = {
            "dock_count": "docks",
            "diverter_count": "diverters",
            "destination_count": "destinations",
            "express_count": "express_lanes",
            "light_count": "light_duty",
            "maintenance_count": "maintenance",
        }[mutation]
        lo, hi = default_params("DISRUPT", "dev")[name]
        p[name] = lo if p[name] != lo else hi
    elif mutation == "truck_period":
        s["trucks"][1]["departs_at"] += 2000
    elif mutation == "forecast_dock":
        rates = f["base_rate_per_dock_per_1000_ticks"]
        rates["IN9"] = rates.pop(next(iter(rates)))
    elif mutation == "forecast_dest":
        mix = f["dest_mix_per_mille"]
        mix["D99"] = mix.pop(next(iter(mix)))
    elif mutation == "mix_sum":
        f["dest_mix_per_mille"] = dict.fromkeys(f["dest_mix_per_mille"], 999)
    elif mutation == "base_sum":
        f["base_rate_per_dock_per_1000_ticks"]["IN1"] += 1
    elif mutation == "share":
        f["hazmat_per_mille"] = 999
    elif mutation == "family":
        f["family"] = "SURGE"
    elif mutation == "duplicate_share":
        # Preserve graph consistency: declaring each chute as its own destination
        # also exercises the independent two-chute-share check.
        s["destinations"] = [
            {"id": n["dest"], "chutes": [n["id"]]} for n in s["layout"]["nodes"] if n["kind"] == "CHUTE"
        ]
    else:
        del p["docks"]
    s["events"].sort(key=_event_key)
    assert any(fragment in e for e in lint(s))


@pytest.mark.parametrize(
    "window",
    [
        [200, 499, 2000],
        [200, 801, 2000],
        [200, 500, 1999],
        [200, 500, 3001],
        [0, 300, 2000],
        [200, 500, 2788],
    ],
)
def test_surge_windows_obey_conditional_draw_bound(window):
    s = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, params={"base_rate": 550, "docks": 2})
    s["provenance"]["params"]["surge_windows"][0] = window
    assert any("surge_windows" in e for e in lint(s))


@pytest.mark.parametrize(
    "encoding",
    ["raw", "hex_mixed", "b64", "b64_unpadded", "urlsafe", "urlsafe_unpadded", "b32", "b32_unpadded"],
)
def test_key_check_covers_encodings(monkeypatch, encoding):
    module = importlib.import_module("conveyorbench.scenarios.generate")
    # Non-ASCII key exercises URL-safe substitutions; 32 bytes require padding.
    key = bytes(range(1, 32)) + b"\xfb"
    forms = {
        "raw": key.decode("latin1"),
        "hex_mixed": "".join(c.upper() if i % 2 else c for i, c in enumerate(key.hex())),
        "b64": base64.b64encode(key).decode(),
        "urlsafe": base64.urlsafe_b64encode(key).decode(),
        "b32": base64.b32encode(key).decode(),
    }
    for name in ("b64", "urlsafe", "b32"):
        forms[name + "_unpadded"] = forms[name].rstrip("=")
    if encoding == "raw":
        key = bytes(range(1, 33))  # valid UTF-8, JSON-escaped controls
        forms["raw"] = key.decode()
    original = module.build_layout

    def injected(*args, **kwargs):
        built = original(*args, **kwargs)
        built["layout"]["zones"][0]["name"] = forms[encoding]
        return built

    monkeypatch.setattr(module, "build_layout", injected)
    with pytest.raises(ValueError, match="key material"):
        module.generate("NOMINAL", key=key, key_id="encoding-test", index=1)


def test_feasibility_allows_s2_but_still_restricts_hazmat():
    from conveyorbench.scenarios.feasibility import feasibility_lower_bounds

    s = {
        "horizon": 40,
        "layout": {
            "nodes": [
                {"id": "I", "kind": "INDUCT", "out": "a", "queue_capacity": 10},
                {"id": "M", "kind": "MERGE", "out": "b"},
                {"id": "C", "kind": "CHUTE", "dest": "D", "capacity": 10},
            ],
            "segments": [
                {"id": "a", "from": "I", "to": "M", "length": 1, "tags": []},
                {"id": "b", "from": "M", "to": "C", "length": 1, "tags": ["light_duty"]},
            ],
        },
        "trucks": [{"dest": "D", "index": 0, "departs_at": 10}],
        "events": [
            {
                "kind": "ARRIVAL",
                "t": 0,
                "item": 1,
                "dock": "I",
                "dest": "D",
                "weight": "H",
                "hazmat": False,
                "prio": "STANDARD",
                "due_truck": 0,
            }
        ],
    }
    assert feasibility_lower_bounds(s)["late_or_lost_total"] == 0
    s["layout"]["segments"][1]["tags"] = ["no_hazmat"]
    s["events"][0]["hazmat"] = True
    assert feasibility_lower_bounds(s)["late_or_lost"]["STANDARD"] == 1


def test_handwritten_goldens_are_exempt_from_generated_draw_ranges(disrupt):
    import json
    from pathlib import Path

    from conveyorbench.scenarios.generated_checks import generated_errors

    s = deepcopy(disrupt)
    del s["provenance"]
    assert generated_errors(s) == []
    root = Path(__file__).resolve().parents[4]
    golden = json.loads((root / "scenarios/golden/G-019-noop-safe.json").read_text())
    assert golden["provenance"]["generator"] == "golden"
    assert generated_errors(golden) == []


@pytest.mark.parametrize(
    "kind",
    [
        "ARRIVAL",
        "TRUCK_UPDATE",
        "ANNOUNCE_MAINTENANCE",
        "LOCKOUT_START",
        "LOCKOUT_END",
        "SEGMENT_FAULT_START",
        "SEGMENT_FAULT_END",
        "CHUTE_BLOCK_START",
        "CHUTE_BLOCK_END",
        "DIVERTER_STUCK_START",
        "DIVERTER_STUCK_END",
    ],
)
def test_every_event_kind_must_be_inside_horizon(disrupt, kind):
    s = deepcopy(disrupt)
    # Copy a schema-valid event from a draw containing each disruption kind.

    if not any(e["kind"] == kind for e in s["events"]):
        for index in range(1, 20):
            candidate = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
            if any(e["kind"] == kind for e in candidate["events"]):
                s = candidate
                break
    event = next(e for e in s["events"] if e["kind"] == kind)
    event["t"] = s["horizon"]
    s["events"].sort(key=_event_key)
    assert any("tick must be within horizon" in e for e in lint(s))


@pytest.mark.parametrize(
    "mutation,fragment", [("queue", "80 queue slots"), ("no_hazmat", "no_hazmat shortcut")]
)
def test_published_dock_storage_and_restricted_shortcut(disrupt, mutation, fragment):
    s = deepcopy(disrupt)
    if mutation == "queue":
        next(n for n in s["layout"]["nodes"] if n["kind"] == "INDUCT")["queue_capacity"] += 1
    else:
        for seg in s["layout"]["segments"]:
            if seg["id"].startswith("SX"):
                seg["tags"] = [t for t in seg["tags"] if t != "no_hazmat"]
    assert any(fragment in e for e in lint(s))
