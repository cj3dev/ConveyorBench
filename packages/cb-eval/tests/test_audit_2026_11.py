"""Regression tests for the 2026-11 boundary audit (B-01 .. B-06 and its notes).

Most run without Docker: the driver is exercised with a real stdio host or a scripted ``docker``
executable, the evaluator with an injected runner. The tests marked ``docker`` start real containers.
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest
from cb_eval import docker_episode, importer
from cb_eval import evaluate as batch
from cb_eval.cli import main
from cb_eval.docker_episode import DockerEpisodeResult
from cb_eval.importer import SubmissionRejected, import_submission
from conveyorbench.runner.local import EpisodeResult

from .conftest import write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, fake_scorer

MANIFEST = b'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\nentry = "controller:C"\nname = "p"\n'
CONTROLLER = b"from conveyorbench.sdk import Controller\nclass C(Controller):\n    pass\n"
LIMITS = {"reset_ms": 20000, "step_ms": 5000, "episode_ms": 60000}


def _tree(root: Path) -> dict[str, tuple]:
    """Every path below ``root`` with what a write would change."""
    seen = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        seen[str(path.relative_to(root))] = (stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns)
    return seen


def _stat_tree(root: Path) -> dict[Path, os.stat_result]:
    """lstat of ``root`` and everything below it, by relative path.

    Every directory is examined BEFORE it is listed: with relatime, listing a directory whose
    atime is 0 sets its atime, so a careless reader would see a clock it has just put there.
    """
    seen = {Path("."): root.lstat()}
    pending = [root]
    while pending:
        directory = pending.pop()
        for child in sorted(directory.iterdir()):
            info = child.lstat()
            seen[child.relative_to(root)] = info
            if stat.S_ISDIR(info.st_mode):
                pending.append(child)
    return seen


def _nested_submission(directory: Path) -> Path:
    src = write_submission(directory, NOOP)
    (src / "pkg" / "deep").mkdir(parents=True)
    (src / "pkg" / "__init__.py").write_text("")
    (src / "pkg" / "deep" / "table.json").write_text('{"a": 1}')
    return src


# --- B-01: every episode gets its own copy of the submission -------------------------------------


def test_copy_imported_writes_new_inodes_with_fixed_modes_and_zero_times(tmp_path):
    imported = import_submission(_nested_submission(tmp_path / "src"), tmp_path / "imports")
    copy = tmp_path / "episode" / "s"
    copy.parent.mkdir()
    importer.copy_imported(imported.path, copy)

    copies, originals = _stat_tree(copy), _stat_tree(imported.path)
    assert set(originals) == set(copies) and len(copies) == 7
    for relative, info in copies.items():
        assert (info.st_mtime_ns, info.st_atime_ns) == (0, 0), relative
        assert info.st_ino != originals[relative].st_ino, relative
        if stat.S_ISDIR(info.st_mode):
            assert stat.S_IMODE(info.st_mode) == 0o755
        else:
            assert stat.S_IMODE(info.st_mode) == 0o644 and info.st_nlink == 1, relative
            assert (copy / relative).read_bytes() == (imported.path / relative).read_bytes()


def test_copy_imported_refuses_links_and_oversized_trees(tmp_path, monkeypatch):
    source = tmp_path / "tree"
    source.mkdir()
    (source / "a.py").write_bytes(b"x" * 100)
    (source / "link.py").symlink_to("/etc/passwd")
    with pytest.raises(OSError, match="non-regular"):
        importer.copy_imported(source, tmp_path / "one")
    (source / "link.py").unlink()
    monkeypatch.setattr(importer, "MAX_TOTAL_BYTES", 99)
    with pytest.raises(OSError, match="size limit"):
        importer.copy_imported(source, tmp_path / "two")


def _stdio_host(monkeypatch, record):
    """Replace ``docker run`` by the real SDK host on whatever directory the driver wants mounted."""

    def command(submission, image, name, docker="docker"):
        controller = Path(submission) / "controller.py"
        record.append(
            {
                "mounted": Path(submission),
                # An open descriptor keeps this inode alive after the directory is removed, so a later
                # episode can only show the same number if it was handed the very same file.
                "held": os.open(controller, os.O_RDONLY),
                "times": sorted(
                    {(i.st_mtime_ns, i.st_atime_ns) for i in _stat_tree(Path(submission)).values()}
                ),
            }
        )
        return [
            sys.executable,
            "-P",
            "-s",
            "-m",
            "conveyorbench.sdk.host",
            "--submission",
            str(submission),
            "--stdio",
        ]

    monkeypatch.setattr(docker_episode, "_image_available", lambda *a: "sha256:" + "1" * 64)
    monkeypatch.setattr(docker_episode, "docker_command", command)
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: "")


def test_each_episode_mounts_a_private_copy_from_a_neutral_path(tmp_path, scenario_dir, monkeypatch):
    operator = tmp_path / "study-alpha" / "attempt-3"
    imported = import_submission(write_submission(tmp_path / "src", NOOP), operator / "import")
    record: list[dict] = []
    _stdio_host(monkeypatch, record)
    for _ in range(2):
        result = docker_episode.run_docker_episode(
            scenario_dir / "dev-nominal-001-h240.json",
            imported.path,
            manifest=imported.manifest,
            limits=LIMITS,
        )
        assert result.status == "OK", result.log_tail
    first, second = record
    try:
        inodes = [os.fstat(episode["held"]) for episode in record] + [
            (imported.path / "controller.py").stat()
        ]
        assert len({(info.st_dev, info.st_ino) for info in inodes}) == 3
    finally:
        for episode in record:
            os.close(episode["held"])
    assert first["mounted"] != second["mounted"]
    for episode in record:
        mounted = episode["mounted"]
        assert mounted.parent.parent == docker_episode.EPISODE_ROOT.resolve()
        assert mounted.parent.name.startswith(docker_episode.EPISODE_PREFIX)
        # Nothing of the operator's directory names, nor the submission's identity, is in the bind source.
        assert "study-alpha" not in str(mounted) and "attempt-3" not in str(mounted)
        assert imported.sha256 not in str(mounted)
        assert episode["times"] == [(0, 0)]
        assert not mounted.parent.exists(), "the per-episode directory must be removed"


def test_failed_private_copy_is_infrastructure_and_launches_nothing(tmp_path, scenario_dir, monkeypatch):
    imported = import_submission(write_submission(tmp_path / "src", NOOP), tmp_path / "imports")
    monkeypatch.setattr(docker_episode, "_image_available", lambda *a: "sha256:" + "1" * 64)

    def full(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(docker_episode, "copy_imported", full)
    monkeypatch.setattr(
        docker_episode.subprocess, "Popen", lambda *a, **kw: pytest.fail("launched without a submission copy")
    )
    replay = tmp_path / "replay.gz"
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        manifest=imported.manifest,
        replay_path=replay,
        episode_root=tmp_path,
    )
    assert (result.status, result.error_code, result.replay_path) == (
        "EVAL_INFRA_ERROR",
        "I_EPISODE_DIR",
        None,
    )
    assert not replay.exists() and not list(tmp_path.glob("cb-ep-*"))


# --- B-02: no clock and no operator path on the mounted tree --------------------------------------


@pytest.mark.parametrize("kind", ["tar", "directory"])
def test_import_zeroes_mtime_and_atime_of_every_file_and_directory(tmp_path, kind):
    if kind == "tar":
        source = tmp_path / "sub.tar"
        with tarfile.open(source, "w") as archive:
            for name, data in (
                ("SUBMISSION.toml", MANIFEST),
                ("controller.py", CONTROLLER),
                ("pkg/deep/data.json", b"{}"),
            ):
                info = tarfile.TarInfo(name)
                info.size, info.mtime = len(data), 1_000_000_000
                archive.addfile(info, io.BytesIO(data))
    else:
        source = _nested_submission(tmp_path / "src")
    imported = import_submission(source, tmp_path / "out" / "import")
    entries = _stat_tree(imported.path)
    kinds = [stat.S_ISDIR(info.st_mode) for relative, info in entries.items() if relative != Path(".")]
    assert any(kinds) and not all(kinds)
    for relative, info in entries.items():
        assert (info.st_mtime_ns, info.st_atime_ns) == (0, 0), relative
    # A second import of the same content reuses the directory and must not bring a clock back.
    again = import_submission(source, tmp_path / "out" / "import")
    assert again.path == imported.path
    assert {(i.st_mtime_ns, i.st_atime_ns) for i in _stat_tree(again.path).values()} == {(0, 0)}


# --- B-03: a fresh output directory, and only this episode's replay ------------------------------

STALE = [
    "results.json",
    "manifest.json",
    "replays/old.cbr.jsonl.gz",
    "timing/old.json",
    "results/old.json",
    "diagnostics/old.json",
]


def _stale_out(out: Path, relative: str) -> None:
    (out / relative).parent.mkdir(parents=True, exist_ok=True)
    (out / relative).write_text("{}")


@pytest.mark.parametrize("relative", STALE)
def test_evaluate_refuses_an_output_directory_with_earlier_output(tmp_path, scenario_dir, relative):
    out = tmp_path / "out"
    _stale_out(out, relative)
    before = _tree(out)
    runner = FakeRunner()
    with pytest.raises(batch.OutputDirectoryNotFresh, match="already holds evaluation output"):
        batch.evaluate(
            write_submission(tmp_path / "sub", NOOP),
            sorted(scenario_dir.glob("*.json")),
            out,
            controller_seed_secret=SECRET,
            scorer=fake_scorer,
            episode_runner=runner,
        )
    assert runner.calls == {} and _tree(out) == before


def test_empty_skeleton_and_an_earlier_import_are_still_a_fresh_output_directory(tmp_path, scenario_dir):
    out = tmp_path / "out"
    for name in ("replays", "timing", "results", "diagnostics"):
        (out / name).mkdir(parents=True)
    src = write_submission(tmp_path / "sub", NOOP)
    import_submission(src, out / "import")
    results = batch.evaluate(
        src,
        sorted(scenario_dir.glob("*.json"))[:1],
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=FakeRunner(),
        determinism_sample=0,
    )
    assert results[0]["status"] == "OK"
    # ... and that finished evaluation makes the directory unusable for the next one.
    with pytest.raises(batch.OutputDirectoryNotFresh):
        batch.require_fresh_output(out)


@pytest.mark.parametrize("relative", STALE)
def test_cli_run_refuses_a_used_output_directory_and_writes_nothing(tmp_path, scenario_dir, capsys, relative):
    out = tmp_path / "out"
    _stale_out(out, relative)
    before = _tree(out)
    code = main(
        [
            "run",
            "--submission",
            str(write_submission(tmp_path / "sub", NOOP)),
            "--scenarios",
            str(scenario_dir),
            "--out",
            str(out),
            "--dev",
        ]
    )
    assert code == 2
    assert "already holds evaluation output" in capsys.readouterr().err
    assert _tree(out) == before  # not even the import


def test_a_replay_the_runner_did_not_return_is_never_scored(tmp_path, scenario_dir):
    """Audit probe C: the episode wrote no replay, yet a complete OK replay sits under its name."""
    real = FakeRunner()

    def runner(scenario, submission, **kw):
        real(scenario, submission, **kw)  # somebody else's complete, valid replay under this episode's name
        assert Path(kw["replay_path"]).exists()
        return EpisodeResult("RESOURCE_LIMIT", {}, None, [], "", "R_SUBMISSION_WALL")

    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert results[0]["status"] == "RESOURCE_LIMIT" and results[0]["success"] is False
    assert results[0]["fingerprint"] == "0" * 64
    assert manifest["status_counts"] == {"RESOURCE_LIMIT": 1} and manifest["successes"] == 0


def test_a_replay_present_before_its_episode_blocks_that_episode(tmp_path, scenario_dir):
    """Nothing may exist under an episode's replay name before it runs; the episode is not launched."""
    real = FakeRunner()
    paths = sorted(scenario_dir.glob("*.json"))[:2]
    launched = []

    def runner(scenario, submission, **kw):
        launched.append(scenario.id)
        result = real(scenario, submission, **kw)
        if len(launched) == 1:  # plant a complete replay under the next scenario's run0 name
            later = json.loads(paths[1].read_text())["id"]
            target = Path(kw["replay_path"]).with_name(f"{later}.run0.cbr.jsonl.gz")
            target.write_bytes(Path(kw["replay_path"]).read_bytes())
        return result

    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        paths,
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        determinism_sample=0,
        workers=1,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert len(launched) == 1
    assert results[1]["status"] == "PROTOCOL_ERROR" and results[1]["success"] is False
    assert "evaluator_disagreement" in results[1]["flags"]
    assert manifest["complete"] is False and manifest["successes"] <= 1


