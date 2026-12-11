"""Behavioural drift tests: what the pack says the engine, SDK and evaluator do, checked by running them.

These complement test_task_bundle.py (constants, keys, presence) with executed probes: the note-cap
boundary, every checkpoint of the worked examples, eligibility versus physical outcomes, abort outcomes,
the SDK host's serialization, and the evaluator's budget, timeout confirmation and no-overlap rules.

Worked-example coverage: item positions, queues (incl. the single-dock shorthand), bin entries, the bin
column of example D, truck outcomes and the round-robin pointer column; range rows are expanded to every
tick. Not covered: prose-only cells (example A ticks 5-6, example E rows 6-8 and 10-13) and decision-source
annotations. The in-flight budget cut-off is exercised with the real local runner; its relabelling to
R_SUBMISSION_WALL lives in the Docker runner and is asserted from that source only.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
TASK = ROOT / "task"
TASK_MD = TASK / "TASK.md"
API_MD = TASK / "docs" / "api.md"
RULES_MD = TASK / "docs" / "rules.md"
GOLDEN = ROOT / "scenarios" / "golden"
EXAMPLES = {
    "A": "G-020-loop-livelock",
    "B": "G-001-merge-rr-pointer",
    "C": "G-007-divert-precedence",
    "D": "G-013-missort-manual",
    "E": "G-016-loto-s1",
}
POSITION = re.compile(r"`(\d+)@(\w+)\[(\d+)\]`")
QUEUE = re.compile(r"`q(?:\((\w+)\))?=\[([\d, ]*)\]`")
ENTERS_BIN = re.compile(r"(\d+) enters `(?:bin\()?(\w+)\)?`")
BIN_LIST = re.compile(r"`\[([\d, ]*)\]`")
OUTCOME = re.compile(
    r"((?:items?\s+)?\d+(?:,\s*\d+)*(?:\s+and\s+\d+)?)(?:\s+removed)?\s+`(ON_TIME|LATE|MANUAL)`"
)
TICK_RANGE = re.compile(r"^(\d+)(?:-(\d+))?$")
SECRET = b"task-pack-behaviour-test-secret!"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _ints(text: str) -> list[int]:
    return [int(x) for x in re.findall(r"\d+", text)]


def _run_script(scenario, script: dict[int, list], stop_before: int | None = None):
    """Run a golden (path or dict) under a tick script; optionally abort before `stop_before`."""
    from conveyorbench.engine import Engine, ReplayWriter, load_scenario

    writer = ReplayWriter(None)
    engine = Engine(load_scenario(scenario), controller_seed=0, replay=writer)
    obs = engine.reset()
    while obs is not None:
        if stop_before is not None and obs["tick"] == stop_before:
            engine.abort("CONTROLLER_CRASH")
            break
        obs = engine.step(script.get(obs["tick"], []))
    return writer.records, engine


def _example_section(example: str) -> str:
    rules = _text(RULES_MD)
    start = rules.index(f"### Example {example}:")
    section = rules[start:]
    nxt = section.find("\n### Example ", 1)
    return section if nxt < 0 else section[:nxt]


def _pointer_after(records: list[dict]) -> dict[int, dict[str, int]]:
    """Round-robin pointer per merge after each tick, derived from the replay's MERGE transfers."""
    header = records[0]
    segments = {s["id"]: s for s in header["layout"]["segments"]}
    nodes = {n["id"]: n for n in header["layout"]["nodes"]}
    pointer = {n["id"]: -1 for n in nodes.values() if n["kind"] == "MERGE"}
    after: dict[int, dict[str, int]] = {}
    for record in records:
        if record["type"] != "tick":
            continue
        for _item, source, target, detail in record["tx"]:
            if detail == "MERGE":
                merge = segments[target]["from"]
                pointer[merge] = nodes[merge]["in"].index(source)
        after[record["t"]] = dict(pointer)
    final = next(r for r in reversed(records) if r["type"] == "keyframe")["state"]["rr"]
    assert after[max(after)] == final, "pointer derivation must agree with the engine's final keyframe"
    return after


