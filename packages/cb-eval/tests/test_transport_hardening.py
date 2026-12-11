"""Exercise the Docker driver with a real stdio host, without a Docker daemon."""

import sys

import pytest
from cb_eval import docker_episode

from .conftest import write_submission


@pytest.fixture(autouse=True)
def image_preflight(monkeypatch):
    monkeypatch.setattr(docker_episode, "_image_available", lambda *a: True)


@pytest.mark.parametrize("oom", [False, True])
def test_stdio_driver_keeps_fatal_code_and_resource_reason(tmp_path, scenario_dir, monkeypatch, oom):
    src = write_submission(
        tmp_path / "src",
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): raise RuntimeError('controller boom')
    """,
    )
    monkeypatch.setattr(
        docker_episode,
        "docker_command",
        lambda *a: [
            sys.executable,
            "-P",
            "-s",
            "-m",
            "conveyorbench.sdk.host",
            "--submission",
            str(src),
            "--stdio",
        ],
    )
    monkeypatch.setattr(
        docker_episode,
        "_inspect",
        lambda *a: {"id": "no-such-cgroup", "status": "exited", "oom_killed": oom, "exit_code": "1"},
    )
    removed = []
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: removed.append(a))
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        src,
        limits={"reset_ms": 5000, "step_ms": 2000, "episode_ms": 15000},
    )
    assert result.status == ("RESOURCE_LIMIT" if oom else "CONTROLLER_CRASH")
    assert result.error_code == ("R_MEMORY" if oom else "P_EXITED")
    assert result.detail
    assert "controller boom" in result.log_tail
    assert removed


def test_stdio_driver_finishes_and_captures_logs(tmp_path, scenario_dir, monkeypatch):
    src = write_submission(
        tmp_path / "src",
        """
        import os
        from conveyorbench.sdk import Controller
        os.write(1, b'import-time log\\n')
        class TestController(Controller): pass
    """,
    )
    monkeypatch.setattr(
        docker_episode,
        "docker_command",
        lambda *a: [
            sys.executable,
            "-P",
            "-s",
            "-m",
            "conveyorbench.sdk.host",
            "--submission",
            str(src),
            "--stdio",
        ],
    )
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: None)
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        src,
        limits={"reset_ms": 5000, "step_ms": 2000, "episode_ms": 15000},
    )
    assert result.status == "OK", result.log_tail
    assert result.error_code is None
    assert "import-time log" in result.log_tail
    assert result.log_bytes["stderr"] > 0


@pytest.mark.parametrize(
    ("started_at", "expected"),
    [
        ("2026-10-22T00:00:00Z", "CONTROLLER_CRASH"),
        ("0001-01-01T00:00:00Z", "EVAL_INFRA_ERROR"),
        (None, "CONTROLLER_CRASH"),
    ],
)
def test_exit125_requires_trusted_never_started_evidence(
    tmp_path, scenario_dir, monkeypatch, started_at, expected
):
    src = write_submission(tmp_path / "src", "")

    def command(*args):
        return [sys.executable, "-c", "import os; os._exit(125)"]

    monkeypatch.setattr(docker_episode, "docker_command", command)
    info = {
        "id": "fake",
        "status": "exited",
        "oom_killed": False,
        "exit_code": "125",
        "started_at": started_at,
    }
    monkeypatch.setattr(docker_episode, "_inspect", lambda *a: info if started_at is not None else None)
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: None)
    result = docker_episode.run_docker_episode(scenario_dir / "dev-nominal-001-h240.json", src)
    assert result.status == expected


def test_failed_preflight_is_infra_without_launching_container(tmp_path, scenario_dir, monkeypatch):
    from cb_eval.importer import import_submission

    src = write_submission(tmp_path / "src", "")
    imported = import_submission(src, tmp_path / "imports")
    monkeypatch.setattr(docker_episode, "_image_available", lambda *a: False)
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: None)

    def forbidden(*a, **kw):
        pytest.fail("preflight failure launched a controller")

    monkeypatch.setattr(docker_episode.subprocess, "Popen", forbidden)
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, manifest=imported.manifest
    )
    assert result.status == "EVAL_INFRA_ERROR"
    assert result.error_code == "I_DOCKER"