# --- B-05: disk budget, robust final writes --------------------------------------------------------


class BulkyRunner(FakeRunner):
    """A FakeRunner whose every episode also leaves ``bulk`` incompressible bytes in replays/."""

    bulk = 1024 * 1024

    def __call__(self, scenario, submission, **kw):
        result = super().__call__(scenario, submission, **kw)
        path = Path(kw["replay_path"])
        path.with_name(path.name + ".bulk").write_bytes(os.urandom(self.bulk))
        return result


def _assert_halted(out: Path, results: list[dict], code: str, launched: int, runner: FakeRunner) -> dict:
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["complete"] is False and "infrastructure_halt" in manifest["incomplete_reasons"]
    assert manifest["infrastructure_halt"]["code"] == code and manifest["infrastructure_halt"]["detail"]
    assert sum(runner.calls.values()) == launched, "no episode may be launched after the halt"
    never_run = [r for r in results if r["scenario_id"] in manifest["infra_only"]]
    assert all(r["status"] == "EVAL_INFRA_ERROR" and r["success"] is False for r in never_run)
    codes = {
        run["error_code"]
        for runs in manifest["runs"].values()
        for run in runs
        if run["status"] == "EVAL_INFRA_ERROR"
    }
    assert codes == {code}, "one clear infrastructure status"
    assert json.loads((out / "results.json").read_text()) == results
    return manifest


