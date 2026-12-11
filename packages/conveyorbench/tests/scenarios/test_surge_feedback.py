"""Feedback-sensitive SURGE contracts and policy boundaries."""

from conveyorbench.scenarios import demand, generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID


def test_hot_dock_keeps_total_peak_but_concentrates_excess():
    rates = {"a": 300, "b": 300, "c": 100}
    peak = demand.surge_dock_rates(rates, 2000, "c")
    assert sum(peak.values()) == 1400
    assert peak == {"a": 300, "b": 300, "c": 800}
    peak = demand.surge_dock_rates(rates, 3000, "a")
    assert sum(peak.values()) == 2100
    assert peak["a"] == 999
    assert peak["b"] > peak["c"]


def test_two_distinct_unannounced_hot_docks_and_full_queue_budget():
    s = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    p = s["provenance"]["params"]
    assert demand.surge_budget(160, 550) == 160
    assert demand.surge_budget(240, 600) == 180
    assert demand.surge_budget(320, 750) == 180
    assert len(p["surge_windows"]) == 2
    assert len(set(p["surge_docks"])) == 2
    assert "surge_docks" not in s["forecast"]
    assert lint(s) == []
    p["surge_docks"] = [p["surge_docks"][0]] * 2
    assert any("surge_docks" in e for e in lint(s))


def test_open_loop_probes_cannot_read_plant_state():
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace

    from conveyorbench.sdk.types import Destination, Layout

    scenario = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    info = SimpleNamespace(
        layout=Layout.from_wire(scenario["layout"]),
        destinations=[Destination.from_wire(d) for d in scenario["destinations"]],
        limits=SimpleNamespace(max_actions_per_tick=10000),
    )

    class AttributesOnly:
        def __init__(self, item):
            self.id, self.dest, self.hazmat, self.weight = item.id, item.dest, item.hazmat, item.weight

        def __getattr__(self, name):
            raise AssertionError(f"open-loop policy read item state: {name}")

    class NoPlant:
        def __init__(self, items, decisions):
            self.items, self.decisions = items, decisions

        def __getattr__(self, name):
            raise AssertionError(f"open-loop policy read plant state: {name}")

    for name in ("rr_static", "hash_static"):
        path = Path(__file__).parent / "yardsticks" / name / "controller.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        probe = module.Probe()
        probe.reset(info)
        node = next(n for n in info.layout.nodes if n.kind == "DIVERT")
        # Exercise all classes, destinations and both parities without supplying
        # location, truck times, queues, fill counts or belt occupancy.
        for dest in info.destinations:
            for iid in (1, 2):
                for hazmat, weight in ((False, "L"), (False, "H"), (True, "L"), (True, "H")):
                    item = AttributesOnly(SimpleNamespace(id=iid, dest=dest.id, hazmat=hazmat, weight=weight))
                    decision = SimpleNamespace(item=iid, node=node.id)
                    assert probe.step(NoPlant([item], [decision]))


def test_all_published_peak_allocations_fit_physical_arrival_envelope():
    # Include the largest relative cold share and both ends of each dock count.
    # Integer remainder allocation must preserve every arrival-rate unit.
    for rates in (
        {"a": 375, "b": 375},
        {"a": 300, "b": 250, "c": 200},
        {"a": 125, "b": 175, "c": 200, "d": 250},
    ):
        ceiling = min(3000, (1000 + 80 * len(rates) * 1000 // 300) * 1000 // sum(rates.values()))
        for m in range(2000, ceiling + 1):
            for hot in rates:
                allocated = demand.surge_dock_rates(rates, m, hot)
                assert sum(allocated.values()) == sum(r * m // 1000 for r in rates.values())
                assert all(rates[d] <= r <= 999 for d, r in allocated.items())


def test_probe_class_paths_never_choose_restricted_segments():
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace

    from conveyorbench.sdk.types import Destination, Layout

    scenario = generate("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, index=1)
    info = SimpleNamespace(
        layout=Layout.from_wire(scenario["layout"]),
        destinations=[Destination.from_wire(d) for d in scenario["destinations"]],
        limits=SimpleNamespace(max_actions_per_tick=10000),
    )
    for name in ("rr_static", "hash_static", "adaptive_probe"):
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).parent / "yardsticks" / name / "controller.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        probe = module.Probe()
        probe.reset(info)
        for (cls, chute, node), exit_index in probe.paths.items():
            seg = probe.segments[probe.nodes[node].exits[exit_index]]
            assert not (cls[0] and "no_hazmat" in seg.tags)
            assert not (cls[1] and "light_duty" in seg.tags)


def test_hot_dock_contract_rejects_malformed_metadata():
    import json
    from copy import deepcopy
    from pathlib import Path

    scenario = json.loads(
        (Path(__file__).resolve().parents[4] / "scenarios/dev/dev-surge-001.json").read_text()
    )
    hot = scenario["provenance"]["params"]["surge_docks"]
    for value in (
        None,
        [],
        hot[:1],
        [hot[0], hot[0]],
        [hot[0], "absent"],
        [hot[0], True],
        [[hot[0]], hot[1]],
    ):
        changed = deepcopy(scenario)
        changed["provenance"]["params"]["surge_docks"] = value
        assert any("surge_docks" in e for e in lint(changed))


def test_adaptive_probe_changes_bin_and_dock_priority_with_current_state():
    import importlib.util
    import json
    from pathlib import Path
    from types import SimpleNamespace

    from conveyorbench.sdk import ops
    from conveyorbench.sdk.types import Destination, Layout

    root = Path(__file__).resolve().parents[4]
    scenario = json.loads((root / "scenarios/dev/dev-surge-001.json").read_text())
    info = SimpleNamespace(
        layout=Layout.from_wire(scenario["layout"]),
        destinations=[Destination.from_wire(d) for d in scenario["destinations"]],
        limits=SimpleNamespace(max_actions_per_tick=10000),
    )
    spec = importlib.util.spec_from_file_location(
        "adaptive_probe", Path(__file__).parent / "yardsticks/adaptive_probe/controller.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    probe = module.Probe()
    probe.reset(info)
    dest = next(d for d in info.destinations if len(d.chutes) == 2)
    item = SimpleNamespace(id=1, hazmat=False, weight="L", dest=dest.id)
    node = next(n.id for n in info.layout.nodes if n.kind == "DIVERT")
    a, b = probe.candidates(item, node)
    probe.fills = {a: 99, b: 0}
    assert probe.choose(item, node, [a, b]) == b
    probe.fills = {a: 0, b: 99}
    item.id = 2
    assert probe.choose(item, node, [a, b]) == a
    probe.fills = {a: 99, b: 0}
    assert probe.choose(item, node, [a, b]) == a  # keep a safe in-flight choice
    probe.fills = {a: 100, b: 0}
    assert probe.choose(item, node, [a, b]) == b  # react when it becomes full
    docks = [n for n in info.layout.nodes if n.kind == "INDUCT"]
    for first in (0, 1):
        obs = SimpleNamespace(
            chutes=[],
            items=[],
            decisions=[],
            queues=[SimpleNamespace(dock=d.id, len=50 if i == first else 0) for i, d in enumerate(docks)],
        )
        policy = next(a for a in probe.step(obs) if isinstance(a, ops.MergePolicy))
        ranked_docks = [s for s in policy.order if s in {d.out for d in docks}]
        assert ranked_docks[0] == docks[first].out
