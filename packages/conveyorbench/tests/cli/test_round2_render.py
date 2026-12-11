"""Render work must be bounded even for a self-consistent hostile replay."""

import pytest
from conveyorbench.cli import main as cli
from conveyorbench.cli import replay
from test_cli_replay import golden_replay
from test_review_replay import write_records


def test_total_path_points_capped(tmp_path, monkeypatch, capsys):
    _, records = golden_replay(3, tmp_path)
    records[0]["layout"]["segments"][0]["path"] = [[0, 0], [1, 0]] * 10
    path = tmp_path / "points.jsonl"
    write_records(path, records, rechain=True)
    monkeypatch.setattr(replay, "MAX_RENDER_PATH_POINTS", 10, raising=False)
    assert cli.main(["render", str(path), "--tick", "3"]) == 2
    assert "path points" in capsys.readouterr().err


def test_total_drawn_cells_capped(tmp_path, monkeypatch, capsys):
    path, _ = golden_replay(3, tmp_path)
    monkeypatch.setattr(replay, "MAX_RENDER_DRAWN_CELLS", 1, raising=False)
    assert cli.main(["render", str(path), "--tick", "3"]) == 2
    assert "drawn cells" in capsys.readouterr().err


def test_local_view_clips_before_rasterizing(tmp_path, monkeypatch):
    _, records = golden_replay(3, tmp_path)
    records[0]["layout"]["segments"][0]["path"] = [[-999999, 0], [999999, 0]]
    real = replay._line
    visited = []

    def counted(*args, **kwargs):
        for point in real(*args, **kwargs):
            visited.append(point)
            assert len(visited) < 500, "rasterized points outside the view"
            yield point

    monkeypatch.setattr(replay, "_line", counted)
    output = replay.render(records, 3, "DV1")
    assert "item 1: s3[1]" in output
    assert 1 < len(visited) < 500


@pytest.mark.parametrize("around", [[], ["--around", "DV1"]])
def test_review_folded_path_reproduction_is_bounded(around, tmp_path, capsys):
    _, records = golden_replay(3, tmp_path)
    records[0]["layout"]["segments"][0]["path"] = [[0, 0], [9999, 0]] * 1000
    path = tmp_path / "folded.jsonl"
    write_records(path, records, rechain=True)
    assert cli.main(["render", str(path), "--tick", "3", *around]) == 0
    assert "item 1: s3[1]" in capsys.readouterr().out


def test_clipped_line_matches_bresenham_in_every_direction():
    # Independent recurrence pins pixel placement while the implementation
    # skips directly to the visible indices (including reversed slopes/ties).
    for x in range(-7, 8):
        for y in range(-7, 8):
            start, end = (0, 0), (x, y)
            expected = []
            px, py = start
            dx, dy = abs(x), -abs(y)
            sx, sy = (1 if x > 0 else -1), (1 if y > 0 else -1)
            error = dx + dy
            while True:
                if -3 <= px <= 3 and -2 <= py <= 2:
                    expected.append((px, py))
                if (px, py) == end:
                    break
                doubled = 2 * error
                if doubled >= dy:
                    error += dy
                    px += sx
                if doubled <= dx:
                    error += dx
                    py += sy
            assert list(replay._line(start, end, (-3, 3, -2, 2))) == expected


@pytest.mark.parametrize("error", [MemoryError(), OverflowError("too big")])
def test_resource_failure_has_one_line_diagnostic(error, monkeypatch, capsys):
    def fail(_):
        raise error

    monkeypatch.setattr(cli, "_dispatch", fail)
    assert cli.main(["render", "unused", "--tick", "0"]) == 2
    diagnostic = capsys.readouterr().err
    assert len(diagnostic.splitlines()) == 1
    assert "resource limit" in diagnostic and type(error).__name__ in diagnostic


@pytest.mark.parametrize("command", ["render", "explain"])
def test_recomputed_chain_discloses_consistency_only(command, tmp_path, capsys):
    _, records = golden_replay(3, tmp_path)
    records[1]["note"] = [["forged but self-consistent", None]]
    path = tmp_path / "recomputed.jsonl"
    write_records(path, records, rechain=True)
    assert cli.main([command, str(path), "--tick", "0"]) == 0
    output = capsys.readouterr().out
    assert "Integrity proves consistency, not legality or provenance" in output