def test_an_exhausted_disk_budget_is_the_submissions_scored_failure(tmp_path, scenario_dir, monkeypatch):
    """Outside review of B-05: output volume follows what the controller sends, so running out of the declared
    budget must fail the remaining days (like the shared wall budget), not void the evaluation."""
    monkeypatch.setattr(batch, "EPISODE_DISK_BYTES", 1)
    runner = BulkyRunner()
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json")),
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
        workers=1,
        disk_budget_bytes=BulkyRunner.bulk + 1,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert sum(runner.calls.values()) == 1, "no episode may be launched once the budget is spent"
    # The first day ran once, but its repeat could not: like a spent wall budget, that fails the day too.
    assert [r["status"] for r in results] == ["RESOURCE_LIMIT"] * 3
    assert [r["success"] for r in results] == [False] * 3
    assert manifest["infrastructure_halt"] is None and manifest["infra_only"] == []
    assert "infrastructure_halt" not in manifest["incomplete_reasons"]
    codes = {run["error_code"] for runs in manifest["runs"].values() for run in runs if run["status"] == "RESOURCE_LIMIT"}
    assert codes == {"R_SUBMISSION_DISK"}
    assert len(manifest["wall_exhausted"]) == 3 and manifest["disk_budget_bytes"] == BulkyRunner.bulk + 1
    assert json.loads((out / "results.json").read_text()) == results


