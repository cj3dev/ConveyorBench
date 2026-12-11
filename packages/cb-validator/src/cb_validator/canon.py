"""Canonical JSON and the cbr/0.2 replay hash chain and footer seal (cb_validator's own copy; stdlib only).

Canonical JSON = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False),
encoded as UTF-8. Floats are rejected anywhere in the value, as are non-JSON types and non-string keys.
"""

from __future__ import annotations

import hashlib
import json

__all__ = ["OLDER_REPLAY_FORMATS", "REPLAY_FORMAT", "CanonicalError", "canonical_bytes", "canonical_json",
           "chain_step", "footer_seal", "header_chain", "sha256_hex"]

REPLAY_FORMAT = "cbr/0.2"            # the only format this validator reads
OLDER_REPLAY_FORMATS = ("fbr/0.1",)  # unsealed footer: refused with a message that says so


class CanonicalError(ValueError):
    """The value cannot be canonicalized (float, non-JSON type, non-string key, too deep, unencodable)."""


def _check(obj) -> None:
    stack = [obj]
    while stack:
        o = stack.pop()
        if o is None or isinstance(o, (bool, int, str)):
            continue
        if isinstance(o, float):
            raise CanonicalError("floats are not allowed in canonical JSON")
        if isinstance(o, dict):
            for k, v in o.items():
                if not isinstance(k, str):
                    raise CanonicalError("object keys must be strings")
                stack.append(v)
        elif isinstance(o, (list, tuple)):
            stack.extend(o)
        else:
            raise CanonicalError(f"type {type(o).__name__} is not JSON")


def canonical_json(obj) -> str:
    _check(obj)
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (RecursionError, ValueError, TypeError) as exc:  # e.g. nesting deeper than the recursion limit
        raise CanonicalError(str(exc)[:200]) from None


def canonical_bytes(obj) -> bytes:
    text = canonical_json(obj)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalError("string is not encodable as UTF-8") from exc


def sha256_hex(obj) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def header_chain(header: dict) -> str:
    """Chain value of the header record: SHA-256(canonical(header))."""
    return sha256_hex(header)


def chain_step(prev_hex: str, record: dict) -> str:
    """h of a tick/keyframe record: SHA-256(bytes.fromhex(prev) || canonical(record without 'h'))."""
    body = {k: v for k, v in record.items() if k != "h"}
    return hashlib.sha256(bytes.fromhex(prev_hex) + canonical_bytes(body)).hexdigest()


def footer_seal(footer: dict) -> str:
    """Seal of the footer record (spec 07 section 5, schema ReplayFooter.seal):
    SHA-256(bytes.fromhex(footer.fingerprint) || canonical(footer without 'seal')).

    The same step as a tick's h, applied to the footer body, so `ticks`, `status` and `engine_metrics` are
    bound to the chain. `fingerprint` stays the last chained h. Raises ValueError/TypeError/KeyError if the
    fingerprint is not hex and CanonicalError if the footer cannot be canonicalized; callers report that."""
    body = {k: v for k, v in footer.items() if k != "seal"}
    return hashlib.sha256(bytes.fromhex(body["fingerprint"]) + canonical_bytes(body)).hexdigest()
