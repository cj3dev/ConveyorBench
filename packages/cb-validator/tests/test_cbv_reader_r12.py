"""Round 12: the round-11 re-check findings, fixed by design rather than by another accounting patch.
(1) whatever a caller's stream does (raise any exception, return a buffer subclass) is one reader diagnostic or the
same result as plain bytes; (2) and (3): zlib is fed fixed GZIP_SLICE slices at fixed stream offsets, so every
decision depends only on the bytes. The no-output cap is documented as "padding plus output-free decompress calls,
up to one slice of slack after output"; these tests pin that contract and the boundary independence."""

import gzip
import io
import json
import random
import struct
import zlib

import pytest
from cb_validator.resim import GZIP_SLICE
from cb_validator.resim import MAX_GZIP_BYTES_WITHOUT_OUTPUT as C
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck


def G(b: bytes) -> bytes:
    return gzip.compress(b, mtime=0)


def gz_member(deflate: bytes, data: bytes, header: bytes = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff") -> bytes:
    return header + deflate + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)


def stored(data: bytes, final: bool) -> bytes:
    return bytes([1 if final else 0]) + struct.pack("<HH", len(data), len(data) ^ 0xFFFF) + data


def named_member(data: bytes, fname_len: int) -> bytes:
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    return gz_member(co.compress(data) + co.flush(), data,
                     b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff" + b"n" * fname_len + b"\x00")


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


class Reads(io.RawIOBase):
    """Serves `data` in reads of at most `chunk` bytes (or random sizes with `seed`)."""

    def __init__(self, data: bytes, *, chunk: int | None = None, seed: int | None = None):
        self.data, self.pos, self.chunk = data, 0, chunk
        self.rng = random.Random(seed) if seed is not None else None

    def readable(self):
        return True

    def read(self, n=-1):
        n = len(self.data) - self.pos if n is None or n < 0 else n
        if self.chunk is not None:
            n = min(n, self.chunk)
        if self.rng is not None:
            n = min(n, self.rng.randint(1, 9000))
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


def _verdicts(data: bytes) -> list:
    """(success, errors) for the same bytes under several read patterns."""
    patterns = [io.BytesIO(data), Reads(data, chunk=97), Reads(data, chunk=GZIP_SLICE - 3), Reads(data, seed=5)]
    if len(data) < 200_000:
        patterns.append(Reads(data, chunk=1))
    return [(r["success"], r["validator_errors"]) for r in (score_file(SCN, s) for s in patterns)]


# ------------------------------------------------------------------ finding 1


class Exploding(io.RawIOBase):
    def __init__(self, data: bytes, at: int, exc: BaseException):
        self.data, self.pos, self.at, self.exc = data, 0, at, exc

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos >= self.at:
            raise self.exc
        n = min(len(self.data) - self.pos if n is None or n < 0 else n, self.at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


@pytest.mark.parametrize("exc", [RuntimeError("x"), EOFError("x"), BufferError("x"), TypeError("x"), KeyError("x")],
                         ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("where", ["first read", "mid-member", "after the footer"])
def test_any_exception_from_the_stream_is_one_reader_diagnostic(exc, where):
    data = G(P) if where == "mid-member" else P + b"null\n" if where == "after the footer" else P
    at = {"first read": 0, "mid-member": len(data) // 2, "after the footer": len(P)}[where]
    res = score_file(SCN, Exploding(data, at, exc))
    assert res["success"] is False
    assert sum(e.startswith("replay:") for e in res["validator_errors"]) == 1, res["validator_errors"][:3]


class Weird(bytearray):
    def __bytes__(self):
        raise TypeError("bad buffer")


def test_buffer_subclass_reads_like_plain_bytes():
    """Conversion uses the buffer protocol, never __bytes__: a bytearray subclass gives the same Result."""
    class Stream(io.RawIOBase):
        def __init__(self, data):
            self.data, self.pos = data, 0

        def readable(self):
            return True

        def read(self, n=-1):
            out = self.data[self.pos:self.pos + (n if n and n > 0 else len(self.data))]
            self.pos += len(out)
            return Weird(out)
    for data in (P, G(P)):
        assert score_file(SCN, Stream(data)) == score_file(SCN, io.BytesIO(data))


def test_an_integer_from_read_is_a_failure_not_zero_bytes():
    class IntStream(io.RawIOBase):
        def readable(self):
            return True

        def read(self, n=-1):
            return 5
    res = score_file(SCN, IntStream())
    assert res["success"] is False and sum(e.startswith("replay:") for e in res["validator_errors"]) == 1


# ------------------------------------------------------------------ findings 2 and 3: the bytes decide


def test_empty_stored_blocks_after_output_same_verdict_for_every_read_pattern():
    """r11 finding 2: one member, a nonfinal stored block with P, 839,061 empty stored blocks, a final block."""
    deflate = stored(P, False) + b"\x00\x00\x00\xff\xff" * 839_061 + stored(b"\n", True)
    data = gz_member(deflate, P + b"\n")
    assert gzip.decompress(data) == P + b"\n"
    verdicts = _verdicts(data)
    assert all(v == verdicts[0] for v in verdicts), [v[0] for v in verdicts]


def test_trailer_after_output_is_never_charged_to_the_header():
    """r11 finding 3: a header just under the cap followed by output is accepted, whatever the read pattern."""
    data = G(P) + named_member(b"\n", C - 21)
    assert all(v == (True, []) for v in _verdicts(data))


def test_padding_plus_next_header_over_the_cap_is_rejected_for_every_read_pattern():
    data = G(P) + b"\0" * (C - 1000) + named_member(b"\n", 50_000)
    verdicts = _verdicts(data)
    assert all(v == verdicts[0] for v in verdicts)
    assert verdicts[0][0] is False and any("without output" in e for e in verdicts[0][1])


@pytest.mark.parametrize("pad,ok", [(C, True), (C + 1, False)])
def test_padding_is_counted_exactly(pad, ok):
    data = G(P[:100]) + b"\0" * pad + G(P[100:])
    verdicts = _verdicts(data)
    assert all(v == verdicts[0] for v in verdicts)
    assert verdicts[0][0] is ok


def test_output_free_run_beyond_the_cap_plus_one_slice_is_rejected():
    """The documented contract: an output-free run longer than the cap plus one slice is always rejected."""
    deflate = stored(P, False) + b"\x00\x00\x00\xff\xff" * ((C + 2 * GZIP_SLICE) // 5) + stored(b"\n", True)
    verdicts = _verdicts(gz_member(deflate, P + b"\n"))
    assert all(v == verdicts[0] for v in verdicts)
    assert verdicts[0][0] is False and any("without output" in e for e in verdicts[0][1])