def test_two_evaluations_cannot_share_an_output_directory(tmp_path, scenario_dir):
    """Outside review of B-03: freshness alone does not make a directory one evaluation's own."""
    out = tmp_path / "out"
    batch.claim_fresh_output(out)
    batch.claim_fresh_output(out)  # the claiming process may ask again (the CLI claims before importing)
    assert (out / ".claim").is_file()
    batch._CLAIMED.clear()  # what a second process sees
    with pytest.raises(batch.OutputDirectoryNotFresh, match="claim"):
        batch.claim_fresh_output(out)
    with pytest.raises(batch.OutputDirectoryNotFresh):
        batch.evaluate(
            write_submission(tmp_path / "sub", NOOP),
            sorted(scenario_dir.glob("*.json")),
            out,
            controller_seed_secret=SECRET,
            scorer=fake_scorer,
            episode_runner=FakeRunner(),
            workers=1,
        )
    assert sorted(p.name for p in out.iterdir()) == [".claim"], "the refused evaluation wrote nothing"


def test_a_generous_budget_changes_nothing(tmp_path, scenario_dir):
    out = tmp_path / "out"
    runner = BulkyRunner()
    batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json")),
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["complete"] is True and manifest["infrastructure_halt"] is None
    assert sum(runner.calls.values()) == 6  # three days and their determinism re-runs


def test_a_full_output_filesystem_halts_before_the_first_episode(tmp_path, scenario_dir, monkeypatch):
    usage = type("Usage", (), {"total": 10**12, "used": 10**12 - 4096, "free": 4096})()
    monkeypatch.setattr(batch.shutil, "disk_usage", lambda path: usage)
    runner = FakeRunner()
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json")),
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        episode_runner=runner,
    )
    manifest = _assert_halted(out, results, "I_DISK", 0, runner)
    assert len(manifest["infra_only"]) == 3 and "bytes free" in manifest["infrastructure_halt"]["detail"]
    assert not list((out / "replays").iterdir())


