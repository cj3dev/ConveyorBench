"""0.4 allocation, independent quota checks, and historical window contracts."""

import importlib
from copy import deepcopy
from fractions import Fraction
from unittest.mock import patch

import pytest
from conveyorbench.canon import canonical_hash
from conveyorbench.scenarios import demand, generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generated_checks import _proportional_mix_matches, generated_errors


def inputs(capacities, periods):
    destinations = [{"id": d} for d in capacities]
    layout = {"nodes": [{"kind": "CHUTE", "dest": d, "capacity": c} for d, c in capacities.items()]}
    return destinations, layout, periods


def test_quota_allocation_includes_all_chutes_and_later_list_ties():
    destinations = [{"id": d} for d in ("z", "b", "a", "g")]
    layout = {
        "nodes": [
            {"kind": "CHUTE", "dest": d, "capacity": c}
            for d, c in (("z", 100), ("b", 100), ("b", 100), ("a", 100), ("g", 50))
        ]
    }
    periods = {"z": 1000, "b": 1000, "a": 500, "g": 1000}
    raw = {"z": 400, "b": 100, "a": 300, "g": 200}
    before = deepcopy((raw, destinations, layout, periods))
    actual = demand.surge_destination_mix(raw, destinations, layout, periods)
    assert actual == {"z": 182, "b": 363, "a": 364, "g": 91}
    assert list(actual) == ["z", "b", "a", "g"]
    assert (raw, destinations, layout, periods) == before
    assert actual == demand.surge_destination_mix(dict.fromkeys(raw, 250), destinations, layout, periods)


def test_rounding_tie_is_later_destination_not_lexical_order():
    capacities = {"z": 200, "a": 200, **{f"d{i}": 100 for i in range(7)}}
    args = inputs(capacities, dict.fromkeys(capacities, 600))
    actual = demand.surge_destination_mix({}, *args)
    assert list(actual.values()) == [181, 182, 91, 91, 91, 91, 91, 91, 91]
    # Lint computes quotas independently; a cutoff tie must use the same law.
    destinations, _, periods = args
    assert _proportional_mix_matches(destinations, actual, capacities, periods)
    earlier = {**actual, "z": 182, "a": 181}
    assert not _proportional_mix_matches(destinations, earlier, capacities, periods)


@pytest.mark.parametrize(
    "periods", [{"a": 601, "b": 607, "c": 613}, {"a": 2**52 - 1, "b": 2**52 + 1, "c": 2**52 + 3}]
)
def test_exact_fraction_quotas_and_capacity_scaling(periods):
    capacities = {"a": 100, "b": 200, "c": 100}
    actual = demand.surge_destination_mix({}, *inputs(capacities, periods))
    total = sum(Fraction(capacities[d], periods[d]) for d in capacities)
    quotas = {d: 1000 * Fraction(capacities[d], periods[d]) / total for d in capacities}
    assert sum(actual.values()) == 1000
    assert all(abs(actual[d] - quotas[d]) < 1 for d in actual)
    assert actual == demand.surge_destination_mix(
        {}, *inputs({d: c * 17 for d, c in capacities.items()}, periods)
    )


def test_current_forecast_is_exact_and_perturbation_is_a_construction_error(monkeypatch):
    scenario = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    assert scenario["provenance"]["generator"] == "conveyorbench.scenarios/0.6"
    assert lint(scenario) == []
    changed = deepcopy(scenario)
    mix = changed["forecast"]["dest_mix_per_mille"]
    a, b = list(mix)[:2]
    mix[a] += 1
    mix[b] -= 1
    error = "generated destination mix violates SURGE proportional allocation"
    assert error in lint(changed)
    module = importlib.import_module("conveyorbench.scenarios.generate")
    attempts = []

    def invalid(*args, **kwargs):
        attempts.append(kwargs["attempt"])
        raise ValueError("generated invalid scenario: " + error)

    monkeypatch.setattr(module, "_generate_once", invalid)
    with pytest.raises(ValueError, match="proportional allocation"):
        generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    assert attempts == [0]


def test_03_reconstruction_and_lint_keep_historical_identity():
    module = importlib.import_module("conveyorbench.scenarios.generate")
    with (
        patch.object(module, "GENERATOR_VERSION", "factorybench.scenarios/0.3"),
        patch.object(demand, "surge_budget", lambda capacity, base: min(capacity, 240)),
        patch.object(demand, "surge_destination_mix", demand.service_aligned_mix),
    ):
        old = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    assert canonical_hash(old) == "8a8a8c973e07ab5b6ab6837a5b41d8646e77b6f4761dc0e0c7e4a028b5bc74f7"
    assert lint(old) == []
    old["provenance"]["generator"] = "factorybench.scenarios/0.40"
    assert "generated provenance has unsupported generator version" in lint(old)


def test_window_contract_is_version_specific():
    module = importlib.import_module("conveyorbench.scenarios.generate")
    with (
        patch.object(module, "GENERATOR_VERSION", "factorybench.scenarios/0.3"),
        patch.object(module, "lint", lambda s: []),
        patch.object(demand, "surge_budget", lambda capacity, base: min(capacity, 240)),
        patch.object(demand, "surge_destination_mix", demand.service_aligned_mix),
    ):
        old = module._generate_once(
            "SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, params={"docks": 3, "base_rate": 750}
        )
    old["provenance"]["params"]["surge_windows"] = [[200, 600, 2000], [1900, 2300, 2000]]
    assert not any("surge_windows" in error for error in generated_errors(old))
    old["provenance"]["generator"] = "factorybench.scenarios/0.4"
    assert "generated surge_windows duration outside conditional range" in generated_errors(old)


def test_budget_support_is_nonempty_across_the_published_base_range():
    for docks in (2, 3, 4):
        for base in range(550, 751):
            budget = demand.surge_budget(80 * docks, base)
            max_duration = min(600, budget * 1000 // (2 * base - 1000))
            assert max_duration >= 300
            for duration in (300, max_duration):
                maximum = min(3000, (1000 + budget * 1000 // duration) * 1000 // base)
                assert 2000 <= maximum <= 2909
