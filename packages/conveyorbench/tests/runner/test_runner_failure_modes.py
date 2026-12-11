from __future__ import annotations

import textwrap
import time
from pathlib import Path

import pytest
from conveyorbench.rng import derive_controller_seed
from conveyorbench.runner.local import run_episode

from .fakes import FakeEngine, FakeScenario, load_fake_scenario


def submission(tmp_path: Path, body: str, *, name: str = "test-controller") -> Path:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "SUBMISSION.toml").write_text(
        "\n".join(
            [
                'api = "cb-ctrl/0.1"',
                'task = "sorthub"',
                'language = "python"',
                'entry = "controller:TestController"',
                f'name = "{name}"',
            ]
        )
        + "\n"
    )
    (directory / "controller.py").write_text(textwrap.dedent(body))
    return directory


def run(directory: Path, *, ticks: int = 2, limits: dict | None = None):
    return run_episode(
        FakeScenario(ticks=ticks),
        directory,
        limits=limits,
        engine_factory=FakeEngine,
        scenario_loader=load_fake_scenario,
    )


def test_happy_path_ready_actions_flow(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller, ops

        class TestController(Controller):
            def reset(self, info):
                self.seed = info.controller_seed

            def step(self, obs):
                return [ops.Note(f"tick {obs.tick}")]
        """,
    )
    result = run(directory, ticks=3)
    engine = FakeEngine.instances[-1]

    assert result.status == "OK", result.log_tail
    assert result.summary["status"] == "OK"
    assert engine.controller_name == "test-controller"
    assert engine.controller_seed == derive_controller_seed(
        b"conveyorbench-public-dev-controller-2026.1", FakeScenario().sha256
    )
    assert engine.actions == [
        [{"op": "note", "text": "tick 0"}],
        [{"op": "note", "text": "tick 1"}],
        [{"op": "note", "text": "tick 2"}],
    ]
    assert len(result.timing_ms) == 3


def test_user_prints_never_corrupt_protocol(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller

        print('{"type":"bad-at-import"}')

        class TestController(Controller):
            def reset(self, info):
                print('{"type":"bad-at-reset"}')

            def step(self, obs):
                print('{"type":"bad-at-step"}')
                return []
        """,
    )
    result = run(directory)

    assert result.status == "OK", result.log_tail
    assert "bad-at-import" in result.log_tail
    assert "bad-at-reset" in result.log_tail
    assert "bad-at-step" in result.log_tail


@pytest.mark.parametrize(
    ("body", "expected", "controller_limit_seconds"),
    [
        (
            """
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def reset(self, info):
                    raise RuntimeError("reset boom")
            """,
            "CONTROLLER_CRASH",
            1.0,
        ),
        (
            """
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    raise RuntimeError("step boom")
            """,
            "CONTROLLER_CRASH",
            0.2,
        ),
        (
            """
            import time
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    time.sleep(1)
                    return []
            """,
            "CONTROLLER_TIMEOUT",
            0.2,
        ),
        (
            """
            import sys
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    sys.exit(3)
            """,
            "CONTROLLER_CRASH",
            0.2,
        ),
        (
            """
            import os
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def reset(self, info):
                    os.write(4, b'not-json\\n')
            """,
            "PROTOCOL_ERROR",
            1.0,
        ),
        (
            """
            import os
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def step(self, obs):
                    os.write(4, b'{"type":"actions","tick":999,"actions":[]}\\n')
                    return []
            """,
            "PROTOCOL_ERROR",
            0.2,
        ),
        (
            """
            import os
            from conveyorbench.sdk import Controller
            class TestController(Controller):
                def reset(self, info):
                    os.write(4, b'x' * (2 * 1024 * 1024) + b'\\n')
            """,
            "PROTOCOL_ERROR",
            1.0,
        ),
    ],
    ids=["raise-reset", "raise-step", "sleep", "exit", "invalid-json", "wrong-tick", "oversize"],
)
def test_runner_failure_modes(
    tmp_path: Path, body: str, expected: str, controller_limit_seconds: float
) -> None:
    directory = submission(tmp_path, body)
    started = time.monotonic()
    result = run(
        directory,
        limits={
            "reset_ms": 30000,
            "step_ms": 200 if expected == "CONTROLLER_TIMEOUT" else 30000,
            "episode_ms": 120000,
        },
    )
    elapsed = time.monotonic() - started

    assert result.status == expected, result.log_tail
    assert result.summary["status"] == expected
    assert FakeEngine.instances[-1].done
    assert elapsed < max(10, 5 * controller_limit_seconds)


def test_print_spam_is_captured_and_capped(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs):
                print('spam' * 300_000)
                return []
        """,
    )
    started = time.monotonic()
    result = run(directory, ticks=1)
    elapsed = time.monotonic() - started

    assert result.status == "OK", result.log_tail
    assert 0 < len(result.log_tail.encode()) <= 4096
    assert elapsed < 10


def test_inprocess_mode_is_debug_only_but_runs_same_actions(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller, ops
        class TestController(Controller):
            def step(self, obs):
                return [ops.Segment(seg="s1", run=False)]
        """,
    )
    result = run_episode(
        FakeScenario(ticks=1),
        directory,
        mode="inprocess",
        controller_seed=123,
        engine_factory=FakeEngine,
        scenario_loader=load_fake_scenario,
    )

    assert result.status == "OK"
    assert FakeEngine.instances[-1].controller_seed == 123
    assert FakeEngine.instances[-1].actions == [[{"op": "segment", "seg": "s1", "run": False}]]
