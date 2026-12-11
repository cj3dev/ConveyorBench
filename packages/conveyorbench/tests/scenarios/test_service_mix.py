"""Generator 0.3: service assignment, historical boundaries and actual invariants."""

import importlib
from copy import deepcopy
from fractions import Fraction
from itertools import permutations
from unittest.mock import patch

import pytest
from conveyorbench.rng import KeyedRng
from conveyorbench.scenarios import demand, generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generated_checks import _service_mix_ordered

ORDER_ERROR = "generated destination mix violates SURGE service-capacity order"


@pytest.fixture(autouse=True)
def historical_03_contract(monkeypatch):
    """These tests pin 0.3; new 0.4 tests cover its replacement allocation law."""
    module = importlib.import_module("conveyorbench.scenarios.generate")
    monkeypatch.setattr(module, "GENERATOR_VERSION", "factorybench.scenarios/0.3")
    monkeypatch.setattr(demand, "surge_budget", lambda capacity, base: min(capacity, 240))
    monkeypatch.setattr(
        demand, "surge_destination_mix", lambda mix, *args: demand.service_aligned_mix(mix, *args)
    )


def assignment_inputs():
    # List order deliberately differs from lexical order; b and a tie at 1/5.
    destinations = [{"id": d} for d in ("z", "b", "a", "g")]
    layout = {
        "nodes": [
            {"kind": "CHUTE", "dest": d, "capacity": c}
            for d, c in (("z", 100), ("b", 100), ("b", 100), ("a", 100), ("g", 50))
        ]
    }
    periods = {"z": 1000, "b": 1000, "a": 500, "g": 1000}
    return destinations, layout, periods


def test_assignment_sums_chutes_preserves_shares_and_breaks_ties_by_list_order():
    destinations, layout, periods = assignment_inputs()
    mix = {"z": 400, "b": 100, "a": 300, "g": 200}
    before = deepcopy((mix, destinations, layout, periods))
    assigned = demand.service_aligned_mix(mix, destinations, layout, periods)
    assert assigned == {"z": 200, "b": 300, "a": 400, "g": 100}
    assert list(assigned) == [d["id"] for d in destinations]
    assert sorted(assigned.values()) == sorted(mix.values())
    assert (mix, destinations, layout, periods) == before
    capacity = {"z": 100, "b": 200, "a": 100, "g": 50}
    assert _service_mix_ordered(destinations, assigned, capacity, periods)
    assigned["b"], assigned["a"] = assigned["a"], assigned["b"]
    assert not _service_mix_ordered(destinations, assigned, capacity, periods)


@pytest.mark.parametrize(
    "capacity,periods",
    [
        ({"a": 100, "b": 100}, {"a": 600, "b": 601}),
        ({"a": 2**52, "b": 2**52 + 1}, {"a": 2**52 - 1, "b": 2**52}),
    ],
)
def test_assignment_and_lint_use_exact_ratios_not_floor_or_float(capacity, periods):
    destinations = [{"id": "a"}, {"id": "b"}]
    layout = {"nodes": [{"kind": "CHUTE", "dest": d, "capacity": c} for d, c in capacity.items()]}
    # In both examples a has strictly more service, despite floor/float collapse.
    assert Fraction(capacity["a"], periods["a"]) > Fraction(capacity["b"], periods["b"])
    inverted = {"a": 300, "b": 700}
    assigned = demand.service_aligned_mix(inverted, destinations, layout, periods)
    assert assigned == {"a": 700, "b": 300}
    assert _service_mix_ordered(destinations, assigned, capacity, periods)
    assert not _service_mix_ordered(destinations, inverted, capacity, periods)


def test_assignment_minimizes_worst_mean_load_over_all_permutations():
    destinations, layout, periods = assignment_inputs()
    capacity = {"z": 100, "b": 200, "a": 100, "g": 50}
    original = {"z": 400, "b": 100, "a": 300, "g": 200}

    def worst(mix):
        return max(Fraction(mix[d] * periods[d], capacity[d]) for d in mix)

    assigned = demand.service_aligned_mix(original, destinations, layout, periods)
    assert worst(assigned) == min(worst(dict(zip(original, p))) for p in permutations(original.values()))
    assert worst(assigned) < worst(original)


@pytest.fixture
def current_surge():
    return generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)


def inverted_forecast(scenario):
    changed = deepcopy(scenario)
    mix = changed["forecast"]["dest_mix_per_mille"]
    lo, hi = min(mix, key=mix.get), max(mix, key=mix.get)
    assert mix[lo] < mix[hi]
    mix[lo], mix[hi] = mix[hi], mix[lo]
    return changed


def test_lint_rejects_inverted_forecast_without_changing_bounds_or_arrivals(current_surge):
    assert lint(current_surge) == []
    changed = inverted_forecast(current_surge)
    assert lint(changed) == [ORDER_ERROR]


@pytest.mark.parametrize("version", ["factorybench.scenarios/0.1", "factorybench.scenarios/0.2"])
def test_new_order_contract_is_not_retroactive(current_surge, version):
    historical = inverted_forecast(current_surge)
    historical["provenance"]["generator"] = version
    assert lint(historical) == []


