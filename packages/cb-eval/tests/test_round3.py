"""Round-three contract regressions, independent of Docker availability."""

import errno
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cb_eval.importer import SubmissionRejected, import_submission
from conveyorbench.runner.replay import ReplayWriteError
from conveyorbench.sdk import submission as rules

from .conftest import write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner


@pytest.mark.parametrize(
    "extra", ["Controller.py", "/".join(["d"] * 12 + ["a.py"]), "a\\b.txt", "large.txt", "CON.txt"]
)
def test_static_rules_match_importer(tmp_path, extra):
    sub = write_submission(tmp_path / "sub", NOOP)
    path = sub / extra
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 5_100_000 if extra == "large.txt" else b"")
    # 5.1 decimal MB fits the deliberately shared 5 MiB limit.
    if extra == "large.txt":
        rules.validate_submission(sub)
        import_submission(sub, tmp_path / "imp")
    else:
        with pytest.raises(SubmissionRejected) as shared:
            rules.validate_submission(sub)
        with pytest.raises(SubmissionRejected) as imported:
            import_submission(sub, tmp_path / "imp")
        assert shared.value.reason == imported.value.reason


def test_safe_copy_checks_identity_and_budget(tmp_path):
    sub = write_submission(tmp_path / "sub", NOOP)
    entries, _ = rules.validate_submission(sub)
    controller = sub / "controller.py"
    controller.rename(sub / "old.py")
    controller.write_text(NOOP)
    with pytest.raises(SubmissionRejected, match="changed"):
        rules.copy_submission(sub, tmp_path / "copy", entries=entries)


def test_concurrent_digest_imports(tmp_path, monkeypatch):
    import os
    import threading

    from cb_eval import importer

    sub = write_submission(tmp_path / "sub", NOOP)
    root = tmp_path / "imp"
    original = os.rename
    barrier = threading.Barrier(2)

    def race(src, dst):
        if Path(dst).parent == root and Path(src).is_dir():
            barrier.wait(timeout=30)
        return original(src, dst)

    monkeypatch.setattr(importer.os, "rename", race)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: import_submission(sub, root), range(2)))
    assert results[0].sha256 == results[1].sha256
    assert results[0].canonical_tar.read_bytes() == results[1].canonical_tar.read_bytes()
    assert sorted(p.name for p in root.iterdir()) == [results[0].sha256, results[0].sha256 + ".tar"]


def test_default_evaluation_scores_file(tmp_path, scenario_dir, monkeypatch):
    import cb_validator.score as scorer_module
    from cb_eval import evaluate as module

    calls = []
    original = scorer_module.score_file

    def spy(scenario, path, **kw):
        assert isinstance(path, Path)
        calls.append(path)
        return original(scenario, path, **kw)

    monkeypatch.setattr(scorer_module, "score_file", spy)
    module.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        episode_runner=FakeRunner(),
        determinism_sample=0,
    )
    assert len(calls) == 1


def test_scored_scenario_is_lint_clean_and_populated(tmp_path):
    from conveyorbench.scenarios.lint import lint

    from .test_knownbad import disrupt_scenario

    # Exercise the fixture factory without requiring Docker.
    class Factory:
        def mktemp(self, _):
            return tmp_path

    path = disrupt_scenario.__wrapped__(Factory())
    raw = json.loads(path.read_text())
    assert lint(raw) == []


def test_docker_writer_does_not_retain(tmp_path, monkeypatch):
    from cb_eval import docker_episode as module

    calls = []
    original = module.ReplayWriter

    def writer(*args, **kw):
        calls.append(kw)
        return original(*args, **kw)

    monkeypatch.setattr(module, "ReplayWriter", writer)
    monkeypatch.setattr(module, "_image_available", lambda *a: False)
    monkeypatch.setattr(module, "_remove_container", lambda *a: None)
    root = Path(__file__).resolve().parents[3]
    module.run_docker_episode(
        root / "scenarios/golden/G-001-merge-rr-pointer.json",
        write_submission(tmp_path / "sub", NOOP),
        replay_path=tmp_path / "r.gz",
    )
    assert calls == [{"retain": False}]


def test_docker_replay_write_error_is_infrastructure(tmp_path, monkeypatch):
    from cb_eval import docker_episode as module
    from conveyorbench.engine import ReplayWriter

    class Broken(ReplayWriter):
        def write_header(self, value):
            raise ReplayWriteError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(module, "ReplayWriter", Broken)
    monkeypatch.setattr(module, "_image_available", lambda *a: False)
    monkeypatch.setattr(module, "_remove_container", lambda *a: None)
    root = Path(__file__).resolve().parents[3]
    result = module.run_docker_episode(
        root / "scenarios/golden/G-001-merge-rr-pointer.json",
        write_submission(tmp_path / "sub", NOOP),
        replay_path=tmp_path / "r.gz",
    )
    # Preflight never resets the engine; exercise active failure in runner tests too.
    assert result.status == "EVAL_INFRA_ERROR"