def test_a_failed_sidecar_write_is_infrastructure_not_the_controllers_failure(tmp_path, scenario_dir):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    real = FakeRunner()
    out = tmp_path / "out"

    def runner(scenario, submission, **kw):
        result = real(scenario, submission, **kw)
        (out / "diagnostics").chmod(0o500)  # the evaluator's own storage stops accepting files
        return result

    try:
        results = batch.evaluate(
            write_submission(tmp_path / "sub", NOOP),
            sorted(scenario_dir.glob("*.json")),
            out,
            controller_seed_secret=SECRET,
            scorer=fake_scorer,
            episode_runner=runner,
            workers=1,
        )
    finally:
        (out / "diagnostics").chmod(0o700)
    _assert_halted(out, results, "I_OUTPUT", 1, real)
    # The day that did run keeps its own outcome and is not blamed on the controller or the validator.
    assert results[0]["status"] == "OK" and "evaluator_disagreement" not in results[0]["flags"]
    assert json.loads((out / "manifest.json").read_text())["evaluator_disagreements"] == []


def test_write_atomic_leaves_neither_a_final_nor_a_temporary_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "manifest.json"
    batch._write_atomic(target, "one")
    assert target.read_text() == "one" and [p.name for p in tmp_path.iterdir()] == ["manifest.json"]

    def full(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(batch.os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        batch._write_atomic(target, "two")
    assert target.read_text() == "one" and [p.name for p in tmp_path.iterdir()] == ["manifest.json"]


def _fail_replace_of(monkeypatch, name: str) -> None:
    original = os.replace

    def replace_or_fail(source, target):
        if Path(target).name == name:
            raise OSError(28, "No space left on device")
        return original(source, target)

    monkeypatch.setattr(batch.os, "replace", replace_or_fail)


@pytest.mark.parametrize("name", ["manifest.json", "results.json"])
def test_failed_final_write_is_a_clear_error_without_a_manifest(tmp_path, scenario_dir, monkeypatch, name):
    _fail_replace_of(monkeypatch, name)
    out = tmp_path / "out"
    with pytest.raises(batch.EvaluationOutputError, match="cannot write the evaluation results"):
        batch.evaluate(
            write_submission(tmp_path / "sub", NOOP),
            sorted(scenario_dir.glob("*.json"))[:1],
            out,
            controller_seed_secret=SECRET,
            scorer=fake_scorer,
            episode_runner=FakeRunner(),
            determinism_sample=0,
        )
    assert not (out / "manifest.json").exists() and not list(out.rglob("*.tmp"))


def _cli_with_fake_runner(monkeypatch, runner) -> None:
    monkeypatch.setattr(batch, "run_docker_episode", lambda *a, manifest, deadline, **kw: runner(*a, **kw))
    monkeypatch.setattr(batch, "_image_available", lambda *a: "sha256:" + "c" * 64)
    monkeypatch.setattr(batch, "reap_stale_containers", lambda: None)
    monkeypatch.setattr(batch, "_default_scorer", lambda: fake_scorer)


def test_cli_exits_nonzero_with_a_message_when_the_manifest_cannot_be_written(
    tmp_path, scenario_dir, monkeypatch, capsys
):
    _cli_with_fake_runner(monkeypatch, FakeRunner())
    _fail_replace_of(monkeypatch, "manifest.json")
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--submission",
            str(write_submission(tmp_path / "sub", NOOP)),
            "--scenarios",
            str(scenario_dir),
            "--out",
            str(out),
            "--dev",
            "--determinism-sample",
            "0",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1 and "cannot write the evaluation results" in captured.err
    assert "Traceback" not in captured.err and not (out / "manifest.json").exists()


def test_cli_disk_budget_option_reaches_the_evaluation_and_refuses_unusable_values(
    tmp_path, scenario_dir, monkeypatch, capsys
):
    runner = FakeRunner()
    _cli_with_fake_runner(monkeypatch, runner)
    out = tmp_path / "out"
    args = ["run", "--submission", str(write_submission(tmp_path / "sub", NOOP)), "--scenarios", str(scenario_dir), "--dev"]
    # Smaller than one round of episodes: refused before anything is created, never charged to the submission.
    assert main([*args, "--out", str(tmp_path / "o1"), "--disk-budget-mb", "1"]) == 2
    assert "one round of episodes" in capsys.readouterr().err and not (tmp_path / "o1").exists()
    code = main([*args, "--out", str(out), "--disk-budget-mb", "600"])
    capsys.readouterr()
    assert code == 0 and sum(runner.calls.values()) >= 3
    assert json.loads((out / "manifest.json").read_text())["disk_budget_bytes"] == 600 * 1024 * 1024
    # More than the filesystem has free: refused before any controller code could run.
    monkeypatch.setattr("cb_eval.cli.shutil.disk_usage", lambda path: type("U", (), {"free": 1024})())
    assert main([*args, "--out", str(tmp_path / "o3"), "--disk-budget-mb", "600"]) == 2
    assert "free" in capsys.readouterr().err
    assert (
        main(
            [
                "run",
                "--submission",
                "x",
                "--scenarios",
                "y",
                "--out",
                str(tmp_path / "o2"),
                "--dev",
                "--disk-budget-mb",
                "0",
            ]
        )
        == 2
    )
    assert not (tmp_path / "o2").exists()


# --- B-06: the container must be proven gone -------------------------------------------------------

FAKE_DOCKER = """#!{python}
import json, sys
from pathlib import Path
state_file = Path({state!r})
state = json.loads(state_file.read_text())
verb = sys.argv[1]
state["calls"].append(verb)
code = 0
if verb == "rm":
    state["rm"] += 1
    if state["rm"] > state["rm_failures"]:
        state["exists"] = False
    else:
        code = 1
elif verb == "inspect":
    if state["daemon_down"]:
        sys.stderr.write("failed to connect to the docker API at unix:///x.sock; check if the path is correct "
                         "and if the daemon is running: dial unix /x.sock: connect: no such file or directory\\n")
        print("[]")
        code = 1
    elif state["exists"]:
        print("0123abcd")
    else:
        sys.stderr.write("Error response from daemon: No such container: " + sys.argv[-1] + "\\n")
        code = 1
state_file.write_text(json.dumps(state))
sys.exit(code)
"""


def _fake_docker(tmp_path: Path, **overrides) -> tuple[str, Path]:
    state = tmp_path / "docker-state.json"
    state.write_text(
        json.dumps({"calls": [], "rm": 0, "rm_failures": 0, "exists": True, "daemon_down": False} | overrides)
    )
    script = tmp_path / "docker"
    script.write_text(FAKE_DOCKER.format(python=sys.executable, state=str(state)))
    script.chmod(0o755)
    return str(script), state


@pytest.mark.parametrize(
    ("overrides", "verified", "inspections"),
    [
        ({}, True, 2),  # absence is asked twice: a create the daemon had accepted may land late
        ({"rm_failures": 1}, True, 3),  # still there after the first try: retried, then proven gone
        ({"rm_failures": 99}, False, 3),  # never goes away
        ({"daemon_down": True}, False, 3),  # "no such file or directory" from a dead daemon proves nothing
    ],
)
def test_container_removal_is_verified_and_retried_a_bounded_number_of_times(
    tmp_path, monkeypatch, overrides, verified, inspections
):
    monkeypatch.setattr(docker_episode, "REMOVE_RETRY_SECONDS", 0)
    monkeypatch.setattr(docker_episode, "REMOVE_SETTLE_SECONDS", 0)
    docker, state = _fake_docker(tmp_path, **overrides)
    outcome = docker_episode._remove_container(docker, "cb-ctrl-test")
    calls = json.loads(state.read_text())["calls"]
    assert calls.count("inspect") == inspections <= docker_episode.REMOVE_ATTEMPTS + 1
    assert calls[:3] == ["kill", "rm", "inspect"]
    if verified:
        assert outcome == ""
    else:
        assert "cb-ctrl-test" in outcome and "not verified as removed" in outcome


def test_unverified_removal_is_reported_on_the_episode_result(tmp_path, scenario_dir, monkeypatch):
    imported = import_submission(write_submission(tmp_path / "src", NOOP), tmp_path / "imports")
    record: list[dict] = []
    _stdio_host(monkeypatch, record)
    monkeypatch.setattr(
        docker_episode, "_remove_container", lambda docker, name: f"container {name} is not verified"
    )
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, manifest=imported.manifest, limits=LIMITS
    )
    os.close(record[0]["held"])
    # The episode's own outcome stands; the caller learns that its container may still exist.
    assert result.status == "OK" and "is not verified" in result.cleanup_error


def test_a_failed_preflight_has_no_container_to_verify(tmp_path, scenario_dir, monkeypatch):
    imported = import_submission(write_submission(tmp_path / "src", NOOP), tmp_path / "imports")
    monkeypatch.setattr(docker_episode, "_image_available", lambda *a: None)
    monkeypatch.setattr(docker_episode, "_remove_container", lambda *a: pytest.fail("nothing was launched"))
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json", imported.path, manifest=imported.manifest
    )
    assert result.status == "EVAL_INFRA_ERROR" and result.cleanup_error == ""


