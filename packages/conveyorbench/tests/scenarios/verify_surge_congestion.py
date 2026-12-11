"""Public-key SURGE audit (rounds 4-6); save hashes and diagnostics, never shift instances."""

import argparse
import hashlib
import importlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.feasibility import (
    _departure_capacity_losses,
    feasibility_lower_bounds,
)
from conveyorbench.scenarios.surge import merge_misses, surge_pressure

ROOT = Path(__file__).resolve().parents[4]
SPLITS = ("dev", "hidden-id", "hidden-shift")
FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")


def draw(split, family, index):
    return generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, split=split, index=index)


def digest(scenario):
    return hashlib.sha256(canonical_json(scenario)).hexdigest()


def single_chute_losses(scenario):
    """Optimistic departure matching when only one bin per destination is used.

    This is a capability diagnostic, never an acceptance condition. Keep every
    truck and ignore travel and contention, exactly as in the necessary bound.
    """
    nodes = {}
    seen = set()
    for node in scenario["layout"]["nodes"]:
        if node["kind"] == "CHUTE":
            if node["dest"] in seen:
                continue
            seen.add(node["dest"])
            nodes[node["id"]] = node
    arrivals = [e for e in scenario["events"] if e["kind"] == "ARRIVAL"]
    trucks = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    return _departure_capacity_losses(nodes, arrivals, trucks, scenario["horizon"])


def run(output, frozen_path):
    result = {"fresh": [], "sample": [], "sample_candidates": [], "repeat_pairs": 0, "identity_pairs": 0}
    module = importlib.import_module("conveyorbench.scenarios.generate")
    real_lint = module.lint
    counts = Counter()

    def checked(scenario):
        errors = real_lint(scenario)
        counts["candidates"] += 1
        counts["lint_passes"] += not errors
        counts["necessary_rejections"] += any(e.startswith("feasibility:") for e in errors)
        counts["design_rejections"] += any(e.startswith("generated SURGE ") for e in errors)
        merge = "generated SURGE merge deadline guard exceeded"
        counts["merge_rejections"] += merge in errors
        counts["merge_only_rejections"] += bool(errors) and all(e == merge for e in errors)
        return errors

    def save():
        output.write_text(json.dumps(result, indent=2) + "\n")

    with patch.object(module, "lint", checked):
        for split in SPLITS:
            for family in FAMILIES:
                counts.clear()
                for index in range(5000, 5030):
                    draw(split, family, index)
                assert counts["lint_passes"] == 30
                row = {"split": split, "family": family, "fresh_lint_passes": 30, **counts}
                result["fresh"].append(row)
                print(json.dumps(row), flush=True)
                save()
        for split in ("dev", "hidden-shift"):
            counts.clear()
            for index in range(1, 31):
                scenario = draw(split, "SURGE", index)
                result["sample"].append(
                    {
                        "split": split,
                        "index": index,
                        "hash": digest(scenario),
                        "attempt": scenario["provenance"]["params"]["generation_attempt"],
                        "pressure": surge_pressure(scenario),
                        "merge": merge_misses(scenario),
                        "necessary_bounds": feasibility_lower_bounds(scenario),
                        "single_chute_departure_losses": single_chute_losses(scenario),
                    }
                )
                save()
            assert counts["lint_passes"] == 30
            summary = {"sample_split": split, **counts}
            result["sample_candidates"].append(summary)
            print(json.dumps(summary), flush=True)
            save()

    frozen = {(s, f, i): h for s, f, i, h in json.loads(frozen_path.read_text())}
    for split in SPLITS:
        for family in ("NOMINAL", "DISRUPT"):
            for index in range(1, 31):
                assert digest(draw(split, family, index)) == frozen[split, family, index]
                result["identity_pairs"] += 1
            print(f"{split} {family}: 30/30 frozen round-two identities", flush=True)
            save()

    for split in SPLITS:
        for family in FAMILIES:
            assert canonical_json(draw(split, family, 5999)) == canonical_json(draw(split, family, 5999))
            result["repeat_pairs"] += 1
    code = (
        "from conveyorbench.scenarios import generate; "
        "from conveyorbench.scenarios.devset import DEV_KEY,DEV_KEY_ID; "
        "from conveyorbench.canon import canonical_json; import hashlib; "
        "print([(s,f,hashlib.sha256(canonical_json(generate(f,key=DEV_KEY,"
        "key_id=DEV_KEY_ID,split=s,index=5999))).hexdigest()) "
        "for s in ('dev','hidden-id','hidden-shift') "
        "for f in ('NOMINAL','SURGE','DISRUPT')])"
    )
    outputs = [
        subprocess.check_output(
            [sys.executable, "-B", "-c", code], cwd=ROOT, env=dict(os.environ, PYTHONHASHSEED=seed)
        )
        for seed in ("1", "41")
    ]
    assert outputs[0] == outputs[1]
    result["cross_process_pairs"] = 9
    pairs = 0
    for family, refs in (
        ("NOMINAL", ("main",)),
        ("DISRUPT", ("707e79e", "46093b5", "20f1b87", "0b251a6")),
        ("SURGE", ("0b251a6",)),
    ):
        for ref in refs:
            for index in range(1, 9):
                path = f"scenarios/dev/dev-{family.lower()}-{index:03d}.json"
                assert (ROOT / path).read_bytes() == subprocess.check_output(["git", "show", f"{ref}:{path}"])
                pairs += 1
    result["dev_file_identity_pairs"] = pairs
    save()
    print(
        f"PASS: 270 fresh lint, 60 sample bounds, 180 frozen identities, 18 repeat pairs, {pairs} dev bytes",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--frozen-hashes", required=True, type=Path)
    args = parser.parse_args()
    run(args.output, args.frozen_hashes)