# --- note cap -----------------------------------------------------------------------------------


def test_note_cap_boundary_matches_docs():
    api = _text(API_MD)
    cap = int(re.search(r"at most (\d+) notes per tick", api).group(1))
    assert f"| notes | {cap} per tick" in _text(TASK_MD)
    notes = [{"op": "note", "text": f"n{i}"} for i in range(cap + 1)]
    records, _ = _run_script(GOLDEN / "G-018-action-errors.json", {0: notes[:cap], 1: notes})
    tick0 = next(r for r in records if r["type"] == "tick" and r["t"] == 0)
    tick1 = next(r for r in records if r["type"] == "tick" and r["t"] == 1)
    assert [index for index, _ in tick0["act"]["ok"]] == list(range(cap)) and tick0["act"]["rej"] == []
    assert [index for index, _ in tick1["act"]["ok"]] == list(range(cap))
    assert [(index, code) for index, code, _ in tick1["act"]["rej"]] == [(cap, "E_NOTE_LIMIT")]
    assert len(tick0["note"]) == cap and len(tick1["note"]) == cap


# --- worked examples: every stated checkpoint ----------------------------------------------------


@pytest.mark.parametrize("example,golden", sorted(EXAMPLES.items()))
def test_rules_worked_example_checkpoints_match_engine(example: str, golden: str):
    from conveyorbench.cli.replay import state_at

    expect = json.loads(_text(GOLDEN / f"{golden}.expect.json"))
    script = {int(tick): actions for tick, actions in expect.get("script", {}).items()}
    records, _ = _run_script(GOLDEN / expect["scenario"], script)
    header = records[0]
    nodes = {n["id"]: n for n in header["layout"]["nodes"]}
    chutes = {n for n, node in nodes.items() if node["kind"] == "CHUTE"}
    docks = [n for n, node in nodes.items() if node["kind"] == "INDUCT"]
    merges = [n for n, node in nodes.items() if node["kind"] == "MERGE"]
    pointers = _pointer_after(records)
    departures = {
        r["t"]: {item: outcome for _, _, loaded in r["dep"] for item, outcome in loaded}
        for r in records
        if r["type"] == "tick"
    }
    rows = [
        [c.strip() for c in line.strip().strip("|").split("|")]
        for line in _example_section(example).splitlines()
        if line.startswith("|")
    ]
    headers = next(cells for cells in rows if cells and cells[0].lower().startswith("after tick"))
    bin_columns = {i: m.group(1) for i, h in enumerate(headers) if (m := re.search(r"bin\((\w+)\)", h))}
    rr_column = next((i for i, h in enumerate(headers) if h.strip("`") == "rr"), None)
    checks = 0
    for cells in rows:
        span = TICK_RANGE.match(cells[0]) if cells else None
        if span is None:
            continue
        first, last = int(span.group(1)), int(span.group(2) or span.group(1))
        body = " ".join(cells[1:])
        for tick in range(first, last + 1):
            snapshot = state_at(records, tick)
            where = f"example {example}, after tick {tick}"
            for item, seg, slot in POSITION.findall(body):
                got = snapshot.locations.get(int(item))
                assert got == ("seg", seg, int(slot)), (
                    f"{where}: item {item} documented at {seg}[{slot}], engine {got}"
                )
                checks += 1
            for dock, items in QUEUE.findall(body):
                dock = dock or (docks[0] if len(docks) == 1 else None)
                assert dock is not None, f"{where}: shorthand queue in a multi-dock layout"
                assert snapshot.queues.get(dock) == _ints(items), (where, dock, snapshot.queues.get(dock))
                checks += 1
            for item, target in ENTERS_BIN.findall(body):
                if target in chutes:
                    assert snapshot.locations.get(int(item)) == ("bin", target, 0), (where, item, target)
                    checks += 1
            for column, chute in bin_columns.items():
                listed = BIN_LIST.search(cells[column]) if column < len(cells) else None
                if listed:
                    assert snapshot.bins.get(chute, []) == _ints(listed.group(1)), (
                        where,
                        chute,
                        snapshot.bins,
                    )
                    checks += 1
            for items, outcome in OUTCOME.findall(body):
                for item in _ints(items):
                    assert departures.get(tick, {}).get(item) == outcome, (
                        where,
                        item,
                        outcome,
                        departures.get(tick),
                    )
                    checks += 1
            if (
                rr_column is not None
                and rr_column < len(cells)
                and re.fullmatch(r"-?\d+", cells[rr_column].strip("`"))
            ):
                assert len(merges) == 1, f"example {example}: an rr column needs exactly one merge"
                documented = int(cells[rr_column].strip("`"))
                assert pointers[tick][merges[0]] == documented, (
                    f"{where}: rr documented {documented}, engine {pointers[tick][merges[0]]}"
                )
                checks += 1
    assert checks >= 12, f"example {example} states too few checkpoints ({checks})"


