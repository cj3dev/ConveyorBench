"""Round 14: the round-13 re-check finding. An object of a hostile type (its metaclass raises when the class
name is read) returned by a caller's stream, at any position, is one reader diagnostic."""

import gzip
import io
import json

import pytest
from cb_validator.score import score_file
from cb_validator.sim import simulate
from cbv_helpers import arrival, line, truck


def _passing_replay():
    scn = line(length=1, horizon=5, trucks=[truck("A", 0, 4)],
               events=[arrival(0, 1, "IN1", "A"), arrival(0, 2, "IN1", "A", prio="EXPRESS")])
    return scn, "\n".join(json.dumps(r, separators=(",", ":")) for r in simulate(scn, {})).encode() + b"\n"


SCN, P = _passing_replay()


class HostileMeta(type):
    def __getattribute__(cls, name):
        if name == "__name__":
            raise RuntimeError("hostile class name")
        return super().__getattribute__(name)


class Text(str, metaclass=HostileMeta):
    pass


class Serves(io.RawIOBase):
    """Serves `data`, then returns a hostile `Text` object at position `at` (and on every later read)."""

    def __init__(self, data: bytes, at: int):
        self.data, self.pos, self.at = data, 0, at

    def readable(self):
        return True

    def read(self, n=-1):
        if self.pos >= self.at:
            return Text("bad")
        n = min(len(self.data) - self.pos if n is None or n < 0 else n, self.at - self.pos)
        out = self.data[self.pos:self.pos + n]
        self.pos += len(out)
        return out


@pytest.mark.parametrize("gz", [False, True], ids=["plain", "gzip"])
@pytest.mark.parametrize("where", ["first read", "mid-stream", "after the footer"])
def test_hostile_type_name_is_one_reader_diagnostic(gz, where):
    data = gzip.compress(P, mtime=0) if gz else P
    at = {"first read": 0, "mid-stream": len(data) // 2, "after the footer": len(data)}[where]
    res = score_file(SCN, Serves(data, at))
    assert res["success"] is False
    assert sum(e.startswith("replay:") for e in res["validator_errors"]) == 1, res["validator_errors"][:3]
