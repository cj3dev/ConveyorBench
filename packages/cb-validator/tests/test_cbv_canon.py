import hashlib
import json

import pytest
from cb_validator.canon import (
    CanonicalError,
    canonical_bytes,
    canonical_json,
    chain_step,
    header_chain,
    sha256_hex,
)


def test_sorted_keys_no_whitespace_utf8():
    obj = {"b": 1, "a": [1, "é", None, True], "c": {"z": 0, "y": "x"}}
    assert canonical_json(obj) == '{"a":[1,"é",null,true],"b":1,"c":{"y":"x","z":0}}'
    assert canonical_bytes(obj) == '{"a":[1,"é",null,true],"b":1,"c":{"y":"x","z":0}}'.encode()


@pytest.mark.parametrize("bad", [1.0, {"a": [1, 2.5]}, [float("nan")], {"x": float("inf")}, {1: 2}, {"s": {1, 2}}])
def test_rejects_floats_and_non_json(bad):
    with pytest.raises(CanonicalError):
        canonical_json(bad)


def test_rejects_unencodable_and_too_deep():
    with pytest.raises(CanonicalError):
        canonical_bytes("\ud800")
    deep = []
    for _ in range(100000):
        deep = [deep]
    with pytest.raises(CanonicalError):
        canonical_json(deep)


def test_hash_chain_definition():
    header = {"type": "header", "x": 1}
    h0 = header_chain(header)
    assert h0 == hashlib.sha256(b'{"type":"header","x":1}').hexdigest()
    rec = {"type": "tick", "t": 0, "h": "ignored"}
    h1 = chain_step(h0, rec)
    assert h1 == hashlib.sha256(bytes.fromhex(h0) + b'{"t":0,"type":"tick"}').hexdigest()
    assert sha256_hex({"a": 1}) == hashlib.sha256(json.dumps({"a": 1}, separators=(",", ":")).encode()).hexdigest()