# --- eligibility is scoring, outcomes are physical ----------------------------------------------


def test_non_eligible_item_can_be_on_time_physically_but_not_in_scoring():
    from cb_validator.score import score

    raw = json.loads(_text(GOLDEN / "G-007-divert-precedence.json"))
    raw["trucks"].append({"dest": "D_A", "index": 1, "departs_at": raw["horizon"] + 3})
    raw["trucks"].sort(key=lambda t: (t["dest"], t["index"]))
    for event in raw["events"]:
        if event.get("item") == 1:
            event["due_truck"] = 1  # booked beyond the horizon: not eligible
    records, engine = _run_script(raw, {})
    loaded = {
        item: outcome
        for r in records
        if r["type"] == "tick"
        for _, _, lst in r["dep"]
        for item, outcome in lst
    }
    assert loaded[1] == "ON_TIME", "truck 0 loads the non-eligible item early"
    assert engine.summary()["counts"]["on_time"] == 2
    result = score(raw, records, controller="probe")
    assert result["validator_errors"] == []
    assert result["counts"]["eligible"] == {"EXPRESS": 0, "STANDARD": 3}
    assert result["counts"]["on_time"] == {"EXPRESS": 0, "STANDARD": 1}
    rules = _text(RULES_MD)
    assert "Eligibility is a scoring notion, not a physical one" in rules
    assert "Only eligible items can be on time" not in rules
    assert "the observation's `on_time` counter includes such deliveries" in _text(TASK_MD)


def test_abort_keeps_existing_outcomes_and_undelivers_the_rest():
    from cb_validator.score import score

    raw = json.loads(_text(GOLDEN / "G-013-missort-manual.json"))
    records, engine = _run_script(raw, {}, stop_before=3)
    assert engine.status == "CONTROLLER_CRASH" and records[-1]["type"] == "footer"
    result = score(raw, records, controller="probe")
    assert result["validator_errors"] == []
    assert result["counts"]["arrived"] == 2
    assert result["counts"]["missorted"] == 1, "item 1 stays MISSORTED through the abort"
    # Item 2 (arrived, outcome-less) plus items 3 and 4 (eligible, not yet arrived at the abort): scoring keeps
    # the whole scenario's eligible population in the denominator.
    assert result["counts"]["undelivered"] == 3, (
        "outcome-less eligible items, arrived or not, are UNDELIVERED"
    )
    for path in (TASK_MD, API_MD):
        text = _text(path)
        assert "has no outcome yet" in text and "keep that outcome" in text, path.name
        assert "would only have arrived after the abort" in text, path.name


# --- SDK host serialization ---------------------------------------------------------------------


class _AliveProcess:
    def poll(self):
        return None