def test_an_unremovable_container_stops_the_evaluation(tmp_path, scenario_dir, monkeypatch):
    real = FakeRunner()

    def runner(*a, manifest, deadline, **kw):
        result = real(*a, **kw)
        return DockerEpisodeResult(
            result.status,
            result.summary,
            result.replay_path,
            result.timing_ms,
            "",
            cleanup_error="container cb-ctrl-x is not verified as removed after 3 attempts",
        )

    monkeypatch.setattr(batch, "run_docker_episode", runner)
    monkeypatch.setattr(batch, "_image_available", lambda *a: "sha256:" + "c" * 64)
    monkeypatch.setattr(batch, "reap_stale_containers", lambda: None)
    out = tmp_path / "out"
    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json")),
        out,
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        workers=1,
    )
    manifest = _assert_halted(out, results, "I_CONTAINER_CLEANUP", 1, real)
    assert "cb-ctrl-x" in manifest["infrastructure_halt"]["detail"]
    assert [r["status"] for r in results] == ["OK", "EVAL_INFRA_ERROR", "EVAL_INFRA_ERROR"]


# --- notes: tar pre-scan ---------------------------------------------------------------------------


def _header(name: bytes, size: int = 0, kind: bytes = b"0", *, bad_checksum: bool = False) -> bytes:
    block = bytearray(512)
    block[0 : len(name)] = name
    block[100:108], block[108:116], block[116:124] = b"0000644\0", b"0000000\0", b"0000000\0"
    block[124:136] = b"%011o\0" % size
    block[136:148] = b"00000000000\0"
    block[156:157] = kind
    block[257:263], block[263:265] = b"ustar\0", b"00"
    block[148:156] = b" " * 8
    block[148:156] = b"%06o\0 " % (sum(block) + (7 if bad_checksum else 0))
    return bytes(block)


