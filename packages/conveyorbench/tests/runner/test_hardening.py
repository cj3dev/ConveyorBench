"""Regressions for the controller's hostile-process boundary."""

import os
import signal
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from conveyorbench.runner.local import run_episode

from .fakes import FakeEngine, FakeScenario
from .test_runner_failure_modes import run, submission


@contextmanager
def watchdog(seconds=10):
    def expired(*_):
        raise TimeoutError("runner did not enforce its deadline")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def test_never_reading_controller_times_out_during_send(tmp_path):
    directory = submission(
        tmp_path,
        """
        import os, threading, time
        def reply():
            os.write(4, b'{"type":"ready","protocol":"cb-ctrl/0.1"}\\n')
            while True:
                time.sleep(0.02)
                os.write(4, b'{"type":"actions","tick":0,"actions":[]}\\n')
        threading.Thread(target=reply, daemon=True).start()
        time.sleep(60)
    """,
    )

    class BigEngine(FakeEngine):
        def static_info(self):
            return super().static_info() | {"padding": "x" * 500_000}

    with watchdog():
        result = run_episode(
            FakeScenario(), directory, engine_factory=BigEngine, limits={"reset_ms": 1000, "episode_ms": 1000}
        )
    assert result.status == "CONTROLLER_TIMEOUT"
    assert result.error_code == "T_EPISODE"


def test_environment_is_minimal_and_hash_seed_is_fixed(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_SENTINEL_SECRET", "must-not-leak")
    directory = submission(
        tmp_path,
        """
        import os, sys
        from conveyorbench.sdk import Controller, ops
        class TestController(Controller):
            def step(self, obs):
                assert 'CB_SENTINEL_SECRET' not in os.environ
                assert os.environ['PYTHONHASHSEED'] == '0'
                assert sys.flags.safe_path and sys.flags.no_user_site
                paths = (os.getcwd(), os.environ['HOME'], os.environ['TMPDIR'])
                assert paths == ('/tmp', '/tmp', '/tmp') or len(set(paths)) == 3
                return [ops.Note(str(sorted(os.environ)))]
    """,
    )
    result = run(directory, limits={"reset_ms": 30000})
    assert result.status == "OK", result.log_tail


@pytest.mark.parametrize("exit_early", [False, True])
def test_grandchild_is_killed_even_after_parent_exits(tmp_path, exit_early):
    pid = None
    directory = submission(
        tmp_path,
        f"""
        import os, time
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info):
                pid = os.fork()
                if pid == 0:
                    time.sleep(60)
                    os._exit(0)
                print('GRANDCHILD_PID=' + str(pid), flush=True)
            def step(self, obs):
                if {exit_early!r}:
                    os._exit(0)
                return []
    """,
    )
    try:
        with watchdog():
            result = run(directory, ticks=1, limits={"reset_ms": 30000})
        assert result.status == ("CONTROLLER_CRASH" if exit_early else "OK")
        pid = int(
            next(
                line.split("=", 1)[1]
                for line in result.log_tail.splitlines()
                if line.startswith("GRANDCHILD_PID=")
            )
        )
        # Killed or already reaped are both acceptable; zombies cannot execute.
        stat = Path(f"/proc/{pid}/stat")
        assert not stat.exists() or stat.read_text().split()[2] == "Z"
    finally:
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_fifty_mb_logs_are_bounded_while_running(tmp_path):
    directory = submission(
        tmp_path,
        """
        import os
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs):
                for fd in (1, 2):
                    for _ in range(50):
                        os.write(fd, b'x' * 1_000_000)
                return []
    """,
    )
    with watchdog(90):
        result = run(directory, ticks=1, limits={"reset_ms": 30000, "step_ms": 30000, "episode_ms": 60000})
    assert result.status == "OK", result.log_tail
    assert all(size <= 1024 * 1024 for size in result.log_bytes.values())
    assert result.log_dropped_bytes["stdout"] > 48_000_000
    assert result.log_dropped_bytes["stderr"] > 48_000_000


@pytest.mark.parametrize(
    "payload",
    [b"[" * 10000 + b"0" + b"]" * 10000, b'{"n":' + b"9" * 5000 + b"}"],
    ids=["deep-nesting", "huge-integer"],
)
def test_hostile_json_is_protocol_error(tmp_path, payload):
    directory = submission(
        tmp_path,
        f"""
        import os
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info):
                os.write(4, {payload!r} + b'\\n')
    """,
    )
    result = run(directory, limits={"reset_ms": 30000})
    assert result.status == "PROTOCOL_ERROR"
    assert result.error_code == "P_INVALID_JSON"
    assert result.detail


@pytest.mark.parametrize(
    "entry",
    ["os:system", "../controller:TestController", "controller:TestController.x", "controller:bad-name"],
)
def test_manifest_entry_is_confined(tmp_path, entry):
    directory = submission(tmp_path, "class TestController: pass")
    manifest = directory / "SUBMISSION.toml"
    manifest.write_text(manifest.read_text().replace("controller:TestController", entry))
    with pytest.raises(ValueError, match="entry|submission"):
        run(directory)


def test_stdlib_named_files_cannot_shadow_host_imports(tmp_path):
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller): pass
    """,
    )
    for module in ("json", "tomllib", "argparse", "random"):
        (directory / f"{module}.py").write_text("raise RuntimeError('HOST SHADOWED')")
    result = run(directory, limits={"reset_ms": 30000})
    assert result.status == "OK", result.log_tail


def debug_run(directory):
    return run_episode(FakeScenario(ticks=1), directory, engine_factory=FakeEngine, mode="inprocess")


def test_inprocess_runs_leave_no_bytecode_in_the_submission(tmp_path, monkeypatch):
    # The documented Python API runs one submission repeatedly. Bytecode from an in-process import would make
    # every later run, `cb check` and the evaluator's import reject the directory (.pyc is not allowed).
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): return []
    """,
    )
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    for _ in range(2):
        with pytest.warns(RuntimeWarning, match="unsafe"):
            assert debug_run(directory).status == "OK"
    assert not list(directory.rglob("*.pyc"))
    assert sys.dont_write_bytecode is False, "the interpreter's own setting is restored"