def test_order_violation_is_a_construction_error_not_a_retry(monkeypatch):
    module = importlib.import_module("conveyorbench.scenarios.generate")
    attempts = []

    def invalid(*args, **kwargs):
        attempts.append(kwargs["attempt"])
        raise ValueError("generated invalid scenario: " + ORDER_ERROR)

    monkeypatch.setattr(module, "_generate_once", invalid)
    with pytest.raises(ValueError, match="service-capacity order"):
        module.generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    assert attempts == [0]


@pytest.mark.parametrize("split", ["dev", "hidden-shift"])
def test_same_attempt_preserves_draws_but_changes_destinations_and_bookings(monkeypatch, split):
    module = importlib.import_module("conveyorbench.scenarios.generate")
    draws = []
    u64 = KeyedRng.u64

    def record(rng):
        value = u64(rng)
        draws.append((rng.stream, value))
        return value

    monkeypatch.setattr(KeyedRng, "u64", record)
    # Compare an identical attempt before guards, not potentially different
    # accepted attempts. Every random draw (including priority/slack) is traced.
    monkeypatch.setattr(module, "lint", lambda s: [])
    with patch.object(demand, "service_aligned_mix", lambda mix, *args: mix):
        old = module._generate_once("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split=split, public_practice=split != "dev")
    old_draws = list(draws)
    draws.clear()
    new = module._generate_once("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split=split, public_practice=split != "dev")
    assert draws == old_draws
    assert all(stream.startswith("factorybench/0.1/") for stream, _ in draws)
    for field in ("layout", "destinations", "trucks", "objectives", "provenance"):
        assert old[field] == new[field]
    for field in old["forecast"]:
        if field != "dest_mix_per_mille":
            assert old["forecast"][field] == new["forecast"][field]
    assert sorted(old["forecast"]["dest_mix_per_mille"].values()) == sorted(
        new["forecast"]["dest_mix_per_mille"].values()
    )
    assert len(old["events"]) == len(new["events"])
    for before, after in zip(old["events"], new["events"], strict=True):
        assert {k: v for k, v in before.items() if k not in {"dest", "due_truck", "prio"}} == {
            k: v for k, v in after.items() if k not in {"dest", "due_truck", "prio"}
        }
    assert any(a["dest"] != b["dest"] for a, b in zip(old["events"], new["events"]))
    assert any(a["due_truck"] != b["due_truck"] for a, b in zip(old["events"], new["events"]))
    # Keeping destination list order moves sampling interval boundaries: the
    # change is not even a fixed bijection of old destination labels.
    assert any(
        len({b["dest"] for a, b in zip(old["events"], new["events"]) if a["dest"] == d["id"]}) > 1
        for d in old["destinations"]
    )


def test_changed_horizon_eligibility_can_change_priority_topups(current_surge):
    # A sparse late-arrival fixture isolates top-ups. All initially drawn
    # priorities are STANDARD; some destinations have no remaining scored truck.
    layout = current_surge["layout"]
    docks = sum(n["kind"] == "INDUCT" for n in layout["nodes"])
    params = deepcopy(current_surge["provenance"]["params"])
    params.update(hazmat_per_mille=0, heavy_per_mille=0, express_per_mille=0)
    # Destinations at alternating offsets have their last scored departure at
    # 2500 (already missed) or 3300 (still reachable). Keep periods arithmetic.
    trucks = [
        {"dest": d["id"], "index": i, "departs_at": offset + 1200 * i}
        for j, d in enumerate(current_surge["destinations"])
        for offset in (100 if j % 2 else 900,)
        for i in range(6)
    ]

    class LateRng(KeyedRng):
        def __init__(self):
            super().__init__(DEV_KEY, "service-mix-late-arrivals")
            self.dock_draws = 0

        def chance_per_mille(self, probability):
            result = super().chance_per_mille(probability)
            if probability == 0:  # Attribute and priority draws.
                return result
            self.dock_draws += 1
            return result and self.dock_draws > 2600 * docks

    def build():
        return demand.build_arrivals(
            LateRng(),
            family="SURGE",
            horizon=3600,
            layout=layout,
            destinations=current_surge["destinations"],
            trucks=trucks,
            params=deepcopy(params),
        )[0]

    with patch.object(demand, "service_aligned_mix", lambda mix, *args: mix):
        old = build()
    new = build()
    assert len(old) == len(new)
    assert any(a["prio"] != b["prio"] for a, b in zip(old, new))
    departures = {(t["dest"], t["index"]): t["departs_at"] for t in trucks}
    assert any(
        (departures[a["dest"], a["due_truck"]] < 3600) != (departures[b["dest"], b["due_truck"]] < 3600)
        for a, b in zip(old, new)
    )


@pytest.mark.parametrize("family", ["NOMINAL", "DISRUPT"])
@pytest.mark.parametrize("split", ["dev", "hidden-shift"])
def test_other_families_never_assign_service_shares(monkeypatch, family, split):
    module = importlib.import_module("conveyorbench.scenarios.generate")

    def forbidden(*args):
        raise AssertionError("service assignment must be SURGE-only")

    monkeypatch.setattr(demand, "service_aligned_mix", forbidden)
    monkeypatch.setattr(module, "lint", lambda s: [])
    scenario = module._generate_once(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=1, split=split, public_practice=split != "dev")
    expected = demand.destination_mix(
        KeyedRng(DEV_KEY, f"factorybench/0.1/{split}/{family}/1/demand/mix"), scenario["destinations"]
    )
    assert scenario["forecast"]["dest_mix_per_mille"] == expected