def _member(name: bytes, data: bytes, **kwargs) -> bytes:
    return _header(name, len(data), **kwargs) + data + bytes((-len(data)) % 512)


def _pax_record(key: bytes, value: bytes, prefix) -> bytes:
    length = len(key) + len(value) + 3
    while True:
        text = prefix(length)
        if len(text) + len(key) + len(value) + 3 == length:
            return text + b" " + key + b"=" + value + b"\n"
        length = len(text) + len(key) + len(value) + 3


BASE = _member(b"SUBMISSION.toml", MANIFEST) + _member(b"controller.py", CONTROLLER)
LATER = _member(b"later.py", b"x = 1\n")
TRUNCATING = {
    # tarfile only takes ASCII digits as a PAX length and ends the archive quietly at anything else.
    "plus-sign": _member(b"PaxHeader", _pax_record(b"path", b"renamed.py", lambda n: b"+%d" % n), kind=b"x"),
    "underscore": _member(
        b"PaxHeader", _pax_record(b"path", b"renamed.py", lambda n: b"%d_%d" % divmod(n, 10)), kind=b"x"
    ),
    "space-padded": _member(
        b"PaxHeader", _pax_record(b"path", b"renamed.py", lambda n: b" %d" % n), kind=b"x"
    ),
    # ... and at a header whose checksum is wrong.
    "bad-checksum": _header(b"junk.py", 0, bad_checksum=True),
}


@pytest.mark.parametrize("case", sorted(TRUNCATING))
def test_an_archive_part_the_tar_reader_would_ignore_is_rejected(tmp_path, case):
    archive = tmp_path / "sub.tar"
    archive.write_bytes(BASE + TRUNCATING[case] + LATER + bytes(1024))
    # The premise: the standard reader silently stops before the later member.
    with tarfile.open(archive) as reader:
        assert "later.py" not in reader.getnames()
    with pytest.raises(SubmissionRejected) as rejected:
        import_submission(archive, tmp_path / "dest")
    assert rejected.value.reason in {"extension_metadata", "archive_format"}
    assert not [p for p in (tmp_path / "dest").rglob("*") if p.is_file()]


