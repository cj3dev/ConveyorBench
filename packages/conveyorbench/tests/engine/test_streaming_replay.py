"""Streaming output must preserve the old one-shot encoding and bound memory."""

from __future__ import annotations

import gc
import gzip
import io
import tracemalloc

import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.engine import Engine, ReplayWriter, load_scenario, read_replay
from conveyorbench.engine import replay as replay_module
from test_fingerprints import FIXTURES, SCENARIOS, _load, scripted_actions

from conftest import make_scenario


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
@pytest.mark.parametrize("mode", ["noop", "scripted"])
def test_streamed_gzip_matches_prechange_writer(path, mode, tmp_path):
    output = tmp_path / "episode.gz"
    writer = ReplayWriter(output)
    engine = Engine(_load(path), controller_seed=5, replay=writer)
    obs = engine.reset()
    while obs is not None:
        obs = engine.step(scripted_actions(engine, obs) if mode == "scripted" else [])
    # Exactly the pre-change _flush algorithm: one joined canonical byte string,
    # one GzipFile.write, empty filename, mtime=0, default compression level.
    data = b"".join(canonical_json(record) + b"\n" for record in writer.records)
    expected = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=expected, mtime=0) as handle:
        handle.write(data)
    assert output.read_bytes() == expected.getvalue()
    assert list(replay_module.iter_replay(output)) == writer.records


@pytest.mark.parametrize("compressed", [False, True])
def test_nonretaining_writer_memory_is_constant(compressed, tmp_path):
    fixture = Engine(_load(FIXTURES / "dev-nominal-001.json.gz"), controller_seed=5)
    fixture.reset()
    fixture.step([])
    header, tick = fixture.replay.records[:2]
    output = tmp_path / ("bounded.gz" if compressed else "bounded.jsonl")
    writer = ReplayWriter(output, retain=False)
    writer.write_header(header)
    tracemalloc.start()
    try:
        for t in range(3600):
            writer.write_tick(dict(tick, t=t))
            if t == 599:
                gc.collect()
                short, _ = tracemalloc.get_traced_memory()
        gc.collect()
        long, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert long <= short + 128 * 1024, (short, long)
    assert writer.records == []
    writer.write_footer(ticks=3600, status="OK", engine_metrics={})
    assert writer.record_count == 3602
    assert writer.bytes_written == sum(len(canonical_json(r)) + 1 for r in replay_module.iter_replay(output))
    assert writer.last_record["type"] == "footer"


@pytest.mark.parametrize("retain", [True, False])
def test_stream_is_written_before_footer_and_published_after_fsync(retain, tmp_path, monkeypatch):
    output = tmp_path / "episode.jsonl"
    writer = ReplayWriter(output, retain=retain)
    writer.write_header({"type": "header"})
    # Larger than the file buffer: bytes must reach the partial file while active.
    for t in range(20):
        writer.write_tick({"type": "tick", "t": t, "payload": "x" * 1024})
    partial = output.with_name(output.name + ".partial")
    assert not output.exists()
    assert partial.read_bytes().startswith(b'{"type":"header"}\n')
    events = []
    original_fsync, original_replace = replay_module.os.fsync, replay_module.os.replace

    def fsync(fd):
        events.append("fsync")
        return original_fsync(fd)

    def replace(src, dst):
        events.append("replace")
        return original_replace(src, dst)

    monkeypatch.setattr(replay_module.os, "fsync", fsync)
    monkeypatch.setattr(replay_module.os, "replace", replace)
    writer.write_footer(ticks=20, status="OK", engine_metrics={})
    assert events == ["fsync", "replace"]
    assert output.exists() and not partial.exists()
    assert read_replay(output)[-1]["type"] == "footer"