def _round_trip(message: dict) -> dict:
    """What the engine side reads after the SDK host's own writer sent `message`."""
    from conveyorbench.runner.local import ProtocolReader, send_message

    read_fd, write_fd = os.pipe()
    try:
        send_message(write_fd, message, time.monotonic() + 5)
        return ProtocolReader(read_fd, _AliveProcess()).read(time.monotonic() + 5)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_sdk_host_return_shapes_and_serialization_match_api_doc():
    from conveyorbench.runner.local import _ProtocolError
    from conveyorbench.sdk import ops
    from conveyorbench.sdk.host import _actions_to_wire

    assert _actions_to_wire((ops.Note(text="t"),)) == [{"op": "note", "text": "t"}]
    assert _actions_to_wire({}) == [] and _actions_to_wire("") == []
    with pytest.raises(TypeError):
        _actions_to_wire(None)
    with pytest.raises(AttributeError):
        _actions_to_wire([object()])
    # Send-then-reject: the host serializes item=2**53 unchanged; the engine side rejects the line.
    unsafe = {
        "type": "actions",
        "tick": 0,
        "actions": _actions_to_wire([ops.Route(item=2**53, node="DV1", exit=0)]),
    }
    with pytest.raises(_ProtocolError) as rejected:
        _round_trip(unsafe)
    assert rejected.value.code == "P_INVALID_JSON"
    safe = {
        "type": "actions",
        "tick": 0,
        "actions": _actions_to_wire([ops.Route(item=2**53 - 1, node="DV1", exit=0)]),
    }
    assert _round_trip(safe) == safe
    api = _text(API_MD)
    for phrase in (
        "a tuple of actions works",
        "empty string becomes an empty action list",
        "`item=2**53`",
        "`P_INVALID_JSON`",
    ):
        assert phrase in api, phrase
    assert "The SDK host never produces these" not in api


# --- evaluator: budget, timeout confirmation, no overlap ---------------------------------------


_ABORTS = {  # scripted mode: (tick, status, error code)
    "timeout": (5, "CONTROLLER_TIMEOUT", "T_STEP"),
    "timeout-later": (8, "CONTROLLER_TIMEOUT", "T_STEP"),
    "crash": (5, "CONTROLLER_CRASH", "P_EXITED"),
}


class _ScriptedRunner:
    """The real engine in-process, scripted per (scenario, call index).

    Modes: "ok"; "timeout" (abort at tick 5 as CONTROLLER_TIMEOUT); "timeout-later" (the same decisions, abort
    at tick 8 as CONTROLLER_TIMEOUT); "crash" (abort at tick 5 as CONTROLLER_CRASH); "ok-different" (a note at
    tick 0, so the completed prefix differs from a timed-out run). `delay` seconds per tick make episodes overlap.
    """

    def __init__(self, plans: dict[str, list[str]], delay: float = 0.0) -> None:
        self.plans = plans
        self.delay = delay
        self.counts: dict[str, int] = {}
        self.limits: list[dict] = []
        self.events: list[tuple[str, str, int]] = []
        self.active = 0
        self.lock = threading.Lock()

    def __call__(self, scenario, submission, *, image, replay_path, controller_seed, limits):
        from conveyorbench.engine import Engine, ReplayWriter
        from conveyorbench.runner.local import EpisodeResult

        label = Path(replay_path).name
        with self.lock:
            index = self.counts.get(scenario.id, 0)
            self.counts[scenario.id] = index + 1
            self.limits.append(dict(limits))
            self.active += 1
            self.events.append(("start", label, self.active))
        try:
            plan = self.plans.get(scenario.id, [])
            mode = plan[index] if index < len(plan) else "ok"
            engine = Engine(
                scenario, controller_seed=controller_seed, limits=limits, replay=ReplayWriter(replay_path)
            )
            obs = engine.reset()
            ticks = 0
            while obs is not None:
                if self.delay:
                    time.sleep(self.delay)
                abort = _ABORTS.get(mode)
                if abort is not None and obs["tick"] == abort[0]:
                    engine.abort(abort[1])
                    return EpisodeResult(
                        abort[1], engine.summary(), str(replay_path), [1] * ticks, "", abort[2]
                    )
                actions = (
                    [{"op": "note", "text": "different"}]
                    if mode == "ok-different" and obs["tick"] == 0
                    else []
                )
                obs = engine.step(actions)
                ticks += 1
            return EpisodeResult("OK", engine.summary(), str(replay_path), [1] * ticks, "")
        finally:
            with self.lock:
                self.active -= 1
                self.events.append(("end", label, self.active))


