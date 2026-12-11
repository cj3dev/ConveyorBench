"""Round 13: the round-12 re-check findings. (1) an exception whose __str__ raises, a stream whose `read` attribute
raises, and a path whose __fspath__ raises are each one reader diagnostic; (2) the compressed cap and (3) the
content cap act at byte positions, so records and diagnostics are identical for any read boundaries."""

import gzip
import io
import json

import pytest
from cb_validator.resim import iter_replay
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck


def G(b: bytes) -> bytes:
    return gzip.compress(b, mtime=0)


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


class Reads(io.RawIOBase):
    def __init__(self, data: bytes, chunk: int | None = None):
        self.data, self.pos, self.chunk = data, 0, chunk

    def readable(self):
        return True

    def read(self, n=-1):
        n = len(self.data) - self.pos if n is None or n < 0 else n
        if self.chunk is not None:
            n = min(n, self.chunk)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


PATTERNS = [None, 1, 3, 97, 4093]


def _read_all(data: bytes, **caps):
    """(records, errors) for the same bytes under every read pattern."""
    out = []
    for chunk in PATTERNS:
        errors: list = []
        records = list(iter_replay(Reads(data, chunk), errors, **caps))
        out.append((records, errors))
    return out


def _one_reader_diagnostic(res) -> None:
    assert res["success"] is False
    assert sum(e.startswith("replay:") for e in res["validator_errors"]) == 1, res["validator_errors"][:3]


# ------------------------------------------------------------------ finding 1


class Unprintable(Exception):
    def __str__(self):
        raise RuntimeError("no text for you")


class Raising(io.RawIOBase):
    def __init__(self, data: bytes, at: int):
        self.data, self.pos, self.at = data, 0, at

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos >= self.at:
            raise Unprintable()
        n = min(len(self.data) - self.pos if n is None or n < 0 else n, self.at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
@pytest.mark.parametrize("where", ["first read", "mid-stream"])
def test_exception_with_a_raising_str_is_one_reader_diagnostic(gz, where):
    data = G(P) if gz else P
    _one_reader_diagnostic(score_file(SCN, Raising(data, 0 if where == "first read" else len(data) // 2)))


def test_stream_whose_read_attribute_raises_is_one_reader_diagnostic():
    class Hostile:
        @property
        def read(self):
            raise RuntimeError("no read for you")
    _one_reader_diagnostic(score_file(SCN, Hostile()))


def test_path_whose_fspath_raises_is_one_reader_diagnostic():
    class BadPath:
        def __fspath__(self):
            raise TypeError("not a path")
    res = score_file(SCN, BadPath())
    _one_reader_diagnostic(res)
    assert any(e.startswith("replay: cannot open") for e in res["validator_errors"])


# ------------------------------------------------------------------ finding 2: compressed cap at a byte position


def test_compressed_cap_diagnostics_do_not_depend_on_read_boundaries():
    results = _read_all(G(P) + b"x" * 10_000, max_compressed=8192)
    assert all(r == results[0] for r in results), [r[1] for r in results]
    assert results[0][1], "the junk must be refused"


@pytest.mark.parametrize("cap_delta,ok", [(0, True), (-1, False)])
def test_compressed_cap_is_exact(cap_delta, ok):
    data = G(P)
    results = _read_all(data, max_compressed=len(data) + cap_delta)
    assert all(r == results[0] for r in results)
    records, errors = results[0]
    assert (errors == [] and len(records) == P.count(b"\n")) is ok, errors


# ------------------------------------------------------------------ finding 3: content cap at a byte position


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
def test_content_cap_stops_after_the_same_line_for_every_read_pattern(gz):
    raw = b"0\n" * 20
    results = _read_all(G(raw) if gz else raw, max_decompressed=10)
    assert all(r == results[0] for r in results), [(len(r[0]), r[1]) for r in results]
    records, errors = results[0]
    assert records == [0] * 5 and len(errors) == 1 and "stopped after line 5" in errors[0], errors


def test_content_cap_is_exact():
    raw = b"0\n" * 20
    for cap, ok in ((len(raw), True), (len(raw) - 1, False)):
        results = _read_all(raw, max_decompressed=cap)
        assert all(r == results[0] for r in results)
        assert (results[0][1] == []) is ok
