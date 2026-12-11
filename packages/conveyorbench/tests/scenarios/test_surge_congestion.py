"""Round-five retires excess-bin concentration: feedback pressure is at docks."""

import importlib
from unittest.mock import patch

from conveyorbench.scenarios import demand
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID


def test_surge_keeps_baseline_destination_distribution_even_in_windows():
    module = importlib.import_module("conveyorbench.scenarios.generate")

    def single_destination_mix(mix, destinations, layout, periods):
        # A degenerate mix makes a window-dependent destination component
        # observable. Inject at the final mix seam; allocation lint is bypassed.
        chosen = next(d["id"] for d in destinations if len(d["chutes"]) == 1)
        return {d["id"]: 1000 if d["id"] == chosen else 0 for d in destinations}

    with (
        patch.object(demand, "surge_destination_mix", single_destination_mix),
        patch.object(module, "lint", lambda s: []),
    ):
        s = module._generate_once("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    expected = next(d for d, w in s["forecast"]["dest_mix_per_mille"].items() if w)
    arrivals = [e for e in s["events"] if e["kind"] == "ARRIVAL"]
    windows = s["provenance"]["params"]["surge_windows"]
    assert any(any(a <= e["t"] < b for a, b, _ in windows) for e in arrivals)
    assert all(e["dest"] == expected for e in arrivals)
