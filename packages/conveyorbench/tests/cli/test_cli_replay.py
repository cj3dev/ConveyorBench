import json
from pathlib import Path

import pytest
from conveyorbench.cli.main import main
from conveyorbench.cli.replay import state_at
from conveyorbench.engine import Engine, ReplayWriter, load_scenario

ROOT = Path(__file__).resolve().parents[4]


def golden_replay(number, tmp_path):
    scenario_path = next(
        p
        for p in sorted((ROOT / "scenarios/golden").glob(f"G-{number:03d}-*.json"))
        if not p.name.endswith(".expect.json")
    )
    script = json.loads(scenario_path.with_suffix(".expect.json").read_text())["script"]
    path = tmp_path / f"{number}.cbr.jsonl.gz"
    writer = ReplayWriter(path)
    engine = Engine(load_scenario(scenario_path), controller_seed=1, replay=writer)
    obs = engine.reset()
    while obs is not None:
        obs = engine.step(script.get(str(obs["tick"]), []))
    return path, writer.records


def test_render_and_explain_merge_chain(tmp_path, capsys, monkeypatch):
    path, records = golden_replay(3, tmp_path)
    # Replay commands must work without calling any simulation methods.
    monkeypatch.setattr(Engine, "step", lambda *args: pytest.fail("re-simulation"))
    assert main(["render", str(path), "--tick", "3", "--around", "DV1"]) == 0
    output = capsys.readouterr().out
    assert "after tick 3" in output and "DV1" in output and "Legend" in output
    assert "item 1: s3[1]" in output and "item 2: s3[0]" in output
    assert "C_A: 0/10" in output
    assert main(["explain", str(path), "--item", "1"]) == 0
    output = capsys.readouterr().out
    for fact in ("t=0", "IN1", "t=2", "MERGE", "t=4", "DIVERT:ITEM", "s5", "ON_TIME", "t=8"):
        assert fact in output
    assert state_at(records, 9).locations == {}


def test_render_explain_hazmat(tmp_path, capsys):
    path, _ = golden_replay(15, tmp_path)
    assert main(["render", str(path), "--tick", "1"]) == 0
    output = capsys.readouterr().out
    assert "h=hazmat" in output and "item 1: s3[0] h" in output
    assert main(["explain", str(path), "--violation", "0"]) == 0
    output = capsys.readouterr().out
    for fact in ("S1_HAZMAT_ZONE", "t=1", "item 1", "s3", "DIVERT:TABLE", "Staff canteen bridge"):
        assert fact in output
    assert main(["explain", str(path), "--tick", "3"]) == 0
    output = capsys.readouterr().out
    assert "PASS" in output and "S1_HAZMAT_ZONE" in output and "s4" in output


@pytest.mark.parametrize("number", [3, 9, 10, 11, 15, 16])
def test_keyframe_and_deltas_agree(number, tmp_path):
    _, records = golden_replay(number, tmp_path)
    for frame in (r for r in records if r["type"] == "keyframe"):
        # Compare independently accumulated deltas with the keyframe restore path.
        deltas = [r for r in records if r["type"] != "keyframe"]
        a = state_at(deltas, frame["t"])
        b = state_at(records, frame["t"])
        assert a.locations == b.locations
        assert a.queues == b.queues
        assert a.bins == b.bins
        assert a.segment_status == b.segment_status
        assert a.node_status == b.node_status


def test_seek_uses_preceding_keyframe_then_deltas(tmp_path):
    scenario = json.loads((ROOT / "scenarios/golden/G-003-merge-chain.json").read_text())
    scenario["horizon"] = 65
    for truck in scenario["trucks"]:
        truck["departs_at"] = 64
    writer = ReplayWriter(None)
    engine = Engine(load_scenario(scenario), controller_seed=1, replay=writer)
    obs = engine.reset()
    while obs is not None:
        obs = engine.step([])
    # Tick 60 is reconstructable using frame 59 even if earlier deltas are absent.
    truncated = [r for r in writer.records if r["type"] != "tick" or r["t"] > 59]
    assert state_at(truncated, 60).locations
    assert state_at(truncated, 60).locations == state_at(writer.records, 60).locations


def test_wait_narrative_and_markers(tmp_path, capsys):
    path, records = golden_replay(8, tmp_path)
    assert main(["explain", str(path), "--item", "1"]) == 0
    assert "wait" in capsys.readouterr().out.lower()
    stop_tick = next(r["t"] for r in records if r["type"] == "tick" and r["st"])
    assert main(["render", str(path), "--tick", str(stop_tick)]) == 0
    assert "STOPPED" in capsys.readouterr().out


@pytest.mark.parametrize(
    "number,tick,status", [(9, 3, "STUCK(0)"), (10, 6, "FAULTED"), (16, 5, "LOCKED_OUT")]
)
def test_disruption_markers(number, tick, status, tmp_path, capsys):
    path, _ = golden_replay(number, tmp_path)
    assert main(["render", str(path), "--tick", str(tick)]) == 0
    assert status in capsys.readouterr().out


@pytest.mark.parametrize("selection", [["--tick", "999"], ["--item", "999"], ["--violation", "999"]])
def test_unknown_selection_is_error(selection, tmp_path, capsys):
    path, _ = golden_replay(3, tmp_path)
    assert main(["explain", str(path), *selection]) == 2
    assert capsys.readouterr().err
