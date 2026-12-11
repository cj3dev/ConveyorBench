#!/usr/bin/env python3
"""Produce aborted engine replays (controller crash) as viewer test fixtures.

A controller that raises on its first or second step makes the runner end the episode through the engine's
own abort path (`Engine.abort("CONTROLLER_CRASH")`): a crash at tick 0 leaves a header and a footer and no
tick at all; a crash at tick 1 leaves one completed tick, the required final keyframe and the footer.
The replays are written by the engine's ReplayWriter, not by hand, so their hash chain is genuine.

Needs a Python with `conveyorbench` importable (any worktree's workspace .venv). Usage:

    PYTHONDONTWRITEBYTECODE=1 PYTHON_WITH_ENGINE tools/gen-aborted-fixtures.py SCENARIO.json [OUT_DIR]

OUT_DIR defaults to test-fixtures/ next to this tool's parent. Prints one line per replay.
"""

import json
import sys
import tempfile
from pathlib import Path

from conveyorbench.runner.local import run_episode

SUBMISSION_TOML = """api = "cb-ctrl/0.1"
task = "sorthub"
language = "python"
entry = "controller:Crasher"
name = "{name}"
"""

CONTROLLER_PY = """from conveyorbench.sdk import Controller


class Crasher(Controller):
    def step(self, obs):
        if obs.tick == {tick}:
            raise RuntimeError("deliberate controller crash at tick {tick}")
        return []
"""


def main(argv):
    if len(argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    scenario = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out_dir = Path(argv[2]) if len(argv) == 3 else Path(__file__).resolve().parent.parent / "test-fixtures"
    out_dir.mkdir(parents=True, exist_ok=True)
    for tick in (0, 1):
        name = f"crash-at-tick-{tick}"
        replay = out_dir / f"engine-aborted-{scenario['id']}-{name}.cbr.jsonl.gz"
        with tempfile.TemporaryDirectory(prefix="cb-crasher-") as tmp:
            submission = Path(tmp)
            (submission / "SUBMISSION.toml").write_text(SUBMISSION_TOML.format(name=name), encoding="utf-8")
            (submission / "controller.py").write_text(CONTROLLER_PY.format(tick=tick), encoding="utf-8")
            result = run_episode(scenario, submission, mode="subprocess", replay_path=str(replay))
        if result.status != "CONTROLLER_CRASH":
            print(f"{replay.name}: expected CONTROLLER_CRASH, got {result.status}", file=sys.stderr)
            return 1
        print(
            f"{replay.name}: status={result.status} ticks={result.summary['ticks']} bytes={replay.stat().st_size}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