def test_debug_warns_and_preserves_traceback(tmp_path):
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): raise RuntimeError('debug traceback marker')
    """,
    )
    with pytest.warns(RuntimeWarning, match="unsafe"):
        result = debug_run(directory)
    assert result.status == "CONTROLLER_CRASH"
    assert "Traceback" in result.log_tail and "debug traceback marker" in result.log_tail


def test_debug_keyboard_interrupt_propagates(tmp_path):
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): raise KeyboardInterrupt()
    """,
    )
    with pytest.warns(RuntimeWarning), pytest.raises(KeyboardInterrupt):
        debug_run(directory)


def test_debug_purges_submission_helpers_between_runs(tmp_path):
    body = """
        import helper_for_hardening
        from conveyorbench.sdk import Controller, ops
        class TestController(Controller):
            def step(self, obs): return [ops.Note(helper_for_hardening.VALUE)]
    """
    for name in ("first", "second"):
        directory = submission(tmp_path, body, name=name)
        (directory / "helper_for_hardening.py").write_text(f"VALUE = {name!r}")
        with pytest.warns(RuntimeWarning):
            result = debug_run(directory)
        assert result.status == "OK", result.log_tail
        assert "helper_for_hardening" not in sys.modules
        assert FakeEngine.instances[-1].actions == [[{"op": "note", "text": name}]]


def test_memory_error_without_cgroup_evidence_remains_crash(tmp_path):
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs):
                bytearray(2 * 1024 * 1024 * 1024)
                return []
    """,
    )
    result = run(directory, limits={"reset_ms": 30000, "step_ms": 30000, "memory_mb": 64})
    assert result.status == "CONTROLLER_CRASH", result.log_tail
    assert result.error_code == "P_EXITED"


@pytest.mark.parametrize(
    ("hook", "body", "expected"),
    [
        ("reset", "import time; time.sleep(60)", "T_RESET"),
        ("step", "import time; time.sleep(60)", "T_STEP"),
        ("reset", "import os; os.write(4, b'bad-json\\n')", "P_INVALID_JSON"),
        ("reset", "import os; os.write(4, b'{}\\n')", "P_BAD_MESSAGE"),
        (
            "step",
            'import os; os.write(4, b\'{"type":"actions","tick":999,"actions":[]}\\n\')',
            "P_TICK_MISMATCH",
        ),
        ("reset", "import os; os.write(4, b'x' * (1024 * 1024 + 1))", "P_MESSAGE_TOO_LARGE"),
        ("step", "raise RuntimeError('boom')", "P_EXITED"),
    ],
)
def test_fatal_error_codes(tmp_path, hook, body, expected):
    directory = submission(
        tmp_path,
        f"""
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def {hook}(self, value):
                {body}
    """,
    )
    limits = {"reset_ms": 30000, "step_ms": 30000, "episode_ms": 120000}
    if expected == "T_RESET":
        limits["reset_ms"] = 2000
    elif expected == "T_STEP":
        limits["step_ms"] = 500
    with watchdog(45):
        result = run(directory, limits=limits)
    assert result.error_code == expected, result
    assert result.detail


def test_dotted_entry_and_relative_helpers_work(tmp_path):
    directory = submission(tmp_path, "")
    package = directory / "sorter"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helper.py").write_text("VALUE = 'package helper'")
    (package / "controller.py").write_text("""