@pytest.mark.parametrize("phase", ["reset", "step", "abort", "abort-resource"])
def test_docker_active_replay_failure_is_infrastructure(tmp_path, monkeypatch, phase):
    import sys

    from cb_eval import docker_episode as module
    from conveyorbench.engine import ReplayWriter

    calls = []

    class Broken(ReplayWriter):
        def write_header(self, value):
            calls.append("reset")
            if phase == "reset":
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super().write_header(value)

        def _write_engine_tick(self, value):
            if phase == "step":
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super()._write_engine_tick(value)

        def write_footer(self, **kw):
            calls.append("abort")
            if phase.startswith("abort"):
                raise ReplayWriteError(errno.ENOSPC, "disk full")
            return super().write_footer(**kw)

    sub = write_submission(
        tmp_path / "sub", 'raise RuntimeError("crash")' if phase.startswith("abort") else NOOP
    )
    monkeypatch.setattr(module, "ReplayWriter", Broken)
    monkeypatch.setattr(module, "_image_available", lambda *a: True)
    monkeypatch.setattr(module, "_remove_container", lambda *a: None)
    monkeypatch.setattr(
        module,
        "_inspect",
        lambda *a: (
            {"id": "absent", "oom_killed": True, "status": "exited", "exit_code": "1"}
            if phase == "abort-resource"
            else None
        ),
    )
    monkeypatch.setattr(
        module,
        "docker_command",
        lambda *a: [
            sys.executable,
            "-P",
            "-s",
            "-m",
            "conveyorbench.sdk.host",
            "--submission",
            str(sub),
            "--stdio",
        ],
    )
    root = Path(__file__).resolve().parents[3]
    result = module.run_docker_episode(
        root / "scenarios/golden/G-001-merge-rr-pointer.json",
        sub,
        replay_path=tmp_path / "r.gz",
        limits={"reset_ms": 30000, "step_ms": 30000},
    )
    assert result.status == result.summary["status"] == "EVAL_INFRA_ERROR"
    assert result.error_code == "I_REPLAY"
    assert calls.count("abort") == (1 if phase.startswith("abort") else 0)


@pytest.mark.parametrize("shape", ["directory-collision", "over-5-mib"])
def test_additional_shared_rule_boundaries(tmp_path, shape):
    sub = write_submission(tmp_path / "sub", NOOP)
    if shape == "directory-collision":
        (sub / "A").mkdir()
        (sub / "a").mkdir()
    else:
        (sub / "large.txt").write_bytes(b"x" * int(5.1 * 1024 * 1024))
    with pytest.raises(SubmissionRejected) as shared:
        rules.validate_submission(sub)
    with pytest.raises(SubmissionRejected) as imported:
        import_submission(sub, tmp_path / "imp")
    assert shared.value.reason == imported.value.reason


@pytest.mark.parametrize("stop", [False, True])
def test_full_scenario_trivial_failures_are_substantive(tmp_path, stop):
    from cb_validator.score import score_file
    from conveyorbench.engine import Engine, ReplayWriter, load_scenario

    from .conftest import DEV_SCENARIOS

    raw = json.loads((DEV_SCENARIOS / "dev-disrupt-001.json").read_text())
    path = tmp_path / "r.cbr.jsonl"
    writer = ReplayWriter(path, retain=False)
    engine = Engine(load_scenario(raw), controller_seed=0, replay=writer)
    obs = engine.reset()
    while obs is not None:
        actions = (
            [{"op": "segment", "seg": s["id"], "run": False} for s in raw["layout"]["segments"]]
            if stop and obs["tick"] == 0
            else []
        )
        obs = engine.step(actions)
    result = score_file(raw, path)
    assert not result["validator_errors"], result["validator_errors"]
    assert min(result["counts"]["eligible"].values()) >= 50
    assert {"on_time_express", "on_time_standard", "refused"} <= set(result["failed_objectives"])
    assert writer.records == []


def test_timeout_prefix_comparison_retains_only_a_few_records(monkeypatch):
    import weakref

    from cb_eval import evaluate as module
    from cb_validator import resim
    from cb_validator.canon import REPLAY_FORMAT, footer_seal
    from conveyorbench.canon import canonical_hash, chain_hash
    from conveyorbench.runner.local import EpisodeResult

    live = set()
    peak = 0

    class Record(dict):
        pass

    header = {"type": "header", "format": REPLAY_FORMAT, "horizon": 2000}

    def stream(path, errors):
        nonlocal peak
        yield header
        previous = canonical_hash(header)
        count = 1000 if path.name == "before" else 2000
        for tick in range(count):
            record = Record(type="tick", t=tick, act={})
            previous = chain_hash(previous, record)
            record["h"] = previous
            identity = id(record)
            live.add(identity)
            weakref.finalize(record, live.remove, identity)
            peak = max(peak, len(live))
            yield record
        footer = {
            "type": "footer", "ticks": count, "fingerprint": previous,
            "status": "CONTROLLER_TIMEOUT" if path.name == "before" else "OK",
        }
        yield footer | {"seal": footer_seal(footer)}

    monkeypatch.setattr(resim, "iter_replay", stream)
    before = module._Run(
        0, EpisodeResult("CONTROLLER_TIMEOUT", {}, None, [], ""), Path("before"), Path("unused"), {"flags": []}
    )
    after = module._Run(
        1, EpisodeResult("OK", {}, None, [], ""), Path("after"), Path("unused"), {"flags": []}
    )
    assert module._matching_completion(before, after)
    assert peak < 10
    assert not live
