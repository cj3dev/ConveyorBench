"""HMAC keys longer than the SHA-256 block (64 bytes) are refused (audit finding IN-03).

HMAC replaces a key longer than its block size by the key's SHA-256. The release publishes exactly that value as
the key's commitment (KEY-COMMITMENTS.sha256, the evaluation manifest's controller_seed_secret_sha256), so for a
65-byte key the published commitment would itself be a working key: it regenerates every exam day and every
controller seed. The first two tests show the property on plain hmac; the rest show that no entry point takes
such a key.
"""

from __future__ import annotations

import hashlib
import hmac

import pytest
from conveyorbench.rng import (
    MAX_KEY_BYTES,
    KeyedRng,
    check_hmac_key,
    derive_controller_seed,
    read_key_file,
)
from conveyorbench.scenarios.generate import generate

SHA = "ab" * 32


def key_of(length: int) -> bytes:
    return bytes(range(1, 256))[:length] if length <= 255 else bytes(length)


def test_the_block_size_is_64_bytes():
    assert MAX_KEY_BYTES == hashlib.sha256().block_size == 64


@pytest.mark.parametrize("length", [65, 96])
def test_why_a_long_key_equals_its_own_commitment(length):
    key = key_of(length)
    commitment = hashlib.sha256(key).digest()  # what the release would publish
    message = b"factorybench/0.1/hidden-id/NOMINAL/1/params\x00" + bytes(8)
    assert hmac.new(key, message, hashlib.sha256).digest() == hmac.new(commitment, message, hashlib.sha256).digest()


def test_a_64_byte_key_does_not_equal_its_commitment():
    key = key_of(64)
    commitment = hashlib.sha256(key).digest()
    message = b"m"
    assert hmac.new(key, message, hashlib.sha256).digest() != hmac.new(commitment, message, hashlib.sha256).digest()


def test_keyed_rng_accepts_64_bytes():
    assert KeyedRng(key_of(64), "s").u64() == KeyedRng(key_of(64), "s").u64()


@pytest.mark.parametrize("length", [65, 96])
def test_keyed_rng_refuses_long_keys(length):
    with pytest.raises(ValueError, match="at most 64 bytes"):
        KeyedRng(key_of(length), "s")


def test_keyed_rng_keeps_its_minimum():
    with pytest.raises(ValueError, match="at least 16 bytes"):
        KeyedRng(key_of(15), "s")
    KeyedRng(key_of(16), "s")


def test_controller_seed_accepts_64_bytes():
    assert 0 <= derive_controller_seed(key_of(64), SHA) < 1 << 53


@pytest.mark.parametrize("length", [65, 96])
def test_controller_seed_refuses_long_secrets(length):
    with pytest.raises(ValueError, match="at most 64 bytes"):
        derive_controller_seed(key_of(length), SHA)


@pytest.mark.parametrize("length", [65, 96])
def test_generate_refuses_long_keys(length):
    with pytest.raises(ValueError, match="at most 64 bytes"):
        generate("NOMINAL", key=key_of(length), key_id="k", index=1, split="hidden-id")


def test_check_hmac_key_returns_bytes_and_refuses_other_types():
    assert check_hmac_key(bytearray(key_of(32)), what="k") == key_of(32)
    with pytest.raises(TypeError):
        check_hmac_key("a" * 32, what="k")


# ------------------------------------------------------------------ key files: exactly one encoding


def test_a_key_file_holds_exactly_the_key_bytes(tmp_path):
    path = tmp_path / "k.key"
    path.write_bytes(b"0123456789abcdef" * 4)
    assert read_key_file(path, what="test key") == b"0123456789abcdef" * 4


@pytest.mark.parametrize("tail", [b"\n", b"\r\n", b" ", b"\t"])
def test_a_trailing_newline_is_refused_not_stripped_and_not_kept(tmp_path, tail):
    path = tmp_path / "k.key"
    path.write_bytes(b"0123456789abcdef" * 4 + tail)  # 64 hex characters plus a newline: 65 bytes
    with pytest.raises(ValueError, match="whitespace"):
        read_key_file(path, what="test key")


def test_leading_whitespace_is_refused(tmp_path):
    path = tmp_path / "k.key"
    path.write_bytes(b"\n" + b"0123456789abcdef" * 2)
    with pytest.raises(ValueError, match="whitespace"):
        read_key_file(path, what="test key")


@pytest.mark.parametrize("length", [65, 96, 5000])
def test_a_long_key_file_is_refused(tmp_path, length):
    path = tmp_path / "k.key"
    path.write_bytes(b"k" * length)
    with pytest.raises(ValueError, match="at most 64 bytes"):
        read_key_file(path, what="test key")


def test_a_short_or_empty_key_file_is_refused(tmp_path):
    path = tmp_path / "k.key"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="at least 16 bytes"):
        read_key_file(path, what="test key")
    path.write_bytes(b"k" * 15)
    with pytest.raises(ValueError, match="at least 16 bytes"):
        read_key_file(path, what="test key")


def test_the_error_never_shows_the_key(tmp_path):
    path = tmp_path / "k.key"
    path.write_bytes(b"VERY-SECRET-VALUE-0123456789\n")
    with pytest.raises(ValueError) as caught:
        read_key_file(path, what="test key")
    assert "VERY-SECRET" not in str(caught.value)
