"""Round 10: the round-9 re-check findings. (1) a read that returns None or str, or raises ValueError, ends
reading with one diagnostic instead of looking like EOF or escaping; (2) the gzip magic survives a one-byte first
read; (3) zero padding counts toward the no-output cap even when another member follows it; (4) the terminated
5 MiB whitespace line is refused with fixed-size reads (the random short reads of the round-9 test also tripped
the round-8 reader's partial-line check, so that test passed on the regression it targets)."""

import gzip
import io
import json

import pytest
from cb_validator.resim import MAX_LINE_BYTES
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck

NO_OUTPUT_CAP = 4 * 2 ** 20   # resim.MAX_GZIP_BYTES_WITHOUT_OUTPUT (asserted below; round 8 had no such name)


def G(b: bytes) -> bytes:
    return gzip.compress(b, mtime=0)


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


class Scripted(io.RawIOBase):
    """Serves `data` in reads of at most n bytes. `first` caps the size of the first read; at position `none_at`
    one read returns None (a non-blocking stream with nothing ready) before the rest is served."""

    def __init__(self, data: bytes, *, first: int | None = None, none_at: int = -1):
        self.data, self.pos, self.first, self.none_at = data, 0, first, none_at

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos == self.none_at:
            self.none_at = -1
            return None
        n = len(self.data) - self.pos if n is None or n < 0 else n
        if self.first is not None:
            n, self.first = min(n, self.first), None
        if self.pos < self.none_at:
            n = min(n, self.none_at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


def _one_read_failure(res) -> None:
    assert res["success"] is False
    errs = res["validator_errors"]
    assert sum("read failed" in e for e in errs) == 1, errs[:3]
    assert sum(e.startswith("replay:") for e in errs) == 1, errs[:4]     # round 11: exactly one reader diagnostic


# ------------------------------------------------------------------ finding 1


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
def test_none_from_a_nonblocking_read_is_not_eof(gz):
    """A post-footer record follows the None; reading it normally is an error, so None must not end reading.
    With gzip the None falls on a member boundary, where an EOF would otherwise be legitimate."""
    data = G(P) + G(b"null\n") if gz else P + b"null\n"
    assert score_file(SCN, io.BytesIO(data))["success"] is False
    _one_read_failure(score_file(SCN, Scripted(data, none_at=len(G(P)) if gz else len(P))))


def test_closed_stream_is_one_reader_diagnostic():
    stream = io.BytesIO(P)
    stream.close()
    _one_read_failure(score_file(SCN, stream))        # ValueError("I/O operation on closed file") must not escape


def test_text_stream_is_one_reader_diagnostic():
    _one_read_failure(score_file(SCN, io.StringIO(P.decode())))


# ------------------------------------------------------------------ finding 2


@pytest.mark.parametrize("data", [G(P), P, b"".join(G(ln + b"\n") for ln in P.splitlines())],
                         ids=["gzip", "plain", "member per line"])
def test_one_byte_first_read_gives_the_same_score(data):
    normal = score_file(SCN, io.BytesIO(data))
    short = score_file(SCN, Scripted(data, first=1))
    assert normal["success"] is True and normal["validator_errors"] == []
    assert short == normal


# ------------------------------------------------------------------ finding 3


def test_no_output_cap_constant():   # control: guards the literal used above
    from cb_validator.resim import MAX_GZIP_BYTES_WITHOUT_OUTPUT

    assert MAX_GZIP_BYTES_WITHOUT_OUTPUT == NO_OUTPUT_CAP


@pytest.mark.parametrize("pad", [NO_OUTPUT_CAP + 1, 4_227_072])
def test_padding_before_another_member_counts_toward_the_no_output_cap(pad):
    res = score_file(SCN, io.BytesIO(G(P) + b"\0" * pad + G(b"\n")))
    assert res["success"] is False
    assert any("without output" in e for e in res["validator_errors"]), res["validator_errors"][:3]


def test_padding_under_the_cap_between_members_is_tolerated():   # control: must pass before and after
    res = score_file(SCN, io.BytesIO(G(P[:100]) + b"\0" * 70_000 + G(P[100:])))
    assert res["validator_errors"] == [] and res["success"] is True


# ------------------------------------------------------------------ finding 4


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
def test_terminated_whitespace_line_over_the_cap_with_fixed_size_reads(gz):
    data = b" " * (5 * 2 ** 20 - 1) + b"\n" + P
    res = score_file(SCN, io.BytesIO(G(data) if gz else data))
    assert res["success"] is False
    assert any(f"longer than the {MAX_LINE_BYTES}-byte cap" in e for e in res["validator_errors"]), \
        res["validator_errors"][:3]
