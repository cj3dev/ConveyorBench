"""Public-key fairness audit; prints summaries, never saves shift instances.

Run from repository root with the repository interpreter. Sample indices are
1000..1029; independent lint-acceptance indices are 2000..2029 in all 3 splits.
"""

import hashlib
import importlib
import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.fairness import halting_intervals


def verify():
    demand = importlib.import_module("conveyorbench.scenarios.demand")
    disrupt = importlib.import_module("conveyorbench.scenarios.disruptions")
    generator = importlib.import_module("conveyorbench.scenarios.generate")
    original_cap, original_halt = demand.cap_truck_bookings, disrupt.bound_induction_halts
    current = Counter()
    records = []

    def cap(arrivals, layout):
        before = [(e["dest"], e["due_truck"]) for e in arrivals]
        result = original_cap(arrivals, layout)
        current["bookings_moved"] += result
        current["truck_caps_fired"] += len(
            {old for old, e in zip(before, arrivals) if old[1] != e["due_truck"]}
        )
        return result

    def halt(layout, events, base, horizon, rng):
        before = {e["event"]: e["t"] for e in events if e["kind"].endswith("_END")}
        starts = {e["event"]: e["t"] for e in events if e["kind"].endswith("_START")}
        original_halt(layout, events, base, horizon, rng)
        current["halting_events"] += len(halting_intervals(layout, events))
        after = {e["event"]: e["t"] for e in events if e["kind"].endswith("_END")}
        for e in events:
            if e["kind"].endswith("_START"):
                current["halt_duration_caps_fired"] += (
                    after[e["event"]] - e["t"] < before[e["event"]] - starts[e["event"]]
                )
                current["halt_starts_moved"] += e["t"] != starts[e["event"]]

    def checked_lint(s):
        errors = lint(s)
        current["candidates"] += 1
        if errors:
            current["rejected_candidates"] += 1
        return errors

    with (
        patch.object(demand, "cap_truck_bookings", cap),
        patch.object(disrupt, "bound_induction_halts", halt),
        patch.object(generator, "lint", checked_lint),
    ):
        for split in ("dev", "hidden-shift"):
            for family in ("NOMINAL", "SURGE", "DISRUPT"):
                totals, accepted = Counter(), Counter()
                for index in range(1000, 1030):
                    current.clear()
                    s = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split)
                    assert lint(s) == []
                    totals.update(current)
                    accepted["scenarios_requiring_retry"] += (
                        s["provenance"]["params"]["generation_attempt"] > 0
                    )
                    # Keep only summary hashes; no materialized shift files.
                    accepted["accepted_scenarios"] += 1
                record = {"split": split, "family": family, **dict(totals), **dict(accepted)}
                records.append(record)
                print(json.dumps(record, sort_keys=True), flush=True)
    fresh = 0
    for split in ("dev", "hidden-id", "hidden-shift"):
        for family in ("NOMINAL", "SURGE", "DISRUPT"):
            for index in range(2000, 2030):
                s = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index, split=split)
                assert lint(s) == []
                fresh += 1
            print(f"fresh lint clean: {split}/{family} 30", flush=True)
    for family in ("NOMINAL", "SURGE", "DISRUPT"):
        for split in ("dev", "hidden-shift"):
            a = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=1000, split=split)
            b = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=1000, split=split)
            assert canonical_json(a) == canonical_json(b)
    nominal = {}
    for index in range(1, 9):
        path = Path(f"scenarios/dev/dev-nominal-{index:03d}.json")
        s = generate("NOMINAL", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
        assert canonical_json(s) + b"\n" == path.read_bytes()
        nominal[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    print(
        json.dumps(
            {
                "sample": records,
                "fresh_lint_clean": fresh,
                "determinism_pairs": 6,
                "nominal_file_hashes": nominal,
            },
            sort_keys=True,
        ),
        flush=True,
    )


def verify_safe_static():
    """Optional difficulty check; the two private references are never loaded."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "baselines"))
    from cb_validator.score import score
    from helpers import drive, new_controller

    counts = Counter()
    for index in range(1000, 1030):
        scenario = generate("DISRUPT", key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
        episode = drive(scenario, new_controller("safe_static"))
        result = score(scenario, episode.engine.replay.records, controller="safe_static")
        assert not result["validator_errors"], result["validator_errors"]
        counts["runs"] += 1
        counts["success"] += result["success"]
        print(
            json.dumps(
                {"index": index, "success": result["success"], "failures": result["failed_objectives"]}
            ),
            flush=True,
        )
    print(json.dumps(dict(counts)), flush=True)


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--safe-static"]:
        verify_safe_static()
    else:
        verify()
