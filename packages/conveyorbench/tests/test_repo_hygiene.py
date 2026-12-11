"""Guards that hidden-set material and private assets never enter the public repository (spec 06 §8)."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FORBIDDEN_DIRS = ("hidden/", "private/", "reference/", "FactoryBench-private/")
FORBIDDEN_SPLITS = {"hidden-id", "hidden-shift", "canary"}


def _tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line]


def contains_hidden_split(value: object) -> bool:
    """True if any object at any depth carries provenance.split in a forbidden split (type-safe)."""
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            provenance = node.get("provenance")
            if isinstance(provenance, dict):
                split = provenance.get("split")
                if isinstance(split, str) and split in FORBIDDEN_SPLITS:
                    return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def test_hidden_split_detection_covers_nesting_and_odd_shapes():
    assert contains_hidden_split({"provenance": {"split": "hidden-id"}})
    assert contains_hidden_split([{"provenance": {"split": "hidden-shift"}}])
    assert contains_hidden_split({"bundle": [{"x": {"provenance": {"split": "canary"}}}]})
    assert not contains_hidden_split({"provenance": "generator-v1"})
    assert not contains_hidden_split({"provenance": {"split": ["hidden-id"]}})
    assert not contains_hidden_split({"provenance": {"split": "dev"}})


def test_no_private_paths_are_tracked():
    bad = [f for f in _tracked_files() if any(part in f for part in FORBIDDEN_DIRS)]
    assert not bad, f"private paths tracked: {bad}"


def test_no_hidden_split_scenarios_are_tracked():
    bad = []
    for f in _tracked_files():
        if not f.endswith(".json"):
            continue
        try:
            data = json.loads((ROOT / f).read_text())
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if contains_hidden_split(data):
            bad.append(f)
    assert not bad, f"hidden-split scenarios tracked: {bad}"


def test_no_key_material_files_are_tracked():
    bad = [f for f in _tracked_files() if f.endswith((".key", ".pem")) or "secret" in f.lower()]
    assert not bad, f"key-like files tracked: {bad}"
