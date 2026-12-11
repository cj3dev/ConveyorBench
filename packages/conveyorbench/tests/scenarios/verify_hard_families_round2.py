"""Round-two public-key audit. Outputs summaries and hashes, never shift files.

Sample: dev 1..30 and hidden-shift 1000..1029, each family (180 scenarios).
Fresh: 3000..3029, each family and dev/hidden-id/hidden-shift (270 scenarios).
Run with the repo interpreter; --output writes the JSON evidence outside repo.
"""

import argparse
import hashlib
import importlib
import itertools
import json
import subprocess
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.fairness import halt_limits, max_window_union
from test_hard_families_round2 import FAULTS, exact_half_layout, independent_halts, unreachable


def digest(s):
    return hashlib.sha256(canonical_json(s)).hexdigest()


def example(s):
    halts = independent_halts(s)
    ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
    faults = [e for e in s["events"] if e["kind"] in FAULTS]
    active = faults + [e for e in s["events"] if e["kind"] == "LOCKOUT_START"]
    cut_details = []
    for a, b in halts:
        edges = sorted(
            {a, b} | {e["t"] for e in active if a < e["t"] < b} | {v for v in ends.values() if a < v < b}
        )
        cut_details.extend(
            [left, right, *unreachable(s["layout"], [e for e in active if e["t"] <= left < ends[e["event"]]])]
            for left, right in itertools.pairwise(edges)
        )
    return {
        "halts": halts,
        "cut_intervals": cut_details,
        "fault_durations": {e["event"]: ends[e["event"]] - e["t"] for e in faults},
        "fault_starts": {e["event"]: e["t"] for e in faults},
        "attempt": s["provenance"]["params"]["generation_attempt"],
    }


def verify():
    demand = importlib.import_module("conveyorbench.scenarios.demand")
    disruptions = importlib.import_module("conveyorbench.scenarios.disruptions")
    generator = importlib.import_module("conveyorbench.scenarios.generate")
    real_cap, real_bound = demand.cap_truck_bookings, disruptions.bound_induction_halts
    current = Counter()

    def cap(arrivals, layout):
        before = [(e["dest"], e["due_truck"]) for e in arrivals]
        result = real_cap(arrivals, layout)
        current["bookings_moved"] += result
        current["booking_cohort_caps_fired"] += len(
            {old for old, e in zip(before, arrivals) if old[1] != e["due_truck"]}
        )
        return result

    def bound(layout, events, base, horizon, rng):
        ends = {e.get("event"): e["t"] for e in events if e["kind"].endswith("_END")}
        before = {e["event"]: (e["t"], ends[e["event"]] - e["t"]) for e in events if e["kind"] in FAULTS}
        real_bound(layout, events, base, horizon, rng)
        ends = {e.get("event"): e["t"] for e in events if e["kind"].endswith("_END")}
        for e in events:
            if e["kind"] in FAULTS:
                old_start, old_duration = before[e["event"]]
                current["faults_shortened_by_halt_guard"] += ends[e["event"]] - e["t"] < old_duration
                current["fault_starts_moved"] += old_start != e["t"]

    def checked_lint(s):
        errors = lint(s)
        current["candidates"] += 1
        current["rejected_candidates"] += bool(errors)
        return errors

    records, hashes = [], []
    with (
        patch.object(demand, "cap_truck_bookings", cap),
        patch.object(disruptions, "bound_induction_halts", bound),
        patch.object(generator, "lint", checked_lint),
    ):
        for split, indices in (("dev", range(1, 31)), ("hidden-shift", range(1000, 1030))):
            for family in ("NOMINAL", "SURGE", "DISRUPT"):
                totals, durations = Counter(), Counter()
                for index in indices:
                    current.clear()
                    s = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
                    assert lint(s) == []
                    halts = independent_halts(s)
                    limit, window = halt_limits(s["layout"], s["provenance"]["params"]["base_rate"])
                    assert max_window_union(halts, window) <= limit
                    totals.update(current)
                    totals["accepted"] += 1
                    totals["accepted_halting_intervals"] += len(halts)
                    ends = {e.get("event"): e["t"] for e in s["events"] if e["kind"].endswith("_END")}
                    for e in s["events"]:
                        if e["kind"] in FAULTS and any(e["t"] < b and ends[e["event"]] > a for a, b in halts):
                            durations[ends[e["event"]] - e["t"]] += 1
                    hashes.append([split, family, index, digest(s)])
                record = {
                    "split": split,
                    "family": family,
                    **totals,
                    "halting_fault_duration_histogram": dict(sorted(durations.items())),
                }
                records.append(record)
                print(json.dumps(record, sort_keys=True), flush=True)
    fresh = 0
    for split in ("dev", "hidden-id", "hidden-shift"):
        for family in ("NOMINAL", "SURGE", "DISRUPT"):
            for index in range(3000, 3030):
                s = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
                assert lint(s) == []
                fresh += 1
            print(f"fresh {split}/{family}: 30 lint clean", flush=True)
    for family in ("NOMINAL", "SURGE", "DISRUPT"):
        for split in ("dev", "hidden-shift"):
            args = {"key": DEV_KEY, "key_id": DEV_KEY_ID, "split": split, "index": 1000}
            assert canonical_json(generate(family, **args)) == canonical_json(generate(family, **args))
    for family, ref in (("NOMINAL", "main"), ("SURGE", "2961cd6")):
        for index in range(1, 9):
            path = f"scenarios/dev/dev-{family.lower()}-{index:03d}.json"
            regenerated = (
                canonical_json(generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index)) + b"\n"
            )
            assert (
                regenerated
                == Path(path).read_bytes()
                == subprocess.check_output(["git", "show", f"{ref}:{path}"])
            )
    examples = {}
    for split, index in (("dev", 480), ("hidden-shift", 683), ("hidden-shift", 579)):
        examples[f"{split}:{index}"] = example(
            generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)
        )
    from conveyorbench.rng import KeyedRng
    from conveyorbench.scenarios.fairness import bound_induction_halts

    half = {
        "layout": exact_half_layout(),
        "events": [
            {"kind": "CHUTE_BLOCK_START", "event": "Half", "t": 50, "chute": "C2"},
            {"kind": "CHUTE_BLOCK_END", "event": "Half", "t": 389, "chute": "C2"},
        ],
    }
    bound_induction_halts(half["layout"], half["events"], 600, 1000, KeyedRng(DEV_KEY, "review-exact-half"))
    examples["exact-half"] = {"before_halt_ticks": 339, "after_halts": independent_halts(half)}
    return {
        "sample": records,
        "scenario_hashes": hashes,
        "fresh_lint_clean": fresh,
        "determinism_pairs": 6,
        "dev_byte_comparisons": {"NOMINAL_vs_main": 8, "SURGE_vs_2961cd6": 8},
        "reviewer_examples": examples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = verify()
    if args.output:
        args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, sort_keys=True), flush=True)
