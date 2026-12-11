"""CLI: python -m cb_validator SCENARIO.json REPLAY.cbr.jsonl[.gz]

Prints the Result JSON on stdout. Exit 0 if the replay has no validator errors, else 2 (also for unreadable input).
"""

from __future__ import annotations

import json
import sys

from .score import score_file


def _no_nonfinite(c):
    raise ValueError(f"non-finite number {c}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m cb_validator SCENARIO.json REPLAY.cbr.jsonl[.gz]", file=sys.stderr)
        return 2
    try:
        with open(args[0], encoding="utf-8") as f:
            scenario = json.load(f, parse_constant=_no_nonfinite)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"cb_validator: cannot read input: {exc}", file=sys.stderr)
        return 2
    result = score_file(scenario, args[1])   # streams the replay; read errors become validator errors
    print(json.dumps(result, sort_keys=True))
    return 0 if not result["validator_errors"] else 2


if __name__ == "__main__":
    sys.exit(main())
