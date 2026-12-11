"""Public-key SURGE diagnosis and fresh-draw checks; write summaries only.

Run with --output /tmp/<task>/audit.json. No hidden key or scenario is used.
The optional --old-hashes input comes from frozen 707e79e generation (indices
1..30, all three splits/families), making byte comparisons explicit.
"""

import argparse
import hashlib
import importlib
import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.feasibility import feasibility_errors, feasibility_lower_bounds
from conveyorbench.scenarios.surge import surge_pressure
from legacy_surge import legacy_surge
from test_surge_storage import CASES, OLD_HASHES, old_draw


def digest(scenario):
    return hashlib.sha256(canonical_json(scenario)).hexdigest()


def diagnosis():
    rows = []
    module = importlib.import_module("conveyorbench.scenarios.generate")
    for (split, index), expected in zip(CASES, OLD_HASHES):
        old = old_draw(split, index)
        assert digest(old) == expected
        with (
            legacy_surge(),
            patch.object(module, "lint", lambda s: []),
        ):
            raw = module._generate_once("SURGE", key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
        # Bookings cannot affect physical inventory in this relaxation.
        pressure = surge_pressure(old)
        assert pressure["storage_peak"] == surge_pressure(raw)["storage_peak"]
        arrivals = [e for e in old["events"] if e["kind"] == "ARRIVAL"]
        moved = sum(a["due_truck"] != b["due_truck"] for a, b in zip(arrivals, raw["events"]))
        bins = Counter()
        segments = {s["id"]: s for s in old["layout"]["segments"]}
        for node in old["layout"]["nodes"]:
            if node["kind"] == "CHUTE":
                bins[node["dest"]] += node["capacity"]
        destinations = []
        for dest, excess in sorted(pressure["storage_destinations"].items()):
            schedule = sorted(t["departs_at"] for t in old["trucks"] if t["dest"] == dest)
            tick = pressure["storage_tick"]
            preceding = max((t for t in schedule if t < tick), default=-1)
            following = min(t for t in schedule if t >= tick)
            destinations.append(
                {
                    "dest": dest,
                    "excess": excess,
                    "bin_capacity": bins[dest],
                    "period": schedule[1] - schedule[0],
                    "truck_interval": [preceding, following],
                    "interval_arrivals_by_peak": sum(
                        e["dest"] == dest and preceding < e["t"] <= tick for e in arrivals
                    ),
                }
            )
        # Independent arrival/service count, before service, unlimited pooled docks.
        counts = Counter(e["t"] for e in arrivals)
        backlog = peak_queue = 0
        for tick in range(old["horizon"]):
            backlog += counts[tick]
            peak_queue = max(peak_queue, backlog)
            backlog = max(0, backlog - 1)
        assert peak_queue - 1 == pressure["fifo_wait"]
        bound = feasibility_lower_bounds(old)
        row = {
            "split": split,
            "index": index,
            "old_hash": expected,
            "pressure": pressure,
            "destinations": destinations,
            "ideal_dock_peak": peak_queue,
            "dock_capacity": sum(
                n["queue_capacity"] for n in old["layout"]["nodes"] if n["kind"] == "INDUCT"
            ),
            "dock_and_inlet_capacity": sum(
                n["queue_capacity"] + segments[n["out"]]["length"]
                for n in old["layout"]["nodes"]
                if n["kind"] == "INDUCT"
            ),
            "bookings_moved_by_old_cap": moved,
            "bounds": bound,
            "necessary_verdict": feasibility_errors(old),
            "uncapped_necessary_verdict": feasibility_errors(raw),
        }
        rows.append(row)
        print(json.dumps(row, sort_keys=True), flush=True)
    return rows


def verify(old_hashes, surge_only=False):
    frozen = {(s, f, i): h for s, f, i, h in old_hashes}
    families = ("SURGE",) if surge_only else ("NOMINAL", "SURGE", "DISRUPT")
    rows = []
    module = importlib.import_module("conveyorbench.scenarios.generate")
    real_lint = module.lint
    candidates = Counter()
    rejections = Counter()

    def checked(scenario):
        errors = real_lint(scenario)
        candidates["all"] += 1
        for kind, prefix in [("necessary", "feasibility:"), ("design", "generated SURGE ")]:
            rejections[kind] += any(e.startswith(prefix) for e in errors)
        return errors

    with patch.object(module, "lint", checked):
        for split in ("dev", "hidden-id", "hidden-shift"):
            for family in families:
                candidates.clear()
                rejections.clear()
                for index in range(4000, 4030):
                    scenario = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
                    assert lint(scenario) == []
                record = {
                    "split": split,
                    "family": family,
                    "fresh_lint_passes": 30,
                    "candidates": candidates["all"],
                    "rejections": dict(rejections),
                }
                rows.append(record)
                print(json.dumps(record), flush=True)
    # Real byte hashes against the frozen parent, rather than checked-in files alone.
    comparisons = 0
    if not surge_only:
        for split in ("dev", "hidden-id", "hidden-shift"):
            for family in ("NOMINAL", "DISRUPT"):
                for index in range(1, 31):
                    scenario = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
                    assert digest(scenario) == frozen[split, family, index], (split, family, index)
                    comparisons += 1
    repeats = 0
    for split in ("dev", "hidden-id", "hidden-shift"):
        for family in families:
            args = {"key": DEV_KEY, "key_id": DEV_KEY_ID, "split": split, "index": 4999}
            assert canonical_json(generate(family, **args)) == canonical_json(generate(family, **args))
            repeats += 1
    return {"fresh": rows, "parent_identity_comparisons": comparisons, "repeat_pairs": repeats}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--old-hashes", type=Path)
    parser.add_argument("--surge-only", action="store_true", help="recheck SURGE after a SURGE-only change")
    args = parser.parse_args()
    result = {"old_nine": diagnosis()}
    if args.old_hashes or args.surge_only:
        result.update(
            verify(json.loads(args.old_hashes.read_text()) if args.old_hashes else [], args.surge_only)
        )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
