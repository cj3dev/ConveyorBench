"""Round 9: the byte-to-record layer, rebuilt as two small layers (bounded decompression + one line state
machine). (a) differential property test against the gzip module + split; (b) every hostile input from the
round 6-8 re-checks, each refused (or, where valid, accepted) within 2 s CPU with the right diagnostic."""

import gzip
import io
import json
import random
import time
import zlib

import pytest
from cb_validator.resim import MAX_LINE_BYTES, MAX_PHYSICAL_LINES, iter_replay, load_replay
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as hs


def G(b: bytes) -> bytes:
    return gzip.compress(b, mtime=0)


class ShortReads(io.RawIOBase):
    """A binary stream that returns short reads of random sizes and can fail after `fail_after` bytes."""

    def __init__(self, data: bytes, seed: int = 0, fail_after: int | None = None):
        self.data, self.pos, self.rng, self.fail_after = data, 0, random.Random(seed), fail_after

    def readable(self):
        return True

    def read(self, n=-1):
        if self.fail_after is not None and self.pos >= self.fail_after:
            raise OSError("injected read failure")
        n = len(self.data) - self.pos if n is None or n < 0 else n
        k = min(n, self.rng.randint(1, 70_000))
        if self.fail_after is not None:
            k = min(k, max(self.fail_after - self.pos, 0)) or k
        out = self.data[self.pos:self.pos + k]
        self.pos += len(out)
        return out


# ------------------------------------------------------------------ (a) differential property test

_scalar = hs.one_of(hs.integers(-2 ** 53 + 1, 2 ** 53 - 1), hs.text(max_size=12), hs.booleans(), hs.none())
_json = hs.recursive(_scalar, lambda kids: hs.lists(kids, max_size=4) | hs.dictionaries(hs.text(max_size=6), kids,
                                                                                         max_size=4), max_leaves=12)


def _reference(data: bytes) -> list:
    """What the reader must produce: gzip module + split on LF; blank = only space/tab/CR; json.loads each."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    lines = data.split(b"\n")
    return [json.loads(ln) for ln in lines if ln.translate(None, b" \t\r")]


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(values=hs.lists(_json, max_size=25), blanks=hs.lists(hs.sampled_from([b"", b" ", b"\t", b"\r", b" \t\r"]),
                                                            max_size=25),
       crlf=hs.booleans(), final_nl=hs.booleans(), cuts=hs.lists(hs.integers(0, 10_000), max_size=6),
       gz=hs.booleans(), pad=hs.booleans(), seed=hs.integers(0, 2 ** 16))
def test_reader_matches_gzip_and_split(values, blanks, crlf, final_nl, cuts, gz, pad, seed):
    eol = b"\r\n" if crlf else b"\n"
    lines = []
    for i, v in enumerate(values):
        lines.append(json.dumps(v, ensure_ascii=False).encode())
        if i < len(blanks):
            lines.append(blanks[i])
    raw = eol.join(lines) + (eol if final_nl and lines else b"")
    if gz:
        pts = sorted({min(c, len(raw)) for c in cuts}) + [len(raw)]
        pieces, prev = [], 0
        for p in pts:
            pieces.append(raw[prev:p])
            prev = p
        data = b"".join(G(x) + (b"\x00" * 3 if pad else b"") for x in pieces)
    else:
        data = raw
        if data[:2] == b"\x1f\x8b":
            return
    errors: list = []
    got = list(iter_replay(ShortReads(data, seed), errors))
    assert errors == [] and got == _reference(data)


# ------------------------------------------------------------------ (b) hostile inputs, each within 2 s CPU


def _passing_replay() -> bytes:
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    recs = simulate(scn, {})
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in recs).encode() + b"\n"


SCN, P = _passing_replay()


def _blank_bomb():
    co = zlib.compressobj(9, zlib.DEFLATED, 31)
    block = b"\n" * 2 ** 20
    return b"".join(co.compress(block) for _ in range(400)) + co.flush()


def _line_1000001(newline: bool):
    body, footer = P.rstrip(b"\n").rsplit(b"\n", 1)
    body += b"\n"
    return body + b"\n" * (MAX_PHYSICAL_LINES - body.count(b"\n")) + footer + (b"\n" if newline else b"")


HOSTILE = {
    "blank-line bomb": (_blank_bomb, "physical lines"),
    "VT before replay": (lambda: b" " * (2 ** 20 - 1) + b"\x0b" + P, "replay line 1: unparseable"),
    "FF before replay": (lambda: b" " * (2 ** 20 - 1) + b"\x0c" + P, "replay line 1: unparseable"),
    "5 MiB spaces, unterminated": (lambda: b" " * (5 * 2 ** 20) + P, f"longer than the {MAX_LINE_BYTES}-byte cap"),
    "5 MiB spaces, terminated": (lambda: b" " * (5 * 2 ** 20 - 1) + b"\n" + P,
                                 f"longer than the {MAX_LINE_BYTES}-byte cap"),
    "500,000 empty members": (lambda: G(b"") * 500_000, "gzip members"),
    "line 1,000,001 + newline": (lambda: _line_1000001(True), "physical lines"),
    "line 1,000,001, no newline": (lambda: _line_1000001(False), "physical lines"),
}


@pytest.mark.parametrize("name", list(HOSTILE))
def test_hostile_input_refused_within_two_cpu_seconds(name):
    make, diag = HOSTILE[name]
    data = make()
    t0 = time.process_time()
    res = score_file(SCN, ShortReads(data, 7))
    cpu = time.process_time() - t0
    assert res["success"] is False and any(diag in e for e in res["validator_errors"]), res["validator_errors"][:3]
    assert cpu < 2.0, cpu


def test_one_byte_members_after_a_near_cap_line_cost_linear_work():
    """r8 finding 1: 2,000 one-byte members after a ~4 MiB pending line used to rescan it per member (13.7 s)."""
    data = G(b" " * (MAX_LINE_BYTES - 32768)) + G(b" ") * 2000 + G(P)
    t0 = time.process_time()
    res = score_file(SCN, io.BytesIO(data))
    assert time.process_time() - t0 < 2.0
    assert res["validator_errors"] == [] and res["success"] is True     # leading spaces are JSON whitespace


@pytest.mark.parametrize("gz", [False, True])
@pytest.mark.parametrize("where", ["before footer", "after footer"])
def test_read_failure_is_one_reader_diagnostic(gz, where):
    """r8 finding 2: a read error (plaintext or gzip, before or after the footer) yields an invalid Result."""
    data = G(P) if gz else P
    cut = len(data) // 2 if where == "before footer" else len(data)
    res = score_file(SCN, ShortReads(data, 3, fail_after=cut))
    assert res["success"] is False
    assert sum("read failed" in e for e in res["validator_errors"]) == 1, res["validator_errors"][:3]


def test_passing_replay_is_clean_through_every_source():
    for data in (P, G(P), b"".join(G(ln + b"\n") for ln in P.splitlines())):
        res = score_file(SCN, ShortReads(data, 11))
        assert res["validator_errors"] == [] and res["success"] is True
    recs, errs = load_replay(io.BytesIO(P))
    assert errs == [] and len(recs) == P.count(b"\n")
