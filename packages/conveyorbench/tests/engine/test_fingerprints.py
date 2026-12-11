"""Replay and observation fingerprints that guard engine changes.

Fixtures are frozen copies of generated scenarios (gzip, in-repo) so the guard is independent of the
scenario generator evolving. Regenerating the baseline is an explicit step reserved for intentional,
documented semantic changes; performance work must leave it untouched.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import multiprocessing
import statistics
import time
from pathlib import Path

import pytest
from conveyorbench.engine import Engine, load_scenario

FIXTURES = Path(__file__).with_name("fixtures")
BASELINE = Path(__file__).with_name("fingerprints.json")
SCENARIOS = sorted(FIXTURES.glob("*.json.gz"))


def _load(path: Path):
    return load_scenario(json.loads(gzip.decompress(path.read_bytes())))


def scripted_actions(engine: Engine, obs: dict) -> list[dict]:
    """Exercise existing ids, route precedence, replacements, stops and merge policies."""
    tick = obs["tick"]
    nodes = engine.scenario.layout.nodes
    diverters = sorted(n for n in nodes if nodes[n]["kind"] == "DIVERT")
    merges = sorted(n for n in nodes if nodes[n]["kind"] == "MERGE")
    segments = sorted(engine.scenario.layout.segments)
    actions = []
    if tick % 29 == 0:
        node = diverters[(tick // 29) % len(diverters)]
        actions.append(
            {
                "op": "set_table",
                "node": node,
                "table": {
                    dest: (tick // 29 + i) % len(nodes[node]["exits"])
                    for i, dest in enumerate(sorted(engine.scenario.destinations))
                },
            }
        )
    if tick % 11 == 0 and obs["items"]:
        node = diverters[(tick // 11) % len(diverters)]
        item = obs["items"][(tick // 11) % len(obs["items"])]
        actions.append(
            {
                "op": "route",
                "item": item["id"],
                "node": node,
                "exit": (tick // 11) % len(nodes[node]["exits"]),
            }
        )
    if tick % 31 == 0:
        node = merges[(tick // 31) % len(merges)]
        if tick % 62 == 0:
            actions.append(
                {
                    "op": "merge_policy",
                    "node": node,
                    "policy": "PRIORITY",
                    "order": list(reversed(nodes[node]["in"])),
                }
            )
        else:
            actions.append({"op": "merge_policy", "node": node, "policy": "ROUND_ROBIN"})
    if tick % 37 in (0, 1):
        seg = segments[(tick // 37) % len(segments)]
        actions.append({"op": "segment", "seg": seg, "run": tick % 37 == 1})
    return actions


def run_fingerprint(path: Path, mode: str) -> dict:
    engine = Engine(_load(path), controller_seed=5)
    observations = hashlib.sha256()
    obs = engine.reset()
    while obs is not None:
        # Preserve dictionary insertion order too; canonical JSON alone would hide it.
        observations.update(json.dumps(obs, ensure_ascii=False, separators=(",", ":")).encode())
        observations.update(b"\n")
        obs = engine.step(scripted_actions(engine, obs) if mode == "scripted" else [])
    return {
        "fingerprint": engine.replay.records[-1]["fingerprint"],
        "observations_sha256": observations.hexdigest(),
        "ticks": engine.summary()["ticks"],
    }


def test_baseline_inventory():
    assert len(SCENARIOS) == 7, f"Expected 6 dev + 1 shift-extreme fixtures in {FIXTURES}"
    expected = json.loads(BASELINE.read_text())
    assert sorted(expected) == [p.name for p in SCENARIOS]


def _baseline_scenario(path: Path) -> tuple[str, dict]:
    return path.name, {mode: run_fingerprint(path, mode) for mode in ("noop", "scripted")}


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
@pytest.mark.parametrize("mode", ["noop", "scripted"])
def test_fingerprints(path: Path, mode: str):
    expected = json.loads(BASELINE.read_text())
    assert run_fingerprint(path, mode) == expected[path.name][mode]


def benchmark() -> None:
    """Time reset through footer without profiling or observation-digest overhead."""
    for name in ("dev-nominal-001.json.gz", "shift-extreme-099.json.gz"):
        scenario = _load(FIXTURES / name)
        rates = []
        cpu_rates = []
        for _ in range(3):
            engine = Engine(scenario, controller_seed=5)
            start = time.perf_counter()
            cpu_start = time.process_time()
            engine.reset()
            while not engine.done:
                engine.step([])
            cpu_rates.append(scenario.horizon / (time.process_time() - cpu_start))
            rates.append(scenario.horizon / (time.perf_counter() - start))
        print(
            json.dumps(
                {
                    "scenario": name,
                    "ticks_per_second": rates,
                    "median": statistics.median(rates),
                    "cpu_ticks_per_second": cpu_rates,
                    "cpu_median": statistics.median(cpu_rates),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["write-baseline", "benchmark"])
    args = parser.parse_args()
    if args.command == "benchmark":
        benchmark()
    else:
        if BASELINE.exists():
            raise SystemExit(
                "Refusing to overwrite the baseline; delete it only for a documented semantic change"
            )
        assert len(SCENARIOS) == 7
        baseline = {}
        # Independent episodes only; each simulation remains single-threaded. Keep
        # regeneration bounded on the four-core host, and never benchmark in this pool.
        with multiprocessing.get_context("fork").Pool(3) as pool:
            for name, result in pool.imap_unordered(_baseline_scenario, SCENARIOS):
                baseline[name] = result
                print(name, flush=True)
        BASELINE.write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n")
