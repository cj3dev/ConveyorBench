"""Docker episode runner: hardened command line, status mapping, container cleanup (X4)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from cb_eval.docker_episode import (
    HARDENING,
    OWNER_LABEL,
    classify_resource_limit,
    docker_command,
    owner_identity,
    run_docker_episode,
)
from cb_eval.importer import import_submission

from .conftest import write_submission

SMALL_LIMITS = {"reset_ms": 20000, "step_ms": 400, "episode_ms": 60000}


def test_docker_command_uses_protocol_safe_pid1_supervisor() -> None:
    cmd = docker_command(Path("/imports/abc"), "img:1", "cb-ctrl-x")
    assert cmd[cmd.index("--log-driver") + 1] == "none"
    assert cmd[:5] == ["docker", "run", "-i", "--name", "cb-ctrl-x"]
    assert cmd[5 : 5 + len(HARDENING)] == list(HARDENING)
    assert "--network none" in " ".join(cmd)
    assert "--read-only" in cmd
    assert cmd.count("-v") == 1
    assert "--tmpfs /tmp:rw,noexec,nosuid,size=64m" in " ".join(cmd)
    assert "--cap-drop ALL" in " ".join(cmd)
    assert "--security-opt no-new-privileges" in " ".join(cmd)
    assert "--pids-limit 64" in " ".join(cmd)
    assert "--memory 1g --memory-swap 1g --cpus 1 --user 65534:65534" in " ".join(cmd)
    assert "--init" not in cmd  # sdk.container owns PID 1 and the container lifetime
    assert cmd[-11:] == [
        "-v",
        "/imports/abc:/submission:ro",
        "img:1",
        "python",
        "-P",
        "-s",
        "-m",
        "conveyorbench.sdk.container",
        "--submission",
        "/submission",
        "--stdio",
    ]
    assert "--rm" not in cmd  # replaced by an explicit kill + rm so the OOM state can be inspected


def test_classify_resource_limit_rules() -> None:
    assert classify_resource_limit("OK", None, "") == ("OK", None)
    assert classify_resource_limit("PROTOCOL_ERROR", {"id": "x", "oom_killed": True}, "") == (
        "PROTOCOL_ERROR",
        None,
    )
    assert classify_resource_limit("CONTROLLER_CRASH", {"id": "nope", "oom_killed": True}, "") == (
        "RESOURCE_LIMIT",
        "R_MEMORY",
    )
    assert classify_resource_limit("CONTROLLER_CRASH", {"id": "nope", "oom_killed": False}, "") == (
        "CONTROLLER_CRASH",
        None,
    )
    traceback = "Traceback...\nBlockingIOError: [Errno 11] Resource temporarily unavailable\n"
    assert classify_resource_limit("CONTROLLER_CRASH", None, traceback) == ("CONTROLLER_CRASH", None)
    assert classify_resource_limit("CONTROLLER_TIMEOUT", None, "") == ("CONTROLLER_TIMEOUT", None)


def _containers() -> set[str]:
    """Controller containers started by THIS process.

    Other evaluations may share the daemon; their containers come and go while a test runs.
    """
    done = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            "name=cb-ctrl-",
            "--filter",
            f"label={OWNER_LABEL}={owner_identity()}",
            "--format",
            "{{.Names}}",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return set(done.stdout.split())


@pytest.mark.docker
def test_happy_path_in_container(tmp_path: Path, controller_image: str, scenario_dir: Path) -> None:
    src = write_submission(
        tmp_path / "src",
        """
        import numpy, networkx
        from conveyorbench.sdk import Controller, ops

        class TestController(Controller):
            def reset(self, info):
                self.seed = info.controller_seed
            def step(self, obs):
                if obs.tick == 0:
                    return [ops.Note(f"numpy {numpy.__version__} seed {self.seed}")]
                return []
        """,
    )
    imported = import_submission(src, tmp_path / "imports")
    before = _containers()
    replay = tmp_path / "replay.cbr.jsonl.gz"
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        image=controller_image,
        replay_path=replay,
        limits=SMALL_LIMITS,
    )
    assert result.status == "OK", result.log_tail
    assert result.summary["status"] == "OK" and result.summary["ticks"] == 240
    assert len(result.timing_ms) == 240
    assert replay.exists()
    assert _containers() == before, "container must be removed on exit"


@pytest.mark.docker
@pytest.mark.parametrize(
    ("body", "expected", "limit_seconds"),
    [
        (
            """
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    if obs.tick == 5:
                        raise RuntimeError("boom at tick 5")
                    return []
            """,
            "CONTROLLER_CRASH",
            1,
        ),
        (
            """
            import time
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    if obs.tick == 3:
                        time.sleep(5)
                    return []
            """,
            "CONTROLLER_TIMEOUT",
            0.4,
        ),
        (
            """
            import os
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    os.write(4, b'{garbage\\n')
                    return []
            """,
            "PROTOCOL_ERROR",
            0.4,
        ),
    ],
    ids=["raise", "sleep", "garbage-on-protocol-fd"],
)
def test_fatal_statuses_in_container(
    tmp_path: Path, controller_image: str, scenario_dir: Path, body: str, expected: str, limit_seconds: float
) -> None:
    imported = import_submission(write_submission(tmp_path / "src", body), tmp_path / "imports")
    before = _containers()
    started = time.monotonic()
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, image=controller_image, limits=SMALL_LIMITS
    )
    elapsed = time.monotonic() - started
    assert result.status == expected, result.log_tail
    if expected == "CONTROLLER_CRASH":
        assert result.error_code == "P_EXITED"
    assert result.summary["status"] == expected
    assert elapsed < limit_seconds + 20  # container start + kill included
    assert _containers() == before


@pytest.mark.docker
def test_missing_image_is_an_infra_error(tmp_path: Path, controller_image: str, scenario_dir: Path) -> None:
    body = """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            pass
        """
    imported = import_submission(write_submission(tmp_path / "src", body), tmp_path / "imports")
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        image="conveyorbench/does-not-exist:0.0",
        limits=SMALL_LIMITS,
    )
    assert result.status == "EVAL_INFRA_ERROR", result.log_tail
    assert "infra_error" in result.summary


@pytest.mark.docker
def test_stderr_is_captured_and_capped_at_1mib(
    tmp_path: Path, controller_image: str, scenario_dir: Path
) -> None:
    body = """
        import sys
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs):
                if obs.tick < 3:
                    sys.stderr.write("E" * 1_000_000 + "\\n")
                    print("P" * 1_000_000)
                return []
        """
    imported = import_submission(write_submission(tmp_path / "src", body), tmp_path / "imports")
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, image=controller_image, limits=SMALL_LIMITS
    )
    assert result.status == "OK", result.log_tail[-300:]
    assert 0 < len(result.log_tail.encode()) <= 4096


@pytest.mark.docker
def test_container_that_never_reads_protocol_times_out(tmp_path, controller_image, scenario_dir):
    import json

    raw = json.loads((scenario_dir / "dev-nominal-001-h240.json").read_text())
    # Legal large layout metadata guarantees the reset exceeds the pipe capacity.
    raw["layout"]["segments"][0]["path"] = [[0, 0]] * 150_000
    body = """
        import json, os, threading, time
        def reply():
            os.write(4, b'{"type":"ready","protocol":"cb-ctrl/0.1"}\\n')
            tick = 0
            while True:
                time.sleep(0.05)
                os.write(4, json.dumps({'type': 'actions', 'tick': tick, 'actions': []}).encode() + b'\\n')
                tick += 1
        threading.Thread(target=reply, daemon=True).start()
        time.sleep(120)
    """
    imported = import_submission(write_submission(tmp_path / "src", body), tmp_path / "imports")
    before = _containers()
    result = run_docker_episode(
        raw, imported.path, image=controller_image, limits={"reset_ms": 10000, "episode_ms": 10000}
    )
    assert result.status == "CONTROLLER_TIMEOUT", result.log_tail
    assert result.error_code == "T_EPISODE"
    assert _containers() == before


@pytest.mark.docker
def test_container_bootstrap_isolated_and_logs_bounded(tmp_path, controller_image, scenario_dir):
    body = """
        import os, sys
        from conveyorbench.sdk import Controller
        from conveyorbench.sdk.types import Observation
        os.write(1, b'RAW-IMPORT-LOG\\n')
        class TestController(Controller):
            def reset(self, info):
                assert sys.flags.safe_path and sys.flags.no_user_site
                assert os.environ['PYTHONHASHSEED'] == '0'
                assert os.environ['HOME'] == os.getcwd()
            def step(self, obs):
                if obs.tick == 0:
                    for _ in range(50):
                        os.write(1, b'x' * 1_000_000)
                return []
    """
    src = write_submission(tmp_path / "src", body)
    for module in ("json", "tomllib"):
        (src / f"{module}.py").write_text("raise RuntimeError('HOST SHADOWED')")
    imported = import_submission(src, tmp_path / "imports")
    before = _containers()
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        image=controller_image,
        limits=SMALL_LIMITS | {"step_ms": 10000},
    )
    assert result.status == "OK", result.log_tail
    assert result.log_bytes["stderr"] <= 1024 * 1024
    assert result.log_dropped_bytes["stderr"] > 48_000_000
    assert _containers() == before


@pytest.mark.docker
def test_started_controller_exit125_before_ready_is_failure(tmp_path, controller_image, scenario_dir):
    imported = import_submission(
        write_submission(tmp_path / "src", "import os; os._exit(125)"), tmp_path / "imports"
    )
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, image=controller_image, limits=SMALL_LIMITS
    )
    assert result.status == "CONTROLLER_CRASH"
    assert result.error_code == "P_EXITED"


@pytest.mark.docker
@pytest.mark.parametrize(
    ("budget", "code"),
    [("MAX_EPISODE_ACTION_BYTES", "R_ACTION_BYTES"), ("MAX_EPISODE_ACTIONS", "R_ACTION_COUNT")],
)
def test_controller_action_budget_is_terminal_with_scorable_footer(
    tmp_path, controller_image, scenario_dir, monkeypatch, budget, code
):
    from conveyorbench.engine import read_replay
    from conveyorbench.runner import local

    monkeypatch.setattr(local, budget, 100)
    src = write_submission(
        tmp_path / "src",
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): return [{'op': 'unroute', 'item': 1}] * 20
    """,
    )
    imported = import_submission(src, tmp_path / "imports")
    replay = tmp_path / "budget.cbr.jsonl.gz"
    before = _containers()
    result = run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        image=controller_image,
        limits=SMALL_LIMITS,
        replay_path=replay,
    )
    assert result.status == result.summary["status"] == "RESOURCE_LIMIT"
    assert result.error_code == code
    assert read_replay(replay)[-1]["status"] == "RESOURCE_LIMIT"
    assert _containers() == before
