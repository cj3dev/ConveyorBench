"""Evaluator-faithful local execution and cleanup."""

import errno
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from conveyorbench.runner import local
from conveyorbench.runner.replay import ReplayWriteError

from .test_runner_failure_modes import run, submission


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("open('data.txt').read()", "FileNotFoundError"),
        (
            "from pathlib import Path; Path(__file__).with_name('written.txt').write_text('oops')",
            "PermissionError",
        ),
        ("import hypothesis", "ModuleNotFoundError"),
    ],
)
def test_local_matches_image_failures(tmp_path, code, message):
    sub = submission(tmp_path, f"{code}\nclass TestController: pass")
    (sub / "data.txt").write_text("secret")
    before = {p.relative_to(sub): p.read_bytes() for p in sub.rglob("*") if p.is_file()}
    result = run(sub)
    assert result.status == "CONTROLLER_CRASH", result
    if message == "PermissionError" and result.tmp_isolation:
        message = "OSError: [Errno 30] Read-only file system"
    assert message in result.log_tail
    assert {p.relative_to(sub): p.read_bytes() for p in sub.rglob("*") if p.is_file()} == before


def test_hash_seed_is_zero_even_with_isolated_python(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONHASHSEED", "random")
    expected = (
        subprocess.check_output(
            [sys.executable, "-c", "print(','.join(set(map(str, range(40)))))"], env={"PYTHONHASHSEED": "0"}
        )
        .decode()
        .strip()
    )
    sub = submission(
        tmp_path,
        "from conveyorbench.sdk import Controller\n"
        "import sys\nassert sys.flags.safe_path and sys.flags.no_user_site\n"
        "class TestController(Controller):\n"
        " def reset(self, info): print(','.join(set(map(str, range(40)))))",
    )
    result = run(sub)
    assert result.status == "OK", result.log_tail
    assert expected in result.log_tail
    assert not list(sub.rglob("__pycache__"))
    assert type(result.network_namespace) is bool


@pytest.mark.parametrize("mode", ["ok", "exit", "crash", "timeout", "interrupt"])
def test_all_local_temp_entries_are_cleaned(tmp_path, monkeypatch, mode):
    root = tmp_path / "owned-temporaries"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))

    def entries():
        return {p for p in root.glob("cb-*")}

    before = entries()
    code = {
        "ok": "return []",
        "exit": "os._exit(2)",
        "crash": "raise RuntimeError()",
        "timeout": "time.sleep(60)",
        "interrupt": "return []",
    }[mode]
    sub = submission(
        tmp_path,
        "import os, time\nfrom conveyorbench.sdk import Controller\n"
        f"class TestController(Controller):\n def step(self, obs): {code}",
    )
    if mode == "interrupt":

        def interrupted(*a):
            raise KeyboardInterrupt

        monkeypatch.setattr(local, "drive_protocol", interrupted)
        with pytest.raises(KeyboardInterrupt):
            run(sub)
    else:
        result = run(sub, limits={"step_ms": 100 if mode == "timeout" else 30000, "reset_ms": 30000})
        assert (
            result.status
            == {
                "ok": "OK",
                "exit": "CONTROLLER_CRASH",
                "crash": "CONTROLLER_CRASH",
                "timeout": "CONTROLLER_TIMEOUT",
            }[mode]
        )
    assert entries() == before


@pytest.mark.parametrize("phase", ["reset", "step", "abort"])
def test_replay_io_failure_is_never_controller_fault(tmp_path, phase):
    from conveyorbench.engine import ReplayWriter

    class Broken(ReplayWriter):
        def write_header(self, value):
            if phase == "reset":
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super().write_header(value)

        def _write_engine_tick(self, value):
            if phase == "step":
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super()._write_engine_tick(value)

        def write_footer(self, **kw):
            if phase == "abort":
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super().write_footer(**kw)

    class Factory:
        def __call__(self, scenario, **kw):
            from conveyorbench.engine import Engine

            return Engine(scenario, **(kw | {"replay": Broken(None)}))

    root = Path(__file__).resolve().parents[4]
    body = "from conveyorbench.sdk import Controller\nclass TestController(Controller): pass"
    if phase == "abort":
        body = 'raise RuntimeError("controller failed")'
    sub = submission(tmp_path, body)
    result = local.run_episode(
        root / "scenarios/golden/G-001-merge-rr-pointer.json",
        sub,
        engine_factory=Factory(),
        limits={"reset_ms": 30000, "step_ms": 30000},
    )
    assert result.status == "EVAL_INFRA_ERROR", result
    assert result.error_code == "I_REPLAY"


def test_launch_is_isolated_and_fallback_network_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(local, "_tmpfs_namespace", list)
    monkeypatch.setattr(local, "_network_namespace", list)
    original = subprocess.Popen
    launches = []

    def capture(command, **kwargs):
        launches.append((command, kwargs))
        return original(command, **kwargs)

    monkeypatch.setattr(local.subprocess, "Popen", capture)
    sub = submission(
        tmp_path, "from conveyorbench.sdk import Controller\nclass TestController(Controller): pass"
    )
    result = run(sub)
    assert result.status == "OK", result.log_tail
    assert result.network_namespace is False
    command, kwargs = launches[0]
    assert command[1] == "-I"
    assert kwargs["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert not Path(kwargs["cwd"]).exists()
    assert not Path(kwargs["env"]["HOME"]).exists()
    assert not Path(command[-1]).exists()


def test_test_only_environment_and_cwd_overrides(tmp_path):
    from .fakes import FakeEngine, FakeScenario

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "data.txt").write_text("override")
    sub = submission(
        tmp_path,
        "import os\nfrom conveyorbench.sdk import Controller\n"
        "assert os.environ['CB_TEST_ONLY'] == 'test'\n"
        "assert open('data.txt').read() == 'override'\n"
        "class TestController(Controller): pass",
    )
    result = local.run_episode(
        FakeScenario(), sub, engine_factory=FakeEngine, env={"CB_TEST_ONLY": "test"}, cwd=cwd
    )
    assert result.status == "OK", result.log_tail


def test_network_namespace_result_matches_the_executed_host(tmp_path):
    import os

    parent_namespace = os.readlink("/proc/self/ns/net")
    sub = submission(
        tmp_path,
        "import os\nfrom conveyorbench.sdk import Controller\n"
        "class TestController(Controller):\n"
        ' def reset(self, info): print("NETWORK_NAMESPACE=" + os.readlink("/proc/self/ns/net"))',
    )
    result = run(sub)
    assert result.status == "OK", result.log_tail
    namespaces = [
        line.split("=", 1)[1]
        for line in result.log_tail.splitlines()
        if line.startswith("NETWORK_NAMESPACE=")
    ]
    assert len(namespaces) == 1
    assert result.network_namespace == (namespaces[0] != parent_namespace)
