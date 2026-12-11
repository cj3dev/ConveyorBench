"""Round 11: the round-10 re-check findings plus one scenario rule.
(1) a returned buffer that cannot be converted (a released memoryview) is one reader diagnostic, at any position;
(2) the no-output cap counts a following member's header together with the padding before it, with the same
verdict for any read boundaries; (3) a reader failure yields exactly one "replay:" diagnostic (the empty-replay
diagnostic no longer shares that prefix); (4) an event at or beyond the horizon makes the scenario invalid, as
the engine refuses to load it (spec 03 structural event rules)."""

import gzip
import io
import json
import struct
import zlib

import pytest
from cb_validator.resim import MAX_GZIP_BYTES_WITHOUT_OUTPUT as C
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck
from cbv_helpers import score_checked as score


def G(b: bytes) -> bytes:
    return gzip.compress(b, mtime=0)


def member_with_fname(data: bytes, fname_len: int) -> bytes:
    """A valid gzip member whose header carries an FNAME of fname_len bytes (RFC 1952)."""
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = co.compress(data) + co.flush()
    header = b"\x1f\x8b\x08\x08" + b"\x00\x00\x00\x00" + b"\x00\xff" + b"n" * fname_len + b"\x00"
    return header + body + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


def _released() -> memoryview:
    view = memoryview(b"")
    view.release()
    return view


class Served(io.RawIOBase):
    """Serves `data` in reads of at most `chunk` bytes; at position `bad_at` one read returns `bad()` instead."""

    def __init__(self, data: bytes, *, chunk: int | None = None, bad_at: int = -1, bad=None):
        self.data, self.pos, self.chunk, self.bad_at, self.bad = data, 0, chunk, bad_at, bad

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos == self.bad_at:
            self.bad_at = -1
            return self.bad()
        n = len(self.data) - self.pos if n is None or n < 0 else n
        if self.chunk is not None:
            n = min(n, self.chunk)
        if self.pos < self.bad_at:
            n = min(n, self.bad_at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


def _one_reader_diagnostic(res) -> None:
    assert res["success"] is False
    errs = res["validator_errors"]
    assert sum(e.startswith("replay:") for e in errs) == 1, errs[:4]


# ------------------------------------------------------------------ finding 1


@pytest.mark.parametrize("where", ["first read", "mid-member", "after the footer"])
def test_released_memoryview_is_one_reader_diagnostic(where):
    data = G(P) if where == "mid-member" else P + b"null\n" if where == "after the footer" else P
    at = {"first read": 0, "mid-member": len(data) // 2, "after the footer": len(P)}[where]
    _one_reader_diagnostic(score_file(SCN, Served(data, bad_at=at, bad=_released)))


# ------------------------------------------------------------------ finding 2


@pytest.mark.parametrize("chunk", [None, 97, 4096], ids=["whole reads", "97-byte reads", "4 KiB reads"])
def test_padding_plus_next_member_header_exceed_the_no_output_cap(chunk):
    data = G(P) + b"\0" * (C - 1000) + member_with_fname(b"\n", 50_000)
    assert gzip.decompress(data) == P + b"\n"                     # valid for the gzip module
    res = score_file(SCN, Served(data, chunk=chunk))
    assert res["success"] is False
    assert any("without output" in e for e in res["validator_errors"]), res["validator_errors"][:3]


@pytest.mark.parametrize("chunk", [None, 97], ids=["whole reads", "97-byte reads"])
def test_named_member_after_small_padding_is_accepted(chunk):
    """Control: a normal-sized FNAME after padding well under the cap still scores (must pass before and after)."""
    data = G(P[:100]) + b"\0" * 1000 + member_with_fname(P[100:], 40)
    res = score_file(SCN, Served(data, chunk=chunk))
    assert res["validator_errors"] == [] and res["success"] is True


# ------------------------------------------------------------------ finding 3


def test_reader_failure_before_any_record_has_one_replay_prefixed_diagnostic():
    stream = io.BytesIO(P)
    stream.close()
    res = score_file(SCN, stream)
    _one_reader_diagnostic(res)
    assert any(e.startswith("record 0: missing") for e in res["validator_errors"]), res["validator_errors"]


def test_empty_replay_is_still_an_error_without_the_reader_prefix():
    res = score(SCN, [], controller="c")
    assert res["success"] is False
    assert any(e.startswith("record 0: missing") for e in res["validator_errors"])
    assert not any(e.startswith("replay:") for e in res["validator_errors"])


# ------------------------------------------------------------------ scenario rule: events within [0, horizon)


@pytest.mark.parametrize("tick", [5, 6, 100])
def test_event_at_or_beyond_the_horizon_invalidates_the_scenario(tick):
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS"),
                       {"t": tick, "kind": "SEGMENT_FAULT_START", "seg": "s1", "event": "F1"}])
    for res in (score(scn, [json.loads(ln) for ln in P.splitlines()], controller="c"), score_file(scn, io.BytesIO(P))):
        assert res["success"] is False
        assert any("outside the horizon" in e for e in res["validator_errors"]), res["validator_errors"][:3]
