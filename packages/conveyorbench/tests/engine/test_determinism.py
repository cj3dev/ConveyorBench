from __future__ import annotations

import json
import os
import subprocess
import sys

from conveyorbench.engine import Engine, load_scenario

from conftest import arrival, make_scenario


def fingerprint(raw):
    engine = Engine(load_scenario(raw), controller_seed=5)
    engine.reset()
    while not engine.done:
        engine.step([])
    return engine.summary()["fingerprint"]


def test_two_runs_identical_fingerprint():
    raw = make_scenario(horizon=20, events=[arrival(1), arrival(2, t=3)])
    assert fingerprint(raw) == fingerprint(raw)


def test_fingerprint_stable_across_pythonhashseed(tmp_path):
    scenario = tmp_path / "s.json"
    scenario.write_text(json.dumps(make_scenario(horizon=10, events=[arrival(1)])))
    script = f"""from conveyorbench.engine import Engine,load_scenario
e=Engine(load_scenario({str(scenario)!r}),controller_seed=5);e.reset()
while not e.done:e.step([])
print(e.summary()['fingerprint'])
"""
    values = []
    for seed in ("1", "99"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        values.append(subprocess.check_output([sys.executable, "-c", script], env=env, text=True).strip())
    assert values[0] == values[1]
