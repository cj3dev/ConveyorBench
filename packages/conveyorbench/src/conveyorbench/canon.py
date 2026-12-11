"""Canonical JSON and hashing shared by ConveyorBench components (spec 03 section 4.4, 07 section 5).

Canonical JSON: UTF-8, keys sorted, no insignificant whitespace, integers only (floats are rejected so
that every language produces identical bytes). The independent validator re-implements this on purpose;
it must never import this module.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

GENESIS = "0" * 64
MAX_SAFE_INT = (1 << 53) - 1


class CanonicalError(ValueError):
    """Raised when data cannot be represented canonically (floats, non-string keys, unsupported types)."""


def _check(obj: Any, path: str) -> None:
    # Keep linked path components, formatting only an error's path. Repeatedly
    # concatenating full paths makes long keys in nested data quadratic.
    def location(link) -> str:
        parts = []
        while link is not None:
            link, key, mapping = link
            parts.append(f".{key}" if mapping else f"[{key}]")
        return path + "".join(reversed(parts))

    active: set[int] = set()
    pending = [(iter(((None, obj),)), None, False, None)]
    while pending:
        children, parent, mapping, container_id = pending[-1]
        try:
            key, value = next(children)
        except StopIteration:
            pending.pop()
            if container_id is not None:
                active.remove(container_id)
            continue
        if mapping and not isinstance(key, str):
            raise CanonicalError(f"non-string key {key!r} at {location(parent)}")
        link = (parent, key, mapping) if key is not None else None
        if value is None or isinstance(value, (bool, str)):
            continue
        if isinstance(value, int):
            if not -MAX_SAFE_INT <= value <= MAX_SAFE_INT:
                raise CanonicalError(f"integer outside the JavaScript safe range at {location(link)}")
            continue
        if isinstance(value, float):
            raise CanonicalError(f"float not allowed in canonical data at {location(link)}")
        if isinstance(value, (list, tuple, dict)):
            container_id = id(value)
            if container_id in active:
                raise CanonicalError(f"circular reference at {location(link)}")
            active.add(container_id)
            mapping = isinstance(value, dict)
            children = iter(value.items()) if mapping else enumerate(value)
            pending.append((children, link, mapping, container_id))
            continue
        raise CanonicalError(f"unsupported type {type(value).__name__} at {location(link)}")


def canonical_json(obj: Any) -> bytes:
    """Return the canonical UTF-8 encoding of ``obj``."""
    _check(obj, "$")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
        "utf-8"
    )


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_hash(obj: Any) -> str:
    """SHA-256 hex digest of the canonical JSON of ``obj`` (scenario identity, keyframe state_hash)."""
    return sha256_hex(canonical_json(obj))


def chain_hash(prev_hex: str, record_without_h: dict) -> str:
    """Replay hash chain step: SHA-256(bytes.fromhex(prev) || canonical_json(record without 'h'))."""
    if "h" in record_without_h:
        raise CanonicalError("record passed to chain_hash must not contain 'h'")
    return hashlib.sha256(bytes.fromhex(prev_hex) + canonical_json(record_without_h)).hexdigest()


def footer_seal(footer: dict) -> str:
    """Seal of a replay footer (cbr/0.2): the chain step applied to the footer itself.

    seal = SHA-256(bytes.fromhex(footer["fingerprint"]) || canonical_json(footer without "seal")).

    The footer is written after the last chained record, so in fbr/0.1 nothing covered its `ticks`,
    `status` and `engine_metrics`: a status could be edited without touching any hash. `fingerprint`
    keeps its meaning (the last chained `h`), so trace fingerprints are unaffected by the seal.
    Like the chain it is unkeyed: it proves the file is internally consistent, not who wrote it.
    """
    body = {key: value for key, value in footer.items() if key != "seal"}
    return chain_hash(body["fingerprint"], body)
