#!/usr/bin/env python3
"""Validate every record of an cbr/0.2 replay (plain or .gz) against schemas/conveyorbench-0.1.schema.json.

Dev tool for fixture generation; needs the workspace .venv (jsonschema). Usage:
    ../.venv/bin/python tools/validate-replay.py REPLAY [SCENARIO.json]
"""
import gzip
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

here = Path(__file__).resolve().parent
schema = json.loads((here / "../../schemas/conveyorbench-0.1.schema.json").read_text())
records = Draft202012Validator({"$ref": "#/$defs/ReplayRecord", "$defs": schema["$defs"]})
scenario_v = Draft202012Validator({"$ref": "#/$defs/Scenario", "$defs": schema["$defs"]})


def main(argv):
    path = Path(argv[1])
    opener = gzip.open if path.suffix == ".gz" else open
    errors = 0
    counts = {}
    with opener(path, "rt", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            rec = json.loads(line)
            counts[rec["type"]] = counts.get(rec["type"], 0) + 1
            for err in records.iter_errors(rec):
                errors += 1
                if errors <= 10:
                    print(f"line {lineno} ({rec['type']} t={rec.get('t')}): {err.message[:300]} at {list(err.absolute_path)}")
    if len(argv) > 2:
        scen = json.loads(Path(argv[2]).read_text())
        for err in scenario_v.iter_errors(scen):
            errors += 1
            if errors <= 10:
                print(f"scenario: {err.message[:300]} at {list(err.absolute_path)}")
    print(f"records={counts} errors={errors}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
