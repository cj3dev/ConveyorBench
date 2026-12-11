import hashlib
import json
import sys

import pytest
from conveyorbench.canon import GENESIS, CanonicalError, canonical_hash, canonical_json, chain_hash


def test_canonical_json_sorts_keys_and_strips_whitespace():
    assert (
        canonical_json({"b": 1, "a": [1, 2, {"d": True, "c": None}]})
        == b'{"a":[1,2,{"c":null,"d":true}],"b":1}'
    )


def test_canonical_json_rejects_floats_anywhere():
    with pytest.raises(CanonicalError):
        canonical_json({"a": [1, 2.5]})


def test_canonical_json_rejects_non_string_keys():
    with pytest.raises(CanonicalError):
        canonical_json({1: "x"})


def test_canonical_hash_matches_sha256_of_canonical_bytes():
    assert canonical_hash({"b": 1, "a": 2}) == hashlib.sha256(b'{"a":2,"b":1}').hexdigest()


def test_chain_hash_links_previous_value():
    rec = {"type": "tick", "t": 0}
    h1 = chain_hash(GENESIS, rec)
    assert h1 == hashlib.sha256(bytes(32) + b'{"t":0,"type":"tick"}').hexdigest()
    assert chain_hash(h1, rec) != h1


def test_chain_hash_refuses_record_with_h():
    with pytest.raises(CanonicalError):
        chain_hash(GENESIS, {"h": "x"})


def test_canonical_json_rejects_unsafe_integers():
    canonical_json({"ok": 2**53 - 1, "neg": -(2**53 - 1)})
    with pytest.raises(CanonicalError):
        canonical_json({"item": 2**53 + 1})
    with pytest.raises(CanonicalError):
        canonical_json([-(2**53)])


@pytest.mark.parametrize("bad", [2.5, {1: "x"}, object()])
def test_canonical_check_at_900_extra_frames(bad):
    value = bad
    for _ in range(150):
        value = [value]

    def invoke(frames):
        if frames:
            return invoke(frames - 1)
        return canonical_json(value)

    previous_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(1000)
        with pytest.raises(CanonicalError):
            invoke(900)
    finally:
        sys.setrecursionlimit(previous_limit)


@pytest.mark.parametrize(
    "value",
    [None, [True, False, 0, -(2**53 - 1)], {"é": '雪\\\n"', "a": [1, None]}, (1, {"a": ()}), {"": {}}],
)
def test_iterative_check_preserves_documented_encoding(value):
    assert canonical_json(value) == json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
