"""Final independent re-review reproductions at c94d490."""

from __future__ import annotations

import sys
import time

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.engine import Engine, ReplayWriteError, ReplayWriter, load_scenario
from conveyorbench.engine import actions as action_module
from conveyorbench.engine import replay as replay_module

from conftest import make_scenario


def new_engine(**kwargs):
    engine = Engine(load_scenario(make_scenario()), controller_seed=1, **kwargs)
    engine.reset()
    return engine


def body_of_size(size):
    body = {"op": "zz", "junk": ""}
    body["junk"] = "x" * (size - len(canonical_json(body)))
    assert len(canonical_json(body)) == size
    return body


def rejected_bodies(engine):
    tick = next(record for record in reversed(engine.replay.records) if record["type"] == "tick")
    return [body for _, _, body in tick["act"]["rej"]]


def test_tick_budget_latches_after_nonfitting_body_and_resets_next_tick():
    engine = new_engine()
    large, medium, small = body_of_size(1024), body_of_size(1000), {"op": "zz"}
    engine.step([large] * 2047 + [medium, large, small])
    bodies = rejected_bodies(engine)
    assert bodies[:2047] == [large] * 2047
    assert bodies[2047:] == [medium, None, None]
    assert engine.state.retained_reject_body_bytes == 2047 * 1024 + 1000
    engine.step([small])
    assert rejected_bodies(engine) == [small]


def test_episode_budget_is_checked_before_latched_tick_budget():
    engine = new_engine()
    large, half, small = body_of_size(1024), body_of_size(512), {"op": "zz"}
    for _ in range(2):
        engine.step([large] * 2048)
        assert rejected_bodies(engine) == [large] * 2048
    engine.step([large] * 2047 + [half])
    assert rejected_bodies(engine) == [large] * 2047 + [half]
    engine.step([large] * 2049)
    assert rejected_bodies(engine) == [large] * 2048 + [None]
    assert engine.state.retained_reject_body_bytes == 8 * 1024 * 1024 - 512
    engine.step([small])
    assert rejected_bodies(engine) == [None]


@pytest.mark.parametrize(
    "junk",
    ["x" * 1025, {"k" * 1025: 0}, [0] * 262000, [{"k": 0}] * 100000],
    ids=["long-string", "long-key", "wide-list", "many-objects"],
)
def test_oversized_body_stops_before_canonical_encoding(junk, monkeypatch):
    engine = new_engine()

    def unexpected_encoding(_):
        pytest.fail("oversized body reached canonical encoding")

    monkeypatch.setattr(action_module, "canonical_json", unexpected_encoding)
    engine.step([{"op": "u", "junk": junk}])
    assert rejected_bodies(engine) == [None]


def test_review_one_mib_message_has_bounded_step_cpu():
    engine = new_engine()
    action = {"op": "u", "k" * 524288: [0] * 262000}
    started = time.process_time()
    engine.step([action])
    elapsed = time.process_time() - started
    print(f"review 1 MiB message step CPU: {elapsed:.6f} s")
    assert elapsed < 0.2, elapsed
    assert rejected_bodies(engine) == [None]


@pytest.mark.parametrize("levels", [60, 64])
def test_retention_and_snapshot_at_900_extra_caller_frames(levels):
    nested = None
    for _ in range(levels - 1):
        nested = [nested]
    action = {"op": "u", "junk": nested}
    expected = canonical_json(action)

    def invoke(engine, frames):
        if frames:
            return invoke(engine, frames - 1)
        engine.step([action])

    previous_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(1000)
        for frames in (0, 900):
            engine = new_engine()
            invoke(engine, frames)
            body = rejected_bodies(engine)[0]
            assert body is not None, (levels, frames)
            assert canonical_json(body) == expected
            assert body is not action and body["junk"] is not nested
            retained_leaf, source_leaf = body["junk"], nested
            for _ in range(levels - 2):
                assert retained_leaf is not source_leaf
                retained_leaf, source_leaf = retained_leaf[0], source_leaf[0]
    finally:
        sys.setrecursionlimit(previous_limit)


@pytest.mark.parametrize("status", ["OK", "CONTROLLER_TIMEOUT"])
def test_abort_after_finish_preserves_footer_and_summary(status):
    engine = new_engine()
    if status == "OK":
        while not engine.done:
            engine.step([])
    else:
        engine.step([])
        engine.abort(status)
    summary = engine.summary()
    count = engine.replay.record_count
    engine.abort("CONTROLLER_CRASH")
    assert engine.summary() == summary
    assert engine.replay.records[-1]["status"] == status
    assert engine.replay.record_count == count
    assert not engine._broken


@pytest.mark.parametrize("operation", ["step", "reset"])
def test_calls_after_healthy_finish_do_not_break_engine(operation):
    engine = new_engine()
    while not engine.done:
        engine.step([])
    summary = engine.summary()
    with pytest.raises(RuntimeError, match="not active|already reset"):
        engine.step([]) if operation == "step" else engine.reset()
    assert not engine._broken
    engine.abort("CONTROLLER_CRASH")
    assert engine.summary() == summary


def test_second_reset_does_not_break_active_episode():
    engine = new_engine()
    with pytest.raises(RuntimeError, match="already reset"):
        engine.reset()
    assert not engine._broken
    assert engine.step([]) is not None


@pytest.mark.parametrize("failure", ["keyframe", "footer", "finalize"])
def test_abort_write_failure_is_terminal_and_raises_once(failure, tmp_path, monkeypatch):
    path = tmp_path / "abort.jsonl"
    writer = ReplayWriter(path, gzip=False)
    engine = new_engine(replay=writer)
    engine.step([])
    if failure == "finalize":

        def fail_fsync(_):
            raise OSError(28, "disk full on abort finalization")

        monkeypatch.setattr(replay_module.os, "fsync", fail_fsync)
    else:
        stream = writer._stream

        class FailRecord:
            def write(self, data):
                if f'"type":"{failure}"'.encode() in data:
                    raise OSError(28, "disk full on abort record")
                return stream.write(data)

            def close(self):
                stream.close()

        writer._stream = FailRecord()
    with pytest.raises(ReplayWriteError, match="replay write failed"):
        engine.abort("CONTROLLER_TIMEOUT")
    assert engine._broken and engine.done
    assert engine.status == "CONTROLLER_TIMEOUT"
    assert writer.closed and not path.exists()
    assert not writer.partial.exists()
    count = writer.record_count
    monkeypatch.setattr(engine, "_recorded_prefix_state", lambda: pytest.fail("rebuilt broken state"))
    engine.abort("EVAL_INFRA_ERROR")
    assert engine.status == "EVAL_INFRA_ERROR"
    with pytest.raises(RuntimeError, match="not active"):
        engine.step([])
    assert writer.record_count == count
