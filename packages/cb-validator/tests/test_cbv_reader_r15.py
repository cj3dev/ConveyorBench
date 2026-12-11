"""Round 15: the round-14 confirmation findings. (1) a caller exception that subclasses the reader's internal
sentinel is not trusted; (2) custom BaseException subclasses from caller objects are contained like any other
exception, while KeyboardInterrupt, SystemExit and GeneratorExit pass through by design."""

import gzip
import io
import json

import pytest
from cb_validator.resim import _ReadProblem
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


def _one_reader_diagnostic(res) -> None:
    assert res["success"] is False
    assert sum(e.startswith("replay:") for e in res["validator_errors"]) == 1, res["validator_errors"][:3]


class Poison(_ReadProblem):
    def __str__(self):
        raise RuntimeError("escaped")


class Halt(BaseException):
    pass


class HaltOnStr(Exception):
    def __str__(self):
        raise Halt()


class HaltMeta(type):
    def __getattribute__(cls, name):
        if name == "__name__":
            raise Halt()
        return super().__getattribute__(name)


class Text(str, metaclass=HaltMeta):
    pass


class Path:
    def __init__(self, exc):
        self.exc = exc

    def __fspath__(self):
        raise self.exc


class Stream(io.RawIOBase):
    """Serves `data`, then at position `at` calls `fail()` (which raises or returns a hostile object)."""

    def __init__(self, data: bytes, at: int, fail):
        self.data, self.pos, self.at, self.fail = data, 0, at, fail

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos >= self.at:
            return self.fail()
        n = min(len(self.data) - self.pos if n is None or n < 0 else n, self.at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


def _raise(exc):
    def fail():
        raise exc
    return fail


def test_caller_subclass_of_the_internal_sentinel_is_not_trusted():
    res = score_file(SCN, Path(Poison("x")))
    _one_reader_diagnostic(res)
    assert any(e.startswith("replay: cannot open") for e in res["validator_errors"])


def test_base_exception_from_fspath_is_contained():
    _one_reader_diagnostic(score_file(SCN, Path(Halt())))


def test_base_exception_from_a_read_property_is_contained():
    class Hostile:
        @property
        def read(self):
            raise Halt()
    _one_reader_diagnostic(score_file(SCN, Hostile()))


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
@pytest.mark.parametrize("where", ["first read", "mid-stream", "after the footer"])
@pytest.mark.parametrize("fail", [_raise(Halt()), _raise(HaltOnStr()), lambda: Text("bad")],
                         ids=["BaseException", "exception whose str raises BaseException", "metaclass raising"])
def test_base_exceptions_from_the_stream_are_contained(gz, where, fail):
    data = gzip.compress(P, mtime=0) if gz else P
    at = {"first read": 0, "mid-stream": len(data) // 2, "after the footer": len(data)}[where]
    _one_reader_diagnostic(score_file(SCN, Stream(data, at, fail)))


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_process_control_exceptions_propagate(exc):
    with pytest.raises(exc):
        score_file(SCN, Stream(P, len(P) // 2, _raise(exc())))


# ------------------------------------------------------------------ round-15 confirmation (INFO items)


def test_exact_sentinel_without_arguments_from_a_path_is_one_reader_diagnostic():
    _one_reader_diagnostic(score_file(SCN, Path(_ReadProblem())))


def test_a_disguised_base_exception_does_not_pass_as_process_control():
    class Disguised(BaseException):
        @property
        def __class__(self):
            return KeyboardInterrupt
    assert isinstance(Disguised(), KeyboardInterrupt)          # the disguise fools isinstance ...
    _one_reader_diagnostic(score_file(SCN, Stream(P, len(P) // 2, _raise(Disguised()))))   # ... but not the reader
