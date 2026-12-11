"""Replay failures, replay budgets and honest local execution claims."""

import pytest
from conveyorbench.runner import local

from .fakes import FakeEngine, FakeScenario
from .test_runner_failure_modes import submission


def test_plain_engine_oserror_never_earns_infra_retry(tmp_path):
    class Broken(FakeEngine):
        def step(self, actions):
            raise OSError("engine bug")

    sub = submission(
        tmp_path, "from conveyorbench.sdk import Controller\nclass TestController(Controller): pass"
    )
    result = local.run_episode(FakeScenario(), sub, engine_factory=Broken)
    assert result.status != "EVAL_INFRA_ERROR"
    assert result.error_code == "E_EVALUATOR"
    assert result.summary["flags"] == ["evaluator_disagreement"]


def test_log_memoryerror_is_not_resource_evidence(tmp_path):
    sub = submission(tmp_path, "raise RuntimeError('MemoryError')")
    result = local.run_episode(FakeScenario(), sub, engine_factory=FakeEngine)
    assert result.status == "CONTROLLER_CRASH"
    assert result.error_code == "P_EXITED"


def test_local_result_and_docstring_say_not_a_sandbox(tmp_path):
    sub = submission(
        tmp_path, "from conveyorbench.sdk import Controller\nclass TestController(Controller): pass"
    )
    result = local.run_episode(FakeScenario(), sub, engine_factory=FakeEngine)
    assert "not a sandbox" in local.__doc__
    assert "not a sandbox" in result.summary["execution_policy"]
    assert type(result.network_namespace) is bool


def test_trusted_replay_budget_aborts_with_scorable_footer(tmp_path, monkeypatch):
    from pathlib import Path

    from conveyorbench.engine import read_replay

    monkeypatch.setattr(local, "MAX_REPLAY_BYTES", 25000)
    sub = submission(
        tmp_path,
        "from conveyorbench.sdk import Controller\nclass TestController(Controller):\n def step(self, obs): return []",
    )
    root = Path(__file__).resolve().parents[4]
    path = tmp_path / "replay.gz"
    result = local.run_episode(
        root / "scenarios/dev/dev-nominal-001.json",
        sub,
        replay_path=str(path),
        limits={"reset_ms": 30000, "step_ms": 30000},
    )
    assert result.status == "RESOURCE_LIMIT"
    assert result.error_code == "R_REPLAY_BYTES"
    assert read_replay(path)[-1]["status"] == "RESOURCE_LIMIT"
    import json

    from cb_validator.score import score_file

    score = score_file(json.loads((root / "scenarios/dev/dev-nominal-001.json").read_text()), path)
    assert score["validator_errors"] == [], score["validator_errors"]


def test_replay_io_has_distinct_type(tmp_path):
    replay = local._make_replay_writer(str(tmp_path / "missing" / "replay"))
    with pytest.raises(local.ReplayWriteError):
        replay.write_header({"type": "header"})


def test_closed_end_pipe_keeps_completed_episode_ok(tmp_path, monkeypatch):
    original = local._send

    def send(fd, value, deadline, reader=None):
        if value["type"] == "end":
            raise local._ControllerCrash("controller closed input after last actions")
        return original(fd, value, deadline, reader)

    monkeypatch.setattr(local, "_send", send)
    sub = submission(
        tmp_path, "from conveyorbench.sdk import Controller\nclass TestController(Controller): pass"
    )
    result = local.run_episode(FakeScenario(), sub, engine_factory=FakeEngine)
    assert result.status == "OK"


def test_send_detects_exited_host_with_inherited_full_pipe():
    import os
    import time
    from types import SimpleNamespace

    from .test_hardening import watchdog

    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(write_fd, False)
        while True:
            try:
                os.write(write_fd, b"x" * 65536)
            except BlockingIOError:
                break
        reader = SimpleNamespace(logs={}, process=SimpleNamespace(poll=lambda: 0))
        with watchdog(1), pytest.raises(local._ControllerCrash):
            local.send_message(write_fd, {"type": "reset"}, time.monotonic() + 30, reader)
    finally:
        os.close(read_fd)
        os.close(write_fd)
