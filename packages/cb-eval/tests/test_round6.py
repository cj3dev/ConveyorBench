"""Crash attribution and isolated, audited timeout confirmations (no Docker)."""

import importlib
import json
import threading
from pathlib import Path

import pytest
from cb_eval import docker_episode as docker
from cb_eval.evaluate import evaluate

from .conftest import write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, _scenarios, fake_scorer


@pytest.mark.parametrize(
    ("status", "state", "oom", "memory", "pids", "exit_code", "expected"),
    [
        ("CONTROLLER_CRASH", "exited", True, 0, 0, "0", ("RESOURCE_LIMIT", "R_MEMORY")),
        ("CONTROLLER_CRASH", "exited", True, 0, 0, "251", ("RESOURCE_LIMIT", "R_MEMORY")),
        ("CONTROLLER_TIMEOUT", "running", False, 1, 1, "0", ("RESOURCE_LIMIT", "R_MEMORY")),
        ("CONTROLLER_TIMEOUT", "running", False, 0, 1, "0", ("RESOURCE_LIMIT", "R_PIDS")),
        ("CONTROLLER_CRASH", "exited", False, 0, 0, "251", ("RESOURCE_LIMIT", "R_PIDS")),
        ("CONTROLLER_CRASH", "exited", False, 0, 0, "1", ("CONTROLLER_CRASH", None)),
        ("CONTROLLER_TIMEOUT", "running", False, 0, 0, "251", ("CONTROLLER_TIMEOUT", None)),
        # Exited cgroups can already be gone; only Docker state/exit survive.
        ("CONTROLLER_CRASH", "exited", False, 1, 1, "1", ("CONTROLLER_CRASH", None)),
    ],
)
def test_resource_evidence_table(monkeypatch, status, state, oom, memory, pids, exit_code, expected):
    def counter(_, file, key):
        return memory if file == "memory.events" else pids

    monkeypatch.setattr(docker, "_cgroup_counter", counter)
    info = {"id": "fake", "status": state, "oom_killed": oom, "exit_code": exit_code}
    assert docker.classify_resource_limit(status, info, "MemoryError: fork refused") == expected


class ConfirmationProbe(FakeRunner):
    """Force two primary episodes to overlap; record overlaps at every entry."""

    def __init__(self, ids):
        super().__init__()
        self.ids = ids
        self.probe_lock = threading.Lock()
        self.active = 0
        self.confirmations = 0
        self.primary_max = 0
        self.confirmation_max = 0
        self.events = []
        self.second_started = threading.Event()
        self.release_second = threading.Event()

    def __call__(self, scenario, submission, **kwargs):
        label = Path(kwargs["replay_path"]).name
        confirmation = "timeout-rerun" in label
        primary = ".run0." in label
        with self.probe_lock:
            self.active += 1
            self.confirmations += confirmation
            if primary:
                self.primary_max = max(self.primary_max, self.active)
            if self.confirmations:
                self.confirmation_max = max(self.confirmation_max, self.active)
            self.events.append(("start", scenario.id, label))
        try:
            if primary and scenario.id == self.ids[0]:
                assert self.second_started.wait(10)
            elif primary and scenario.id == self.ids[1]:
                self.second_started.set()
                assert self.release_second.wait(10)
            if confirmation or (primary and scenario.id == self.ids[2]):
                self.release_second.set()
            return super().__call__(scenario, submission, **kwargs)
        finally:
            with self.probe_lock:
                self.events.append(("end", scenario.id, label))
                self.confirmations -= confirmation
                self.active -= 1