def _golden_copy(tmp_path: Path, suffix: str) -> Path:
    raw = json.loads(_text(GOLDEN / "G-003-merge-chain.json"))
    raw["id"] = f"{raw['id']}-{suffix}"
    path = tmp_path / f"{raw['id']}.json"
    path.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return path


def _evaluation(
    tmp_path: Path, runner, *, wall_ms: int, submission: Path = TASK / "submission", limits=None, workers=2
):
    from cb_eval.evaluate import Evaluation
    from cb_validator.score import score_file

    return Evaluation(
        submission,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="unused-by-the-injected-runner",
        scorer=score_file,
        runner=runner,
        limits=limits,
        workers=workers,
        determinism_sample=0,
        manifest={"name": "probe"},
        hidden=True,
        submission_wall_ms=wall_ms,
        image_digest=None,
        startup_error=None,
    )


def test_bytecode_left_in_the_submission_is_reported_by_fb_check(tmp_path: Path):
    # TASK.md step 6: an agent's own tests can leave __pycache__ in submission/; cb check must say so, with the
    # remedy, while the dev kit's own runs leave nothing behind (runner tests pin the in-process path).
    from conveyorbench.cli.checking import inspect_submission

    submission = tmp_path / "submission"
    shutil.copytree(TASK / "submission", submission)
    inspect_submission(submission)
    (submission / "__pycache__").mkdir()
    (submission / "__pycache__" / "controller.cpython-312.pyc").write_bytes(b"\0")
    with pytest.raises(ValueError, match="remove __pycache__ directories and .pyc files before submitting"):
        inspect_submission(submission)
    text = _text(TASK_MD)
    assert "`cb check` reports them as errors, so delete them before your final check" in text
    assert "you need not clean them up" not in text


def test_evaluation_budget_numbers_match_evaluator_defaults():
    from cb_eval import evaluate as ev

    default_ms = inspect.signature(ev.evaluate).parameters["submission_wall_ms"].default
    assert default_ms == 120 * 600_000
    text = _text(TASK_MD)
    assert f"{default_ms:,} ms ({default_ms // 3_600_000} hours)" in text
    assert f"at most {'two' if ev.MAX_WORKERS == 2 else ev.MAX_WORKERS} episodes at a time" in text
    assert "`R_SUBMISSION_WALL`" in text and "`R_SUBMISSION_WALL`" in _text(API_MD)
    spec = _text(ROOT / "docs" / "spec" / "04-controller-api.md")
    assert f"{default_ms:,} ms" in spec and "at most two episodes at a time" in spec
    assert "| `R_SUBMISSION_WALL` | `RESOURCE_LIMIT` |" in spec


def test_episode_not_started_before_the_deadline_is_resource_limit_without_replay(tmp_path: Path):
    path = _golden_copy(tmp_path, "expired")
    runner = _ScriptedRunner({})
    evaluation = _evaluation(tmp_path, runner, wall_ms=60_000)
    evaluation.deadline = time.monotonic() - 1  # the budget ran out before this episode could start
    [result] = evaluation.evaluate([path])
    assert result["status"] == "RESOURCE_LIMIT" and result["success"] is False
    assert result["failed_objectives"] == ["status"] and result["validator_errors"] == []
    assert runner.counts == {}, "the controller is never launched"
    assert list((tmp_path / "out" / "replays").iterdir()) == []
    timing = json.loads((tmp_path / "out" / "timing" / f"{result['scenario_id']}.run0.json").read_text())
    assert timing["error_code"] == "R_SUBMISSION_WALL"


def test_running_episode_is_cut_off_when_the_budget_ends(tmp_path: Path):
    from cb_eval import docker_episode
    from conveyorbench.engine.replay import read_replay
    from conveyorbench.runner.local import run_episode

    sleepy = tmp_path / "sleepy"
    sleepy.mkdir()
    (sleepy / "SUBMISSION.toml").write_text(
        'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\nentry = "controller:Sleepy"\nname = "sleepy"\n'
    )
    (sleepy / "controller.py").write_text(
        "import time\nfrom conveyorbench.sdk import Controller\n\n\nclass Sleepy(Controller):\n"
        "    def step(self, obs):\n        time.sleep(1.0)\n        return []\n"
    )
    received: list[dict] = []

    def local_runner(scenario, submission, *, image, replay_path, controller_seed, limits):
        received.append(dict(limits))
        return run_episode(
            scenario,
            submission,
            mode="subprocess",
            replay_path=str(replay_path),
            controller_seed=controller_seed,
            limits=limits,
        )

    path = _golden_copy(tmp_path, "inflight")
    wall_ms = 4_000
    # The per-step limit must not expire before the budget does; the budget is what cuts the episode off.
    evaluation = _evaluation(
        tmp_path, local_runner, wall_ms=wall_ms, submission=sleepy, limits={"step_ms": 5_000}, workers=1
    )
    started = time.monotonic()
    [result] = evaluation.evaluate([path])
    elapsed = time.monotonic() - started
    sid = result["scenario_id"]
    assert received and received[0]["episode_ms"] <= wall_ms, (
        "the episode window is shrunk to the remaining budget"
    )
    assert elapsed < wall_ms / 1000 + 10, f"the episode was not cut off at the deadline ({elapsed:.1f} s)"
    timing = json.loads((tmp_path / "out" / "timing" / f"{sid}.run0.json").read_text())
    assert timing["status"] == "CONTROLLER_TIMEOUT" and timing["error_code"] == "T_EPISODE"
    footer = read_replay(tmp_path / "out" / "replays" / f"{sid}.run0.cbr.jsonl.gz")[-1]
    assert footer["type"] == "footer" and footer["status"] == "CONTROLLER_TIMEOUT"
    assert 0 <= footer["ticks"] < json.loads(path.read_text())["horizon"], (
        "only the completed ticks are recorded"
    )
    # The confirmation attempt comes after the deadline: not started, no replay, original timeout stands.
    rerun = json.loads((tmp_path / "out" / "timing" / f"{sid}.run0-timeout-rerun.json").read_text())
    assert rerun["error_code"] == "R_SUBMISSION_WALL"
    assert not (tmp_path / "out" / "replays" / f"{sid}.run0-timeout-rerun.cbr.jsonl.gz").exists()
    assert result["status"] == "CONTROLLER_TIMEOUT"
    # The official Docker runner relabels an in-flight cut-off (needs Docker to execute; asserted from source).
    docker_source = Path(docker_episode.__file__).read_text(encoding="utf-8")
    assert (
        'reader.error_code, reader.detail = "R_SUBMISSION_WALL", "submission wall-time budget exceeded"'
        in docker_source
    )
    assert "cut off at that moment and recorded as `RESOURCE_LIMIT` (`R_SUBMISSION_WALL`)" in _text(TASK_MD)


def test_timeout_confirmation_replaces_only_a_matching_prefix(tmp_path: Path):
    # Matching completion: the confirmation replaces the timeout (flag timing_sensitive); nothing else is re-run.
    path = _golden_copy(tmp_path, "match")
    sid = json.loads(path.read_text())["id"]
    runner = _ScriptedRunner({sid: ["timeout", "ok"]})
    [result] = _evaluation(tmp_path / "match", runner, wall_ms=600_000).evaluate([path])
    assert runner.counts == {sid: 2}, "exactly one confirmation and no determinism re-run"
    assert result["status"] == "OK", "a matching completion replaces the timeout"
    assert "timing_sensitive" in result["flags"] and "nondeterministic" not in result["flags"]
    manifest = json.loads((tmp_path / "match" / "out" / "manifest.json").read_text())
    primary, confirmation = manifest["runs"][sid]
    assert primary["confirmation_audit"] is None
    assert confirmation["confirmation_audit"]["other_episodes"] == 0
    # Mismatching completion: the timeout stands. The differing re-run is nondeterminism evidence, so the
    # evaluator runs the scenario once more (the full second pass) and flags it.
    path = _golden_copy(tmp_path, "mismatch")
    sid = json.loads(path.read_text())["id"]
    runner = _ScriptedRunner({sid: ["timeout", "ok-different", "ok-different"]})
    [result] = _evaluation(tmp_path / "mismatch", runner, wall_ms=600_000).evaluate([path])
    assert runner.counts == {sid: 3}
    assert result["status"] == "CONTROLLER_TIMEOUT", "a mismatching completion leaves the timeout"
    assert "timing_sensitive" not in result["flags"] and "nondeterministic" in result["flags"]
    text = _text(TASK_MD)
    assert "Timeouts are re-run once" in text
    assert "reproduces every tick the timed-out run had completed" in text
    assert "a second timeout at another tick is not nondeterminism" in text
    for stale in ("otherwise idle reference host", "that result is final"):
        assert stale not in text, stale


