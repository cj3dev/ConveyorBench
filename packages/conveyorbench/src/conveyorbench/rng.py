"""Keyed, portable, unpredictable randomness for scenario generation (spec 03 sections 2.3 and 4.4).

HMAC-SHA256 in counter mode: block_i = HMAC-SHA256(key, stream || 0x00 || i as 8-byte big-endian).
Each 32-byte block yields four unsigned 64-bit integers, consumed in byte order. Without the key the
stream is unpredictable, so a controller cannot infer future arrivals from past ones.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import MutableSequence, Sequence
from typing import TypeVar

T = TypeVar("T")

_U64 = 1 << 64
MAX_SAFE_INT = (1 << 53) - 1
MIN_KEY_BYTES = 16
# The SHA-256 block size. HMAC uses a key of up to one block as it is, and REPLACES a longer key by
# its SHA-256 digest. The release publishes exactly that digest as the key's commitment
# (KEY-COMMITMENTS.sha256, controller_seed_secret_sha256 in every evaluation manifest). So for a key
# of 65 bytes or more, bytes.fromhex(commitment) is itself a working key: anyone who reads the
# commitment could regenerate every exam day and every controller seed. Such a key is refused
# everywhere a key is used, instead of being accepted and silently weakened.
MAX_KEY_BYTES = 64


def check_hmac_key(key: bytes, *, what: str = "key", minimum: int = 0) -> bytes:
    """Return the key as bytes, or refuse it. The message never contains key material."""
    if not isinstance(key, (bytes, bytearray)):
        raise TypeError(f"{what} must be bytes")
    if len(key) < minimum:
        raise ValueError(f"{what} must be at least {minimum} bytes")
    if len(key) > MAX_KEY_BYTES:
        raise ValueError(
            f"{what} must be at most {MAX_KEY_BYTES} bytes: HMAC-SHA256 replaces a longer key by its "
            "SHA-256, which is exactly the published key commitment"
        )
    return bytes(key)


def read_key_file(path: str | os.PathLike[str], *, what: str = "key", minimum: int = MIN_KEY_BYTES) -> bytes:
    """Read a key file. Exactly one encoding is accepted: the file's bytes are the key.

    Nothing is stripped and nothing is tolerated. A file that starts or ends with whitespace (for
    example the newline an editor or `echo` appends) is refused: stripping it would make two different
    files the same key, and keeping it would make the newline part of the key (64 hex characters plus
    a newline is 65 bytes, see MAX_KEY_BYTES). Key files are written without a final newline.
    """
    with open(path, "rb") as handle:
        data = handle.read(MAX_KEY_BYTES + 2)  # enough to tell "too long" without reading a large file
    if data != data.strip():
        raise ValueError(
            f"{what} file starts or ends with whitespace (for example a final newline); "
            "a key file must hold exactly the key bytes"
        )
    return check_hmac_key(data, what=what, minimum=minimum)


class KeyedRng:
    def __init__(self, key: bytes, stream: str) -> None:
        key = check_hmac_key(key, what="key", minimum=MIN_KEY_BYTES)
        if "\x00" in stream:
            raise ValueError("stream names may not contain NUL")
        self._key = key
        self._stream = stream
        self._prefix = stream.encode("utf-8") + b"\x00"
        self._counter = 0
        self._buf: list[int] = []

    @property
    def stream(self) -> str:
        return self._stream

    def fork(self, substream: str) -> KeyedRng:
        """Independent child stream; draws from the child never perturb the parent.

        Labels may not contain '/' or NUL, so distinct fork paths can never name the same stream.
        """
        _check_label(substream)
        return KeyedRng(self._key, f"{self._stream}/{substream}")

    def u64(self) -> int:
        if not self._buf:
            block = hmac.new(self._key, self._prefix + self._counter.to_bytes(8, "big"), hashlib.sha256).digest()
            self._counter += 1
            self._buf = [int.from_bytes(block[i : i + 8], "big") for i in (24, 16, 8, 0)]
        return self._buf.pop()

    def randbelow(self, n: int) -> int:
        """Uniform integer in [0, n) by rejection sampling (no modulo bias)."""
        if not 0 < n <= _U64:
            raise ValueError("n must be in [1, 2**64]")
        limit = _U64 - (_U64 % n)
        while True:
            x = self.u64()
            if x < limit:
                return x % n

    def randint(self, lo: int, hi: int) -> int:
        """Uniform integer in [lo, hi] inclusive."""
        if hi < lo:
            raise ValueError("hi must be >= lo")
        return lo + self.randbelow(hi - lo + 1)

    def chance_per_mille(self, p: int) -> bool:
        if not 0 <= p <= 1000:
            raise ValueError("p must be in [0, 1000]")
        return self.randbelow(1000) < p

    def choice(self, seq: Sequence[T]) -> T:
        if not seq:
            raise ValueError("empty sequence")
        return seq[self.randbelow(len(seq))]

    def weighted_index(self, weights: Sequence[int]) -> int:
        total = sum(weights)
        if total <= 0 or any(w < 0 for w in weights):
            raise ValueError("weights must be non-negative with a positive sum")
        r = self.randbelow(total)
        acc = 0
        for i, w in enumerate(weights):
            acc += w
            if r < acc:
                return i
        raise AssertionError("unreachable")

    def shuffle(self, items: MutableSequence[T]) -> None:
        """In-place Fisher-Yates from the end."""
        for i in range(len(items) - 1, 0, -1):
            j = self.randbelow(i + 1)
            items[i], items[j] = items[j], items[i]


def _check_label(label: str) -> None:
    if not label or "/" in label or "\x00" in label:
        raise ValueError("fork labels must be non-empty and contain neither '/' nor NUL")


def derive_controller_seed(release_secret: bytes, scenario_sha256: str) -> int:
    """controller_seed = first 8 bytes of HMAC-SHA256(secret, sha256 bytes || b'controller') >> 11 (53 bits)."""
    release_secret = check_hmac_key(release_secret, what="controller seed secret")
    digest = hmac.new(release_secret, bytes.fromhex(scenario_sha256) + b"controller", hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big") >> 11
