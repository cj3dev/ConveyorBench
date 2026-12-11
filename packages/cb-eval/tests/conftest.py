"""Shared fixtures for the evaluator tests.

Docker-marked tests need the controller image (docker/controller-py312/build.sh) and a reachable daemon;
they skip otherwise. Set CB_EVAL_IMAGE to test another tag.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DEV_SCENARIOS = REPO / "scenarios" / "dev"
MANIFEST = (
    'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\n'
    'entry = "controller:TestController"\nname = "{name}"\n'
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "docker: runs controllers in the hardened Docker container")


def _docker_image() -> str | None:
    image = os.environ.get("CB_EVAL_IMAGE", "conveyorbench/controller-py312:0.1")
    if shutil.which("docker") is None:
        return None
    try:
        done = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    digest = done.stdout.strip()
    return digest if done.returncode == 0 and digest.startswith("sha256:") and len(digest) == 71 else None


@pytest.fixture(scope="session")
def controller_image() -> str:
    image = _docker_image()
    if image is None:
        if os.environ.get("CB_REQUIRE_DOCKER") == "1":
            pytest.fail("Docker and a rebuilt controller image are required by CB_REQUIRE_DOCKER=1")
        pytest.skip("needs Docker and the controller image (docker/controller-py312/build.sh)")
    return image


def short_scenario(name: str, horizon: int, out_dir: Path) -> Path:
    """A dev scenario truncated to ``horizon`` ticks (all trucks kept so due_truck references stay valid)."""
    raw = json.loads((DEV_SCENARIOS / f"{name}.json").read_text())
    raw["horizon"] = horizon
    raw["events"] = [event for event in raw["events"] if event["t"] < horizon]
    raw["id"] = f"{raw['id']}-h{horizon}"
    out = out_dir / f"{name}-h{horizon}.json"
    out.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")))
    return out


@pytest.fixture(scope="session")
def scenario_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("scenarios")
    short_scenario("dev-nominal-001", 240, out)
    short_scenario("dev-disrupt-001", 300, out)
    short_scenario("dev-surge-001", 240, out)
    return out


COMPLETENESS_LISTS = (
    "wall_exhausted",
    "determinism_wall_limited",
    "incomplete_reasons",
    "determinism_unchecked",
    "infra_only",
    "evaluator_disagreements",
    "publication_blockers",
)


def evaluator_summary(results_bytes: bytes) -> dict:
    """What the evaluator records in manifest.json about the results.json it wrote."""
    rows = json.loads(results_bytes)
    return {
        "result_artifacts": {"results.json": hashlib.sha256(results_bytes).hexdigest()},
        "successes": sum(1 for row in rows if isinstance(row, dict) and row.get("success") is True),
    }


def bind_evaluation(folder: Path) -> None:
    """Re-bind a hand-written evaluation directory after an honest change to its results.json.

    A test of tampering changes one file afterwards and does not call this.
    """
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.update(evaluator_summary((folder / "results.json").read_bytes()))
    manifest_path.write_text(json.dumps(manifest))


def write_submission(directory: Path, body: str, *, name: str = "test-controller") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SUBMISSION.toml").write_text(MANIFEST.format(name=name))
    (directory / "controller.py").write_text(textwrap.dedent(body))
    return directory
