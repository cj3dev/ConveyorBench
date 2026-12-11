"""Capped streaming replay verification, with disk-backed presentation records.

The packaged schema is the reachable ReplayRecord subset of the authoritative
wire contract. Tests pin it to that contract. No simulation runs during inspection.
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path

from cb_validator.resim import iter_replay

from conveyorbench.canon import canonical_hash, canonical_json, chain_hash, footer_seal

from .replay import refuse_other_formats
from .text import display_values

_DEFS = json.loads(Path(__file__).with_name("replay-schema.json").read_text())["$defs"]


def _pattern_matches(pattern: str, value: str) -> bool:
    r"""A schema `pattern` as JSON Schema (ECMAScript) reads it.

    The contract's patterns are written `^...$`. In ECMAScript `$` matches only at the very end of the
    string; in Python it also matches before a final newline, so "S-dev-nominal-001\n" would pass here and
    fail in the viewer and in every JSON Schema validator. `\Z` is Python's end-of-string anchor.
    """
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + "\\Z"
    return re.search(pattern, value) is not None


def _matches(value, schema, *, relaxed_text=False):
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if relaxed_text and name == "PrintableText":
            return isinstance(value, str) and 1 <= len(value) <= 200
        return _matches(value, _DEFS[name], relaxed_text=relaxed_text)
    if "oneOf" in schema:
        return sum(_matches(value, s, relaxed_text=relaxed_text) for s in schema["oneOf"]) == 1
    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        return False
    if "enum" in schema and not any(type(value) is type(v) and value == v for v in schema["enum"]):
        return False
    kind = schema.get("type")
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "boolean": bool,
        "null": type(None),
    }
    if kind and type(value) is not types[kind]:
        return False
    if kind == "object":
        if not set(schema.get("required", ())) <= value.keys():
            return False
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", {})
        for key, child in value.items():
            rule = props.get(key, extra)
            if rule is False or (
                isinstance(rule, dict) and not _matches(child, rule, relaxed_text=relaxed_text)
            ):
                return False
    elif kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            return False
        prefix = schema.get("prefixItems", [])
        for i, child in enumerate(value):
            rule = prefix[i] if i < len(prefix) else schema.get("items", {})
            if rule is False or not _matches(child, rule, relaxed_text=relaxed_text):
                return False
        if schema.get("uniqueItems") and len({canonical_json(v) for v in value}) != len(value):
            return False
    elif kind == "string":
        if len(value) > schema.get("maxLength", len(value)):
            return False
        if "pattern" in schema and not _pattern_matches(schema["pattern"], value):
            return False
    elif kind == "integer":
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            return False
    return True


class _Records(Sequence):
    """Only offsets remain in memory; slices are views over a bounded spool."""

    def __init__(self, stream, offsets, indices=None):
        self.stream, self.offsets = stream, offsets
        self.indices = range(len(offsets)) if indices is None else indices

    def __len__(self):
        return len(self.indices)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return _Records(self.stream, self.offsets, self.indices[index])
        self.stream.seek(self.offsets[self.indices[index]])
        return display_values(json.loads(self.stream.readline()))


def _references(record, header):
    segments = {s["id"]: s for s in header["layout"]["segments"]}
    nodes = {n["id"]: n for n in header["layout"]["nodes"]}
    zones = {z["id"] for z in header["layout"]["zones"]}
    if record["type"] == "header":
        for segment in segments.values():
            if segment["from"] not in nodes or segment["to"] not in nodes or segment["zone"] not in zones:
                raise ValueError("replay shape: segment references unknown node or zone")
    elif record["type"] == "tick":
        for _, _, segment in record["vio"]:
            if segment not in segments:
                raise ValueError(f"replay shape: violation references unknown segment {segment!r}")
        for _, source, target, _ in record["tx"]:
            if source not in segments and source not in nodes or target not in segments:
                raise ValueError("replay shape: transfer references unknown segment or node")
        for _, chute, _ in record["dl"]:
            if chute not in nodes or nodes[chute]["kind"] != "CHUTE":
                raise ValueError("replay shape: bin entry references unknown chute")
        for kind, target, *_ in record["st"]:
            if target not in (segments if kind == "seg" else nodes):
                raise ValueError("replay shape: status references unknown segment or node")
        for event in record["ev"]:
            if event["kind"] == "ARRIVAL" and (
                event["dock"] not in nodes or nodes[event["dock"]]["kind"] != "INDUCT"
            ):
                raise ValueError("replay shape: arrival references unknown dock")
    elif record["type"] == "keyframe":
        for segment in record["state"]["belts"]:
            if segment not in segments:
                raise ValueError("replay shape: keyframe references unknown segment")
        for field, kind in (("queues", "INDUCT"), ("bins", "CHUTE")):
            for node in record["state"][field]:
                if node not in nodes or nodes[node]["kind"] != kind:
                    raise ValueError(f"replay shape: keyframe references unknown {kind}")


@contextmanager
def verified_replay(path, *, unverified=False):
    errors = []
    issues = []
    offsets = []
    header = None
    previous = None
    footer = None
    ticks = 0
    with tempfile.TemporaryFile(mode="w+b") as spool:
        for position, record in enumerate(iter_replay(path, errors)):
            if errors:
                raise ValueError(errors[0])
            # The validator's reader yields any JSON value; record shape is checked here.
            if not isinstance(record, dict):
                raise ValueError(f"replay shape: record {position} is not an object")  # noqa: TRY004 - reported as a shape error
            kind = record.get("type")
            name = {
                "header": "ReplayHeader",
                "tick": "ReplayTick",
                "keyframe": "ReplayKeyframe",
                "footer": "ReplayFooter",
            }.get(kind) if isinstance(kind, str) else None
            if name is None:
                raise ValueError(f"replay shape: record {position} has an unknown type")
            if position == 0 and kind == "header":
                refuse_other_formats(record.get("format"))  # before the shape check, for a clear message
            schema = _DEFS[name]
            if not _matches(record, schema):
                if not _matches(record, schema, relaxed_text=True):
                    raise ValueError(f"replay shape: invalid {kind} record {position}")
                if len(issues) < 5:
                    issues.append("record text violates printable ASCII contract")
            # Canonicalization also rejects floats, unsafe integers and lone surrogates.
            data = canonical_json(record)
            if position == 0:
                if kind != "header":
                    raise ValueError("replay shape: first record must be header")
                header = record
                previous = canonical_hash(record)
            elif header is None or kind == "header" or footer is not None:
                raise ValueError("replay shape: unexpected header or record after footer")
            elif kind == "footer":
                footer = record
                if footer["fingerprint"] != previous and len(issues) < 5:
                    issues.append("footer fingerprint does not verify")
                # The seal covers ticks, status and engine_metrics; a missing seal already failed the shape check.
                if footer["seal"] != footer_seal(footer) and len(issues) < 5:
                    issues.append("footer seal does not verify (ticks, status or engine_metrics were changed)")
                if footer["ticks"] != ticks:
                    raise ValueError("replay shape: footer tick count mismatch")
            else:
                expected = chain_hash(previous, {k: v for k, v in record.items() if k != "h"})
                if record["h"] != expected and len(issues) < 5:
                    issues.append(f"{kind} hash chain does not verify at record {position}")
                previous = expected
                if kind == "tick":
                    if record["t"] != ticks or ticks >= header["horizon"]:
                        raise ValueError("replay shape: tick order or horizon mismatch")
                    ticks += 1
                elif record["t"] != ticks - 1:
                    raise ValueError("replay shape: keyframe tick mismatch")
                elif record["state_hash"] != canonical_hash(record["state"]) and len(issues) < 5:
                    issues.append("keyframe state_hash does not verify")
            _references(record, header)
            offsets.append(spool.tell())
            spool.write(data + b"\n")
        if errors:
            raise ValueError(errors[0])
        if header is None:
            raise ValueError("replay shape: missing header")
        if footer is None:
            issues.append("footer missing; fingerprint cannot verify")
        elif footer["status"] == "OK" and ticks != header["horizon"]:
            raise ValueError("replay shape: incomplete OK episode")
        warning = "UNVERIFIED: " + "; ".join(issues) if issues else None
        if warning and not unverified:
            raise ValueError(warning + "; use --unverified to inspect anyway")
        yield _Records(spool, offsets), warning