def test_a_well_formed_pax_archive_is_still_imported_completely(tmp_path):
    archive = tmp_path / "sub.tar"
    pax = _member(b"PaxHeader", _pax_record(b"path", b"renamed.py", lambda n: b"%d" % n), kind=b"x")
    archive.write_bytes(BASE + pax + LATER + _member(b"last.py", b"y = 2\n") + bytes(1024))
    imported = import_submission(archive, tmp_path / "dest")
    assert imported.files == ("SUBMISSION.toml", "controller.py", "last.py", "renamed.py")


# --- real containers -------------------------------------------------------------------------------

INSIDE = """
    import json, os, sys
    from pathlib import Path
    from conveyorbench.sdk import Controller

    class TestController(Controller):
        def reset(self, info):
            mounts = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
            times = set()
            for root, dirs, files in os.walk("/submission"):
                for name in [root, *(os.path.join(root, f) for f in files)]:
                    info_ = os.lstat(name)
                    times.add((info_.st_mtime_ns, info_.st_atime_ns))
            shm = os.statvfs("/dev/shm")
            report = {
                "submission": [m[3] for m in mounts if m[4] == "/submission"],
                "submission_options": [m[5] for m in mounts if m[4] == "/submission"],
                "times": sorted(times),
                "tmpfs": {m[4]: m[5] for m in mounts if m[m.index("-") + 1] == "tmpfs" and m[4] in ("/tmp", "/dev/shm")},
                "shm_bytes": shm.f_blocks * shm.f_frsize,
                "writable": sorted(p for p in ("/", "/submission", "/tmp", "/dev/shm", "/dev", "/var/tmp", "/run")
                                   if os.access(p, os.W_OK)),
            }
            print("CB_AUDIT " + json.dumps(report, sort_keys=True), file=sys.stderr, flush=True)
"""


@pytest.mark.docker
def test_container_sees_a_neutral_mount_zero_times_and_only_the_documented_tmpfs(
    tmp_path, controller_image, scenario_dir
):
    operator = tmp_path / "study-alpha" / "attempt-3"
    imported = import_submission(write_submission(tmp_path / "src", INSIDE), operator / "import")
    time.sleep(1.1)  # a clock on the tree would now be visibly non-zero and older than the episode
    result = docker_episode.run_docker_episode(
        scenario_dir / "dev-nominal-001-h240.json",
        imported.path,
        manifest=imported.manifest,
        image=controller_image,
        limits=LIMITS,
    )
    assert result.status == "OK", result.log_tail
    assert result.cleanup_error == ""
    line = next(text for text in result.log_tail.splitlines() if text.startswith("CB_AUDIT "))
    report = json.loads(line.removeprefix("CB_AUDIT "))
    (source,) = report["submission"]
    root = str(docker_episode.EPISODE_ROOT.resolve())
    assert source.startswith(f"{root}/{docker_episode.EPISODE_PREFIX}") and source.endswith("/s")
    assert "study-alpha" not in source and "attempt-3" not in source and imported.sha256 not in source
    assert report["submission_options"][0].split(",")[0] == "ro"
    assert report["times"] == [[0, 0]]
    # spec 04 section 12: /tmp and Docker's default /dev/shm are the only writable places.
    assert report["writable"] == ["/dev/shm", "/tmp"]
    assert report["shm_bytes"] == 64 * 1024 * 1024
    for target in ("/tmp", "/dev/shm"):
        assert {"rw", "nosuid", "noexec"} <= set(report["tmpfs"][target].split(",")), report["tmpfs"]
    assert not Path(source).parent.exists(), "the per-episode directory must be removed"


@pytest.mark.docker
def test_real_container_removal_is_verified(controller_image):
    name = docker_episode.container_name()
    started = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--network",
            "none",
            "--name",
            name,
            controller_image,
            "python",
            "-c",
            "import time; time.sleep(120)",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    try:
        assert started.returncode == 0, started.stderr
        assert docker_episode._container_absent("docker", name) is False
        assert docker_episode._remove_container("docker", name) == ""
        assert docker_episode._container_absent("docker", name) is True
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60, check=False)
    assert docker_episode._remove_container("docker", docker_episode.container_name()) == ""
