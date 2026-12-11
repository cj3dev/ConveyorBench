"""Small stdlib validator for the keywords used by the Scenario contract."""

from __future__ import annotations

import re
from typing import Any

from ._schema import DEFS


def _pattern_matches(pattern: str, value: str) -> bool:
    r"""A schema `pattern` as JSON Schema (ECMAScript) reads it.

    The contract's patterns are written `^...$`. In ECMAScript `$` matches only at the very end of the
    string; in Python it also matches before a final newline, so "S-dev-nominal-001\n" would pass here and
    fail in the viewer and in every JSON Schema validator. `\Z` is Python's end-of-string anchor.
    """
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + "\\Z"
    return re.search(pattern, value) is not None


def _check(value: Any, rule: dict, path: str) -> list[str]:
    if "$ref" in rule:
        return _check(value, DEFS[rule["$ref"].rsplit("/", 1)[1]], path)
    if "oneOf" in rule:
        variants = rule["oneOf"]
        if isinstance(value, dict) and "kind" in value:
            tagged = []
            for child in variants:
                resolved = DEFS[child["$ref"].rsplit("/", 1)[1]] if "$ref" in child else child
                tag = resolved.get("properties", {}).get("kind", {})
                if tag.get("const") == value["kind"]:
                    tagged.append(child)
            if tagged:
                variants = tagged
        matches = sum(not _check(value, child, path) for child in variants)
        return [] if matches == 1 else [f"schema {path}: must match exactly one variant"]
    kind = rule.get("type")
    valid = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "integer": type(value) is int,
        "string": isinstance(value, str),
        "boolean": type(value) is bool,
        "null": value is None,
    }
    if kind and not valid[kind]:
        return [f"schema {path}: expected {kind}"]
    if "const" in rule and (type(value) is not type(rule["const"]) or value != rule["const"]):
        return [f"schema {path}: wrong constant"]
    if "enum" in rule and value not in rule["enum"]:
        return [f"schema {path}: invalid enum value"]
    errors = []
    if type(value) is int:
        if value < rule.get("minimum", value) or value > rule.get("maximum", value):
            errors.append(f"schema {path}: integer out of range")
    elif isinstance(value, str):
        if len(value) > rule.get("maxLength", len(value)) or (
            "pattern" in rule and not _pattern_matches(rule["pattern"], value)
        ):
            errors.append(f"schema {path}: invalid string")
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0) or len(value) > rule.get("maxItems", len(value)):
            errors.append(f"schema {path}: invalid array length")
        if rule.get("uniqueItems") and any(v in value[:i] for i, v in enumerate(value)):
            errors.append(f"schema {path}: duplicate array entries")
        prefix = rule.get("prefixItems", [])
        for i, child in enumerate(value):
            child_rule = prefix[i] if i < len(prefix) else rule.get("items", {})
            errors.extend(_check(child, child_rule, f"{path}[{i}]"))
    elif isinstance(value, dict):
        props = rule.get("properties", {})
        for key in rule.get("required", []):
            if key not in value:
                errors.append(f"schema {path}.{key}: required")
        for key, child in value.items():
            if not isinstance(key, str):
                errors.append(f"schema {path}: object keys must be strings")
                continue
            child_rule = props.get(key, rule.get("additionalProperties", {}))
            if child_rule is False:
                errors.append(f"schema {path}.{key}: unknown field")
            elif isinstance(child_rule, dict):
                errors.extend(_check(child, child_rule, f"{path}.{key}"))
    return errors


def validate_scenario(scenario: Any) -> list[str]:
    return _check(scenario, DEFS["Scenario"], "$")