@pytest.mark.parametrize("phase", ["primary", "sample", "full-second-pass"])
def test_confirmations_are_serial_between_phases(tmp_path, scenario_dir, phase):
    paths = _scenarios(scenario_dir)
    ids = sorted(json.loads(p.read_text())["id"] for p in paths)
    runner = ConfirmationProbe(ids)
    if phase == "primary":
        runner.behaviour = {sid: ["timeout", "ok"] for sid in ids}
        sample = 3
    elif phase == "sample":
        runner.behaviour = {sid: ["ok", "timeout", "ok"] for sid in ids}
        sample = 3
    else:
        # A nondeterministic sampled scenario triggers a full second pass.
        runner.behaviour = {ids[0]: ["ok", "fg=0.9"]}
        runner.behaviour.update({sid: ["ok", "timeout", "ok"] for sid in ids[1:]})
        sample = 1
    evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        workers=2,
        determinism_sample=sample,
    )
    assert runner.primary_max == 2
    assert runner.confirmation_max == 1
    events = runner.events
    confirmation_starts = [
        (sid, label) for kind, sid, label in events if kind == "start" and "timeout-rerun" in label
    ]
    assert [sid for sid, _ in confirmation_starts] == sorted(sid for sid, _ in confirmation_starts)
    assert len(confirmation_starts) == (2 if phase == "full-second-pass" else 3)
    if phase == "primary":
        confirmation_ends = [
            i for i, (kind, _, label) in enumerate(events) if kind == "end" and "timeout-rerun" in label
        ]
        sample_starts = [
            i for i, (kind, _, label) in enumerate(events) if kind == "start" and ".run2." in label
        ]
        assert max(confirmation_ends) < min(sample_starts)


@pytest.mark.parametrize("second", ["ok", "timeout"])
def test_confirmation_manifest_audit_only(tmp_path, scenario_dir, monkeypatch, second):
    batch = importlib.import_module("cb_eval.evaluate")
    monkeypatch.setattr(batch.os, "getloadavg", lambda: (0.25, 0.5, 0.75))
    paths = _scenarios(scenario_dir)[:1]
    sid = json.loads(paths[0].read_text())["id"]
    runner = FakeRunner()
    runner.behaviour[sid] = ["timeout", second]

    def scorer(scenario, path, *, controller):
        result = fake_scorer(scenario, path, controller=controller)
        result["counts"]["source_run"] = Path(path).name
        return result

    result = evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=scorer,
        episode_runner=runner,
        determinism_sample=0,
    )[0]
    manifest = json.loads((tmp_path / "out/manifest.json").read_text())
    original, confirmation = manifest["runs"][sid]
    assert original["confirmation_audit"] is None
    audit = confirmation["confirmation_audit"]
    assert isinstance(audit["start_ms"], int) and isinstance(audit["end_ms"], int)
    assert 0 <= audit["start_ms"] <= audit["end_ms"]
    assert audit["loadavg"] == [0.25, 0.5, 0.75]
    assert all(isinstance(value, float) for value in audit["loadavg"])
    assert type(audit["other_episodes"]) is int and audit["other_episodes"] == 0
    assert audit["cpu_model"] is None or isinstance(audit["cpu_model"], str)
    assert confirmation["timing_path"] == f"{sid}.run0-timeout-rerun.json"
    assert not set(audit) & set(result)
    assert runner.calls[sid] == 2
    assert result["status"] == ("OK" if second == "ok" else "CONTROLLER_TIMEOUT")
    assert result["success"] == (second == "ok")
    scored_label = "run0-timeout-rerun" if second == "ok" else "run0"
    assert result["counts"]["source_run"] == f"{sid}.{scored_label}.cbr.jsonl.gz"


@pytest.mark.parametrize(
    "content,expected", [("model name\t: Test CPU\n", "Test CPU"), ("processor: 0\n", None), (None, None)]
)
def test_cpu_model_audit_fallback(monkeypatch, content, expected):
    batch = importlib.import_module("cb_eval.evaluate")

    def read_text(_):
        if content is None:
            raise OSError("no cpuinfo")
        return content

    monkeypatch.setattr(batch.Path, "read_text", read_text)
    assert batch._cpu_model() == expected


def test_confirmation_refuses_to_overlap_an_active_episode():
    batch = importlib.import_module("cb_eval.evaluate")
    evaluation = batch.Evaluation.__new__(batch.Evaluation)
    evaluation.episode_lock = threading.Lock()
    evaluation.active_episodes = 1
    with pytest.raises(RuntimeError, match="overlap 1 other episode"):
        evaluation._confirm_timeout(None, None)