def test_a_different_timeout_tick_alone_is_not_nondeterminism(tmp_path: Path):
    # Same decisions, timeouts at ticks 5 and 8: compared on the 5 shared ticks only, so they agree. The
    # timeout stands, nothing is flagged and no second pass runs.
    path = _golden_copy(tmp_path, "later")
    sid = json.loads(path.read_text())["id"]
    runner = _ScriptedRunner({sid: ["timeout", "timeout-later"]})
    [result] = _evaluation(tmp_path / "later", runner, wall_ms=600_000).evaluate([path])
    assert runner.counts == {sid: 2}, "one confirmation, no second pass"
    assert result["status"] == "CONTROLLER_TIMEOUT"
    assert "nondeterministic" not in result["flags"]
    # A timeout at tick 8 got past the tick-5 crash of the other run: that differs. Second pass, flagged.
    path = _golden_copy(tmp_path, "crash")
    sid = json.loads(path.read_text())["id"]
    runner = _ScriptedRunner({sid: ["timeout-later", "crash"]})
    [result] = _evaluation(tmp_path / "crash", runner, wall_ms=600_000).evaluate([path])
    assert runner.counts == {sid: 3}, "the confirmation, then the full second pass"
    assert result["status"] in {"CONTROLLER_TIMEOUT", "CONTROLLER_CRASH"}
    assert "nondeterministic" in result["flags"]
    text = _text(TASK_MD)
    for phrase in (
        "a different timeout tick alone is not nondeterminism",
        "a timed-out run that got further than a run that crashed",
        "(`EVAL_INFRA_ERROR`) are never compared or scored against you",
    ):
        assert phrase in text, phrase


def test_timeout_confirmations_never_overlap_another_episode(tmp_path: Path):
    paths = [_golden_copy(tmp_path, f"c{i}") for i in range(3)]
    ids = [json.loads(p.read_text())["id"] for p in paths]
    runner = _ScriptedRunner({sid: ["timeout", "ok"] for sid in ids}, delay=0.1)
    evaluation = _evaluation(tmp_path, runner, wall_ms=600_000, workers=2)
    evaluation.evaluate(paths)
    events = runner.events
    primary_starts = [
        (i, active) for i, (kind, label, active) in enumerate(events) if kind == "start" and ".run0." in label
    ]
    confirmation_starts = [
        (i, active)
        for i, (kind, label, active) in enumerate(events)
        if kind == "start" and "timeout-rerun" in label
    ]
    assert max(active for _, active in primary_starts) == 2, "primary episodes did overlap (two workers)"
    assert len(confirmation_starts) == 3
    assert all(active == 1 for _, active in confirmation_starts), "a confirmation ran beside another episode"
    last_primary_end = max(
        i for i, (kind, label, _) in enumerate(events) if kind == "end" and ".run0." in label
    )
    assert last_primary_end < min(i for i, _ in confirmation_starts), (
        "confirmations start only after the phase drained"
    )
    assert "while no other episode of the evaluation runs" in _text(TASK_MD)