from .helper import VALUE
from conveyorbench.sdk import Controller, ops
class TestController(Controller):
    def step(self, obs): return [ops.Note(VALUE)]
""")
    manifest = directory / "SUBMISSION.toml"
    manifest.write_text(
        manifest.read_text().replace("controller:TestController", "sorter.controller:TestController")
    )
    result = run(directory)
    assert result.status == "OK", result.log_tail
    assert FakeEngine.instances[-1].actions[0] == [{"op": "note", "text": "package helper"}]


def test_entry_symlink_cannot_escape_submission(tmp_path):
    directory = submission(tmp_path, "")
    outside = tmp_path / "outside.py"
    outside.write_text("raise RuntimeError('must not execute')")
    (directory / "controller.py").unlink()
    (directory / "controller.py").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        run(directory)


@pytest.mark.parametrize("mode", ["subprocess", "inprocess"])
def test_reset_failure_persists_real_engine_fatal_footer(tmp_path, mode):
    from conveyorbench.engine import read_replay

    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info): raise RuntimeError('reset failed')
    """,
    )
    root = Path(__file__).resolve().parents[4]
    scenario = next(
        p for p in sorted((root / "scenarios/golden").glob("*.json")) if not p.name.endswith(".expect.json")
    )
    replay = tmp_path / "failed.cbr.jsonl.gz"
    with pytest.warns(RuntimeWarning) if mode == "inprocess" else watchdog():
        result = run_episode(scenario, directory, mode=mode, replay_path=replay, limits={"reset_ms": 30000})
    assert result.status == result.summary["status"] == "CONTROLLER_CRASH"
    assert read_replay(replay)[-1]["status"] == "CONTROLLER_CRASH"


def test_unsafe_wire_integer_cannot_crash_replay_canonicalization(tmp_path):
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs):
                return [{'op': 'note', 'text': 'x', 'anchor': {'item': 9007199254740992}}]
    """,
    )
    root = Path(__file__).resolve().parents[4]
    scenario = next(
        p for p in sorted((root / "scenarios/golden").glob("*.json")) if not p.name.endswith(".expect.json")
    )
    result = run_episode(scenario, directory, limits={"reset_ms": 30000})
    assert result.status == "PROTOCOL_ERROR"
    assert result.error_code == "P_INVALID_JSON"


@pytest.mark.parametrize(
    ("setting", "budget", "expected_steps", "code"),
    [
        ("MAX_EPISODE_ACTION_BYTES", 100, 1, "R_ACTION_BYTES"),
        ("MAX_TICK_ACTION_BYTES", 50, 0, "R_ACTION_BYTES"),
        ("MAX_EPISODE_ACTIONS", 3, 1, "R_ACTION_COUNT"),
    ],
)
def test_cumulative_action_budgets_precede_engine(
    tmp_path, monkeypatch, setting, budget, expected_steps, code
):
    from conveyorbench.runner import local

    monkeypatch.setattr(local, setting, budget, raising=False)
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): return [{'op': 'unroute', 'item': 1}] * 2
    """,
    )
    result = run_episode(FakeScenario(ticks=4), directory, engine_factory=FakeEngine)
    assert result.status == "RESOURCE_LIMIT"
    assert result.error_code == code
    assert len(FakeEngine.instances[-1].actions) == expected_steps


def test_action_budgets_admit_exact_boundary(tmp_path, monkeypatch):
    import json

    from conveyorbench.runner import local

    actions = [{"op": "unroute", "item": 1}] * 2
    size = (
        len(json.dumps({"type": "actions", "tick": 0, "actions": actions}, separators=(",", ":")).encode())
        + 1
    )
    monkeypatch.setattr(local, "MAX_TICK_ACTION_BYTES", size)
    monkeypatch.setattr(local, "MAX_EPISODE_ACTION_BYTES", size * 4)
    monkeypatch.setattr(local, "MAX_EPISODE_ACTIONS", 8)
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): return [{'op': 'unroute', 'item': 1}] * 2
    """,
    )
    result = run_episode(FakeScenario(ticks=4), directory, engine_factory=FakeEngine)
    assert result.status == "OK"
    assert len(FakeEngine.instances[-1].actions) == 4