@pytest.mark.parametrize("existing", [False, True])
def test_mid_episode_write_failure_never_publishes(existing, tmp_path, monkeypatch):
    output = tmp_path / "episode.jsonl"
    if existing:
        output.write_bytes(b"previous complete episode")
    writer = ReplayWriter(output, retain=False)
    writer.write_header({"type": "header"})
    original = writer._stream

    class FailedStream:
        def write(self, data):
            original.write(data[:10])
            raise OSError("injected disk full")

        def close(self):
            original.close()

    monkeypatch.setattr(writer, "_stream", FailedStream())
    with pytest.raises(OSError, match="replay.*injected disk full"):
        writer.write_tick({"type": "tick", "t": 0})
    assert writer.closed
    with pytest.raises(RuntimeError, match="closed"):
        writer.write_footer(ticks=1, status="OK", engine_metrics={})
    assert output.read_bytes() == b"previous complete episode" if existing else not output.exists()
    # A failed replay is never read again; left behind it would only fill the disk that just failed.
    assert not output.with_name(output.name + ".partial").exists()


@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_publish_failure_never_exposes_complete_filename(operation, tmp_path, monkeypatch):
    output = tmp_path / "episode.gz"
    writer = ReplayWriter(output, retain=False)
    writer.write_header({"type": "header"})

    def fail(*args):
        raise OSError("injected publish failure")

    monkeypatch.setattr(replay_module.os, operation, fail)
    with pytest.raises(OSError, match="replay.*injected publish failure"):
        writer.write_footer(ticks=0, status="OK", engine_metrics={})
    assert writer.closed and not output.exists()
    assert list(tmp_path.iterdir()) == [], "the partial file must be removed"


def test_write_failure_is_still_reported_when_the_partial_cannot_be_removed(tmp_path, monkeypatch):
    output = tmp_path / "episode.gz"
    writer = ReplayWriter(output, retain=False)
    writer.write_header({"type": "header"})

    def fail(*args):
        raise OSError("injected failure")

    monkeypatch.setattr(replay_module.os, "fsync", fail)
    monkeypatch.setattr(replay_module.os, "unlink", fail)
    with pytest.raises(replay_module.ReplayWriteError, match="could not be removed.*injected failure"):
        writer.write_footer(ticks=0, status="OK", engine_metrics={})
    assert writer.closed and not output.exists()


def test_nonretaining_engine_summary_and_abort(tmp_path):
    scenario = load_scenario(make_scenario(horizon=65))
    writer = ReplayWriter(tmp_path / "episode.gz", retain=False)
    engine = Engine(scenario, controller_seed=1, replay=writer)
    engine.reset()
    for _ in range(61):
        engine.step([])
    engine.abort("CONTROLLER_CRASH")
    footer = read_replay(writer.path)[-1]
    assert engine.summary()["fingerprint"] == footer["fingerprint"]
    assert engine.summary()["counts"] == footer["engine_metrics"]
    assert writer.records == []


def test_path_none_keeps_existing_in_memory_behavior():
    writer = ReplayWriter(None, retain=False)
    writer.write_header({"type": "header"})
    writer.write_tick({"type": "tick", "t": 0})
    writer.write_footer(ticks=1, status="OK", engine_metrics={})
    assert len(writer.records) == 3


@pytest.mark.parametrize("compressed", [False, True])
def test_iter_replay_is_lazy_and_bounds_decompressed_lines(compressed, tmp_path):
    limit = 4 * 1024 * 1024
    output = tmp_path / ("lines.gz" if compressed else "lines.jsonl")
    data = b'{"type":"header"}\n' + b" " * (limit + 1) + b"\n"
    output.write_bytes(gzip.compress(data, mtime=0) if compressed else data)
    records = replay_module.iter_replay(output)
    assert next(records) == {"type": "header"}
    with pytest.raises(ValueError, match=r"line 2.*4 MiB"):
        next(records)


@pytest.mark.parametrize("compressed", [False, True])
def test_iter_replay_accepts_limit_and_reports_bad_json(compressed, tmp_path):
    output = tmp_path / ("lines.gz" if compressed else "lines.jsonl")
    # The 4 MiB bound includes the newline and is measured before UTF-8 decoding.
    data = b'"' + b"x" * (4 * 1024 * 1024 - 3) + b'"\n\n{bad}\n'
    output.write_bytes(gzip.compress(data, mtime=0) if compressed else data)
    records = replay_module.iter_replay(output)
    assert len(next(records)) == 4 * 1024 * 1024 - 3
    with pytest.raises(ValueError, match="line 3"):
        next(records)
