"""Default scenario tests must never construct an engine for throughput timing."""

import os
import subprocess
import sys
from pathlib import Path


def test_default_unit_selection_does_not_measure_engine_speed(tmp_path):
    plugin = tmp_path / "perf_guard.py"
    plugin.write_text("""def pytest_sessionstart(session):
    import conveyorbench.engine
    def forbidden(*args, **kwargs):
        raise AssertionError("default scenario unit tests must not construct the performance engine")
    conveyorbench.engine.Engine = forbidden
""")
    root = Path(__file__).resolve().parents[4]
    env = dict(
        os.environ, CB_RUN_PERF="0", PYTHONPATH=str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", "")
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "packages/conveyorbench/tests/scenarios/test_devset.py",
            "-k",
            "shift_extremes",
            "-p",
            "perf_guard",
            "-q",
            "-o",
            "addopts=",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout
