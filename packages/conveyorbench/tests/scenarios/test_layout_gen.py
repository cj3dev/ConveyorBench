import pytest
from conveyorbench.rng import KeyedRng
from conveyorbench.scenarios import build_layout, default_params

KEY = b"0123456789abcdef0123456789abcdef"


def _resolved(family: str = "NOMINAL", split: str = "dev") -> dict:
    ranges = default_params(family, split)
    return {name: bounds[1] for name, bounds in ranges.items()}


def test_default_params_match_documented_ranges():
    dev = default_params("DISRUPT", "dev")
    assert dev == {
        "docks": (2, 3),
        "diverters": (6, 10),
        "destinations": (8, 14),
        "main_length": (2, 5),
        "loop_length": (12, 30),
        "express_lanes": (1, 2),
        "light_duty": (0, 2),
        "hazmat_per_mille": (20, 80),
        "heavy_per_mille": (50, 150),
        "express_per_mille": (100, 250),
        "faults": (1, 3),
        "maintenance": (0, 2),
        "truck_period": (600, 1200),
        "base_rate": (550, 750),
    }
    shift = default_params("DISRUPT", "hidden-shift")
    assert shift["docks"] == (4, 4)
    assert shift["diverters"] == (12, 16)
    assert shift["destinations"] == (8, 20)
    assert shift["loop_length"] == (12, 40)
    assert shift["express_lanes"] == (2, 3)
    assert shift["light_duty"] == (0, 4)
    assert shift["hazmat_per_mille"] == (20, 150)
    assert shift["heavy_per_mille"] == (50, 200)
    assert shift["express_per_mille"] == (100, 350)
    assert shift["faults"] == (1, 5)


def test_family_specific_disruption_ranges():
    assert default_params("NOMINAL", "dev")["faults"] == (0, 0)
    assert default_params("SURGE", "dev")["faults"] == (0, 0)
    assert default_params("NOMINAL", "dev")["maintenance"] == (0, 0)


def test_build_layout_is_linear_recirculating_and_viewer_ready():
    built = build_layout(KeyedRng(KEY, "layout"), _resolved())
    layout = built["layout"]
    destinations = built["destinations"]
    nodes = {node["id"]: node for node in layout["nodes"]}
    segments = {seg["id"]: seg for seg in layout["segments"]}

    assert {node["kind"] for node in nodes.values()} >= {"INDUCT", "MERGE", "DIVERT", "CHUTE"}
    assert "M0" in nodes
    diverters = [nodes[f"DV{i}"] for i in range(1, 11)]
    assert all(node["default_exit"] == 0 for node in diverters)
    assert all(len(node["exits"]) >= 2 for node in diverters)
    canteen = [seg for seg in segments.values() if "no_hazmat" in seg["tags"]]
    assert canteen and all(seg["zone"] == "ZStaff" for seg in canteen)
    assert 1 <= sum(seg["id"].startswith("SX") for seg in segments.values()) <= 2
    assert len(destinations) == 14

    all_ids = [node["id"] for node in layout["nodes"]]
    all_ids += [seg["id"] for seg in layout["segments"]]
    all_ids += [zone["id"] for zone in layout["zones"]]
    all_ids += [dest["id"] for dest in destinations]
    assert len(all_ids) == len(set(all_ids))
    assert all("xy" in node for node in layout["nodes"])
    for seg in layout["segments"]:
        assert seg["path"][0] == nodes[seg["from"]]["xy"]
        assert seg["path"][-1] == nodes[seg["to"]]["xy"]
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(seg["path"], seg["path"][1:]))


def test_shift_minimum_destinations_supports_maximum_restrictions():
    params = _resolved(split="hidden-shift")
    params.update(destinations=8, express_lanes=2, light_duty=4)
    built = build_layout(KeyedRng(KEY, "shift-min-dest"), params)
    assert len(built["destinations"]) == 8
    assert sum("light_duty" in s["tags"] for s in built["layout"]["segments"]) == 4


@pytest.mark.parametrize("express_lanes", [2, 3])
def test_shift_sparse_destinations_still_exercise_canteen_shortcut(express_lanes):
    from conveyorbench.scenarios import free_flow_transit

    params = _resolved(split="hidden-shift")
    params.update(destinations=8, express_lanes=express_lanes)
    built = build_layout(KeyedRng(KEY, "sparse-canteen"), params)
    assert any(
        free_flow_transit(built["layout"], "IN1", d["id"], {})
        < free_flow_transit(built["layout"], "IN1", d["id"], {"hazmat": True})
        for d in built["destinations"]
    )
