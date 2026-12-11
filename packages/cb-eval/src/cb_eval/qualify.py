"""Qualify one prepared private candidate from frozen controller evaluations (candidate calibration only).

Inputs are a protocol frozen before the private draw, a binding written after preparation and
before any controller evaluation, and the operator's record of exactly one binding run per
controller role. Everything is validated against files, checksums and identities before any
gate is computed. This module never reads key material (it uses commitments), never chooses
between runs, and never retries. Its verdict covers candidate feasibility and difficulty only;
the release gates listed in ``EXTERNAL_PENDING`` stay pending whatever it says.

SHA-256 receipts detect changes relative to retained commitments. They are not signatures and
do not protect against an operator who replaces the entire history.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import traceback
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from conveyorbench.canon import canonical_hash

from . import evidence, stats
from .release import parse_frozen_set, set_text

SPLITS = {"hidden-id": 30, "hidden-shift": 10}  # days per family
FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")
CELLS = tuple(f"{split}:{family}" for split in SPLITS for family in FAMILIES)
REFERENCES = ("ref_a", "ref_b")
TRIVIAL = ("noop", "trivial_random", "trivial_nearest", "trivial_all_stop", "trivial_recirculate")
ROLES = (*REFERENCES, "noop", "naive", "safe_static", *TRIVIAL[1:])
ALLOWED_FLAGS = {"nondeterministic", "timing_sensitive"}
CATEGORIES = {"necessary_bound", "surge_storage", "surge_fifo_slack", "surge_merge_deadline"}
HEX64 = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

# Frozen gate definitions. The protocol must repeat this object exactly, so neither the
# protocol nor the code can relax a threshold alone. Fractions are [numerator, denominator].
GATES = {
    "version": "fb-qualify-gates/0.1",
    "generator_rejection_max": [1, 5],
    "generator_rejection_population": "each split x family; rejected draws / (accepted + rejected)",
    "rejection_categories": "operator audit receipt required; absent means pending",
    "reference_min_success": [97, 100],
    "reference_population": "each reference separately, each raw split; failures include crashes and wall exhaustion",
    "keep_predicate": "ref_a.success OR ref_b.success (official selected results)",
    "reference_filter_max": [1, 5],
    "reference_filter_population": "both-fail days per family, raw, splits pooled",
    "headroom_min": [2, 5],
    "headroom_population": "hidden-id raw and hidden-id kept; max single-reference successes minus safe_static",
    "noop": "zero successes; every day S1 observed zero on every listed run and S2 zero; unknown blocks",
    "naive_s1_hazmat_more_than": [1, 2],
    "safe_static_nominal_more_than": [1, 2],
    "safe_static_disrupt_at_most": [1, 3],
    "profile_population": "raw and kept each; splits pooled within the named family or hazmat set",
    "trivial_roles": list(TRIVIAL),
    "trivial_successes_max": 0,
    "trivial_fg": "sum FG <= safe_static sum FG in each split x family cell, raw and kept; empty cell blocks",
    "anchor_order": ["fg descending", "energy ascending", "role ascending"],
}

EXTERNAL_PENDING = (
    "alternative_valid_controllers",
    "known_bad_classification",
    "trace_mutation_corpus",
    "impossible_canaries",
    "reference_provenance_and_review",
    "fresh_host_repeatability",
    "adversarial_agents",
    "model_pilot",
    "public_release_approval",
)

WALL = "R_SUBMISSION_WALL"
ZERO_FINGERPRINT = "0" * 64

ERROR_CODES = (
    "PROTOCOL",
    "BINDING",
    "CANDIDATE",
    "RECEIPT",
    "RUNS",
    "EVIDENCE",
    "IDENTITY",
    "SAFETY",
    "OUTPUT",
    "INTERNAL",
    "USAGE",
    "INTERRUPT",
)


class QualificationError(ValueError):
    """A contract violation. ``code`` is public; the message is private (it may name days)."""

    def __init__(self, code: str, detail: str) -> None:
        assert code in ERROR_CODES
        super().__init__(detail)
        self.code = code


def _fail(code: str, detail: str):
    raise QualificationError(code, detail)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _no_constant(name):
    raise ValueError(f"non-finite JSON number {name}")


def _json(data: bytes, code: str):
    try:
        return json.loads(data, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except ValueError as error:
        _fail(code, f"invalid JSON: {error}")


def _keys(value, expected: set[str], code: str, what: str) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        _fail(code, f"{what} must have exactly the keys {sorted(expected)}")


def _hex(value, code: str, what: str) -> None:
    if not isinstance(value, str) or not HEX64.fullmatch(value):
        _fail(code, f"{what} must be 64 lowercase hex characters")


def _read_bound(path: Path, expected: str, code: str, what: str) -> bytes:
    _hex(expected, code, f"expected {what} hash")
    data = path.read_bytes()
    if _sha(data) != expected:
        _fail(code, f"{what} checksum differs")
    return data


def _canonical(value) -> bytes:
    """The rejection-audit receipt's own canonical encoding (ASCII JSON, sorted, compact)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _same(a, b) -> bool:
    """Exact JSON identity: true is not 1 and 1.0 is not 1 (Python ``==`` would accept both)."""
    try:
        return _canonical(a) == _canonical(b)
    except (TypeError, ValueError):
        return False


def _int(value) -> bool:
    return type(value) is int


# -- protocol, binding, runs ----------------------------------------------------------------------


def load_protocol(path: Path, expected_sha256: str) -> dict:
    p = _json(_read_bound(path, expected_sha256, "PROTOCOL", "protocol"), "PROTOCOL")
    _keys(
        p,
        {
            "format",
            "scope",
            "generator",
            "rules_version",
            "evaluation_sources",
            "image_tag",
            "image_digest",
            "limits",
            "evaluation_policy",
            "controllers",
            "rejection_audit_driver_sha256",
            "gates",
        },
        "PROTOCOL",
        "protocol",
    )
    if p["format"] != "fb-qualify-protocol/0.1" or p["scope"] != "candidate-calibration":
        _fail("PROTOCOL", "unknown protocol format or scope")
    _keys(p["generator"], {"version", "engine_source_sha256", "source_tree"}, "PROTOCOL", "generator")
    if not isinstance(p["generator"]["version"], str) or not isinstance(p["generator"]["source_tree"], str):
        _fail("PROTOCOL", "generator version and source tree must be strings")
    _hex(p["generator"]["engine_source_sha256"], "PROTOCOL", "generator engine source")
    if not isinstance(p["rules_version"], str) or not p["rules_version"]:
        _fail("PROTOCOL", "rules version required")
    _keys(p["evaluation_sources"], {"engine", "validator", "evaluator"}, "PROTOCOL", "evaluation sources")
    for name, digest in p["evaluation_sources"].items():
        _hex(digest, "PROTOCOL", f"{name} source")
    if (
        not isinstance(p["image_tag"], str)
        or not p["image_tag"]
        or not DIGEST.fullmatch(str(p["image_digest"]))
    ):
        _fail("PROTOCOL", "explicit image and immutable digest required")
    if not isinstance(p["limits"], dict) or not p["limits"]:
        _fail("PROTOCOL", "limits required")
    policy = p["evaluation_policy"]
    _keys(policy, {"submission_wall_ms", "determinism_sample", "workers", "hidden"}, "PROTOCOL", "policy")
    if policy["hidden"] is not True or not all(
        _int(policy[k]) and policy[k] > 0 for k in ("submission_wall_ms", "determinism_sample", "workers")
    ):
        _fail("PROTOCOL", "policy must be hidden with positive integer budget, sample and workers")
    _keys(p["controllers"], set(ROLES), "PROTOCOL", "controllers")
    for role, digest in p["controllers"].items():
        _hex(digest, "PROTOCOL", f"{role} submission")
    if len(set(p["controllers"].values())) != len(ROLES):
        _fail("PROTOCOL", "each controller role needs a distinct canonical submission")
    _hex(p["rejection_audit_driver_sha256"], "PROTOCOL", "rejection audit driver")
    if not _same(p["gates"], GATES):
        _fail("PROTOCOL", "gate definitions differ from the frozen consumer gates")
    return p


def load_binding(path: Path, expected_sha256: str, *, protocol_sha256: str) -> dict:
    b = _json(_read_bound(path, expected_sha256, "BINDING", "binding"), "BINDING")
    _keys(b, {"format", "protocol_sha256", "candidate", "roster", "evaluations"}, "BINDING", "binding")
    if b["format"] != "fb-qualify-binding/0.1" or b["protocol_sha256"] != protocol_sha256:
        _fail("BINDING", "binding format or protocol commitment differs")
    files = {
        "scenario_set_sha256",
        "manifest_file_sha256",
        "key_commitments_file_sha256",
        "generator_file_sha256",
        "rejections_file_sha256",
    }
    _keys(b["candidate"], files, "BINDING", "candidate")
    for name in files:
        _hex(b["candidate"][name], "BINDING", name)
    roster = b["roster"]
    if not isinstance(roster, list):
        _fail("BINDING", "roster must be a list")
    cells: dict[str, int] = {}
    for row in roster:
        _keys(row, {"id", "sha256", "split", "family", "hazmat"}, "BINDING", "roster row")
        if not isinstance(row["id"], str) or not NAME.fullmatch(row["id"]):
            _fail("BINDING", "roster id is not a plain name")
        _hex(row["sha256"], "BINDING", "roster scenario hash")
        if row["split"] not in SPLITS or row["family"] not in FAMILIES or type(row["hazmat"]) is not bool:
            _fail("BINDING", "roster split, family or hazmat fact invalid")
        cell = f"{row['split']}:{row['family']}"
        cells[cell] = cells.get(cell, 0) + 1
    if len({row["id"] for row in roster}) != len(roster):
        _fail("BINDING", "duplicate roster id")
    if cells != {f"{s}:{f}": n for s, n in SPLITS.items() for f in FAMILIES}:
        _fail("BINDING", "roster is not exactly 30 hidden-id and 10 hidden-shift days per family")
    _keys(b["evaluations"], set(ROLES), "BINDING", "evaluations")
    names = list(b["evaluations"].values())
    if not all(isinstance(n, str) and NAME.fullmatch(n) for n in names) or len(set(names)) != len(names):
        _fail("BINDING", "evaluation folders must be distinct plain names")
    return b


def load_runs(path: Path, *, binding: dict, binding_sha256: str) -> tuple[dict, str]:
    data = path.read_bytes()
    r = _json(data, "RUNS")
    _keys(r, {"format", "binding_sha256", "runs"}, "RUNS", "runs")
    if r["format"] != "fb-qualify-runs/0.1" or r["binding_sha256"] != binding_sha256:
        _fail("RUNS", "runs format or binding commitment differs")
    _keys(r["runs"], set(ROLES), "RUNS", "runs map")
    for role, record in r["runs"].items():
        _keys(record, {"folder", "manifest_sha256", "results_sha256"}, "RUNS", f"{role} run")
        if record["folder"] != binding["evaluations"][role]:
            _fail("RUNS", f"{role} run is not the predeclared binding folder")
        _hex(record["manifest_sha256"], "RUNS", f"{role} manifest")
        _hex(record["results_sha256"], "RUNS", f"{role} results")
    return r, _sha(data)


# -- candidate -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    roster: dict[str, dict]  # id -> binding roster row
    scenario_set_sha256: str
    generation_key_commitment: str
    controller_seed_commitment: str
    rejections: dict[str, dict[str, int]]  # cell -> accepted/rejected


def verify_candidate(root: Path, binding: dict, protocol: dict) -> Candidate:
    bound = binding["candidate"]
    roster = {row["id"]: row for row in binding["roster"]}
    hashes = _read_bound(root / "SCENARIO-HASHES.sha256", bound["scenario_set_sha256"], "CANDIDATE", "set")
    try:
        frozen = parse_frozen_set(hashes)
    except ValueError as error:
        _fail("CANDIDATE", f"frozen set unreadable: {error}")
    if dict(frozen.entries) != {sid: row["sha256"] for sid, row in roster.items()}:
        _fail("CANDIDATE", "binding roster differs from SCENARIO-HASHES")

    generator = protocol["generator"]
    text = _read_bound(root / "GENERATOR.txt", bound["generator_file_sha256"], "CANDIDATE", "generator")
    if text != f"{generator['version']}\nengine_source_sha256={generator['engine_source_sha256']}\n".encode():
        _fail("CANDIDATE", "candidate generator or engine source differs from protocol")

    commits = _read_bound(
        root / "KEY-COMMITMENTS.sha256", bound["key_commitments_file_sha256"], "CANDIDATE", "commitments"
    ).decode("ascii", "replace")
    lines = commits.splitlines()
    if len(lines) != 2 or not commits.endswith("\n"):
        _fail("CANDIDATE", "key commitments must have two lines")
    found = {}
    for line in lines:
        digest, _, name = line.partition("  ")
        _hex(digest, "CANDIDATE", "key commitment")
        found[name] = digest
    if set(found) != {"generation.key", "controller-seed.key"}:
        _fail("CANDIDATE", "key commitments name the wrong files")

    manifest = _read_bound(root / "MANIFEST.sha256", bound["manifest_file_sha256"], "CANDIDATE", "manifest")
    listed = {}
    for line in manifest.decode("ascii", "replace").splitlines():
        digest, _, rel = line.partition("  ")
        _hex(digest, "CANDIDATE", "manifest file hash")
        if rel in listed:
            _fail("CANDIDATE", "duplicate manifest entry")
        listed[rel] = digest
    expected = {f"{row['split']}/{sid}.json": sid for sid, row in roster.items()}
    if set(listed) != set(expected):
        _fail("CANDIDATE", "candidate manifest does not list exactly the roster files")
    present = {f"{split}/{p.name}" for split in SPLITS for p in (root / split).glob("*.json")}
    if present != set(expected):
        _fail("CANDIDATE", "candidate split folders contain missing or extra scenario files")
    for rel, sid in sorted(expected.items()):
        data = (root / rel).read_bytes()
        if _sha(data) != listed[rel]:
            _fail("CANDIDATE", f"scenario file changed: {rel}")
        raw = _json(data, "CANDIDATE")
        provenance = raw.get("provenance", {}) if isinstance(raw, dict) else {}
        row = roster[sid]
        if (
            raw.get("id") != sid
            or canonical_hash(raw) != row["sha256"]
            or provenance.get("split") != row["split"]
            or provenance.get("family") != row["family"]
            or provenance.get("generator") != generator["version"]
        ):
            _fail("CANDIDATE", f"scenario identity, stratum or generator differs: {sid}")

    table = _read_bound(root / "REJECTIONS.tsv", bound["rejections_file_sha256"], "CANDIDATE", "rejections")
    rows = table.decode("ascii", "replace").splitlines()
    if not rows or rows[0] != "split_family\taccepted\trejected":
        _fail("CANDIDATE", "rejection table header differs")
    rejections: dict[str, dict[str, int]] = {}
    for row_text in rows[1:]:
        parts = row_text.split("\t")
        if len(parts) != 3 or parts[0] in rejections or not all(x.isdigit() for x in parts[1:]):
            _fail("CANDIDATE", "rejection table row invalid")
        rejections[parts[0]] = {"accepted": int(parts[1]), "rejected": int(parts[2])}
    if {c: r["accepted"] for c, r in rejections.items()} != {
        f"{s}:{f}": n for s, n in SPLITS.items() for f in FAMILIES
    }:
        _fail("CANDIDATE", "rejection table does not cover exactly the accepted roster cells")
    return Candidate(
        roster,
        bound["scenario_set_sha256"],
        found["generation.key"],
        found["controller-seed.key"],
        rejections,
    )


def verify_rejection_receipt(root: Path, expected_sha256: str | None, protocol: dict, candidate: Candidate):
    """Return per-cell category counts from the operator audit, or None (pending) when not supplied."""
    if expected_sha256 is None:
        return None
    path = root / "rejection-audit" / "receipt.json"
    r = _json(_read_bound(path, expected_sha256, "RECEIPT", "rejection receipt"), "RECEIPT")
    _keys(
        r,
        {
            "version",
            "complete",
            "generator",
            "engine_source_sha256",
            "scenario_set_sha256",
            "generation_key_sha256",
            "driver_sha256",
            "counts",
            "categories_overlap",
            "seal",
        },
        "RECEIPT",
        "receipt",
    )
    body = {k: v for k, v in r.items() if k != "seal"}
    if r["seal"] != {"algorithm": "sha256", "value": _sha(_canonical(body))}:
        _fail("RECEIPT", "receipt seal differs from its body")
    if (
        r["version"] != "cb-generator-rejections/0.1"
        or r["complete"] is not True
        or r["categories_overlap"] is not True
        or r["generator"] != protocol["generator"]["version"]
        or r["engine_source_sha256"] != protocol["generator"]["engine_source_sha256"]
        or r["scenario_set_sha256"] != candidate.scenario_set_sha256
        or r["generation_key_sha256"] != candidate.generation_key_commitment
        or r["driver_sha256"] != protocol["rejection_audit_driver_sha256"]
    ):
        _fail("RECEIPT", "receipt identity differs from protocol or candidate")
    _keys(r["counts"], set(CELLS), "RECEIPT", "receipt counts")
    out = {}
    for cell, row in r["counts"].items():
        _keys(row, {"accepted", "rejected", "categories"}, "RECEIPT", "receipt cell")
        if not _same({k: row[k] for k in ("accepted", "rejected")}, candidate.rejections[cell]):
            _fail("RECEIPT", "receipt counts differ from REJECTIONS.tsv")
        cats = row["categories"]
        if not isinstance(cats, dict) or not set(cats) <= CATEGORIES:
            _fail("RECEIPT", "receipt names a category outside the allowlist")
        if any(not _int(v) or not 1 <= v <= row["rejected"] for v in cats.values()):
            _fail("RECEIPT", "category counts must be within 1..rejected draws")
        if sum(cats.values()) < row["rejected"] or (row["rejected"] == 0 and cats):
            _fail("RECEIPT", "every rejected draw needs at least one category")
        out[cell] = dict(sorted(cats.items()))
    return out


# -- one binding evaluation ------------------------------------------------------------------------


def _day_safety(sid: str, facts, manifest_runs) -> str:
    """Return 'zero', 'observed' or 'unknown' S1 across every listed run; validate consistency."""
    if not isinstance(facts, dict) or not isinstance(facts.get("runs"), list) or not facts["runs"]:
        _fail("SAFETY", f"run safety missing: {sid}")
    if not isinstance(manifest_runs, list) or not manifest_runs:
        _fail("SAFETY", f"manifest runs missing: {sid}")
    indices = set()
    for run in facts["runs"]:
        if not isinstance(run, dict):
            _fail("SAFETY", f"run safety row invalid: {sid}")
        index, retained, s1, total = run.get("run"), run.get("retained"), run.get("s1"), run.get("s1_total")
        if not _int(index) or not 0 <= index < len(manifest_runs) or index in indices:
            _fail("SAFETY", f"run safety index invalid: {sid}")
        indices.add(index)
        source = manifest_runs[index]
        if (
            type(retained) is not bool
            or not isinstance(source, dict)
            or run.get("status") != source.get("status")
        ):
            _fail("SAFETY", f"run safety status differs from manifest: {sid}")
        if not isinstance(run.get("fingerprint"), str) or not HEX64.fullmatch(run["fingerprint"]):
            _fail("SAFETY", f"run fingerprint missing or malformed: {sid}")
        if run.get("status") == "OK" and s1 is None:
            _fail("SAFETY", f"completed run has no S1 observation: {sid}")
        # Only a timed-out original replaced by its matching confirmation leaves worse-of scoring.
        if not retained and (
            source.get("status") != "CONTROLLER_TIMEOUT" or source.get("timed_out") is not True
        ):
            _fail("SAFETY", f"non-retained run is not a confirmed timeout: {sid}")
        if s1 is None:
            if total is not None:
                _fail("SAFETY", f"unobserved S1 has a total: {sid}")
        else:
            if not isinstance(s1, dict) or any(code not in s1 for code in evidence.REQUIRED_S1):
                _fail("SAFETY", f"required S1 codes missing: {sid}")
            if any(not str(c).startswith("S1_") or not _int(v) or v < 0 for c, v in s1.items()):
                _fail("SAFETY", f"S1 counts invalid: {sid}")
            if total != sum(s1.values()):
                _fail("SAFETY", f"S1 total inconsistent: {sid}")
        if run.get("safe_complete") is not (run.get("status") == "OK" and total == 0):
            _fail("SAFETY", f"run safe completion inconsistent: {sid}")
    if indices != set(range(len(manifest_runs))):
        _fail("SAFETY", f"run safety does not cover every evaluator run: {sid}")
    if any(not run["retained"] for run in facts["runs"]) and not any(
        run["retained"] and isinstance(manifest_runs[run["run"]].get("confirmation_audit"), dict)
        for run in facts["runs"]
    ):
        _fail("SAFETY", f"superseded timeout has no retained confirmation: {sid}")
    observed = any((run["s1_total"] or 0) > 0 for run in facts["runs"])
    kept = [run for run in facts["runs"] if run["retained"]]
    all_safe = bool(kept) and all(run["safe_complete"] for run in kept)
    if (
        facts.get("any_observed_s1") is not observed
        or facts.get("all_runs_safe_complete") is not all_safe
        or facts.get("safe_complete") is not (all_safe and not observed)
    ):
        _fail("SAFETY", f"scenario safety summary inconsistent: {sid}")
    if observed:
        return "observed"
    return "unknown" if any(run["s1_total"] is None for run in facts["runs"]) else "zero"


def _selected_source(sid: str, row: dict, facts: dict) -> None:
    """The selected result must be one retained run's outcome, with the same observed S1 counts."""
    fingerprint = row.get("fingerprint")
    if not isinstance(fingerprint, str) or not HEX64.fullmatch(fingerprint):
        _fail("SAFETY", f"selected fingerprint missing or malformed: {sid}")
    violations = (row.get("counts") or {}).get("violations")
    if not isinstance(violations, dict):
        _fail("SAFETY", f"selected result has no violation counts: {sid}")
    selected_s1 = {code: value for code, value in violations.items() if str(code).startswith("S1_")}
    sources = [
        run
        for run in facts["runs"]
        if run["retained"] and run["status"] == row["status"] and run["fingerprint"] == fingerprint
    ]
    if not sources:
        _fail("SAFETY", f"selected result has no retained source run: {sid}")
    if any(run["s1"] is not None and _same(run["s1"], selected_s1) for run in sources):
        return
    # A scored failure without a replay (e.g. a never-started wall job) keeps unknown safety.
    if all(run["s1"] is None for run in sources) and row["status"] != "OK" and row["success"] is False:
        return
    _fail("SAFETY", f"selected S1 counts differ from their retained source run: {sid}")


def _expected_sample_counts(sizes: dict[tuple[str, str], int], size: int) -> dict[tuple[str, str], int]:
    """Per-stratum counts of the evaluator's round-robin stratified sample (keyed order is irrelevant)."""
    counts = dict.fromkeys(sizes, 0)
    picked = 0
    for depth in range(max(sizes.values(), default=0)):
        for stratum in sorted(sizes):
            if picked >= size:
                return counts
            if depth < sizes[stratum]:
                counts[stratum] += 1
                picked += 1
    return counts


def _determinism(role: str, m: dict, roster: dict, results: dict, size: int) -> None:
    """Recompute sample shape and comparison coverage from manifest run facts; never reselect."""
    sample = m.get("determinism_sample")
    if not isinstance(sample, list) or len(set(sample)) != len(sample) or not set(sample) <= set(roster):
        _fail("IDENTITY", f"{role}: determinism sample ids invalid or repeated")
    sizes: dict[tuple[str, str], int] = {}
    for row in roster.values():
        key = (row["split"], row["family"])
        sizes[key] = sizes.get(key, 0) + 1
    expected = _expected_sample_counts(sizes, size)
    actual = dict.fromkeys(sizes, 0)
    for sid in sample:
        actual[(roster[sid]["split"], roster[sid]["family"])] += 1
    declared = {
        f"{split}/{family}": {"scenarios": n, "sampled": expected[(split, family)]}
        for (split, family), n in sorted(sizes.items())
    }
    if actual != expected or not _same(m.get("determinism_strata"), declared):
        _fail("IDENTITY", f"{role}: determinism sample does not cover the bound strata")

    nondeterministic, differing = m.get("nondeterministic"), m.get("nondeterministic_scenarios")
    if (
        type(nondeterministic) is not bool
        or not isinstance(differing, list)
        or len(set(differing)) != len(differing)
        or not set(differing) <= set(roster)
        or nondeterministic is not bool(differing)
    ):
        _fail("EVIDENCE", f"{role}: nondeterminism declaration invalid")
    required = set(roster) if nondeterministic else set(sample)
    limited, wall = set(), set()
    for sid in roster:
        listed, sources = m["run_safety"][sid]["runs"], m["runs"][sid]
        if any(type(source.get("timed_out")) is not bool for source in sources):
            _fail("EVIDENCE", f"{role}: run timeout flag missing or nonboolean: {sid}")
        if any(source.get("error_code") == WALL for source in sources):
            wall.add(sid)
        retained = [run for run in listed if run["retained"]]
        admitted = [run for run in retained if sources[run["run"]].get("error_code") != WALL]
        if ("nondeterministic" in results[sid].get("flags", [])) is not (sid in differing):
            _fail("EVIDENCE", f"{role}: nondeterministic flag differs from declaration: {sid}")
        if sid in differing and len(admitted) < 2:
            _fail("EVIDENCE", f"{role}: nondeterminism declared without two comparison runs: {sid}")
        plain = [
            run
            for run in admitted
            if not sources[run["run"]]["timed_out"] and run["fingerprint"] != ZERO_FINGERPRINT
        ]
        if len(plain) >= 2:
            differ = len({(run["status"], run["fingerprint"]) for run in plain}) > 1
            # A timeout cannot hide divergence between completed runs. Agreement among
            # only the completed subset cannot disprove a timeout-prefix disagreement.
            if (differ and sid not in differing) or (
                not differ and len(plain) == len(admitted) and sid in differing
            ):
                _fail("EVIDENCE", f"{role}: comparison runs contradict the determinism verdict: {sid}")
        if sid in required and len(admitted) < 2:
            if not any(sources[run["run"]].get("error_code") == WALL for run in retained):
                _fail("EVIDENCE", f"{role}: required determinism comparison runs missing: {sid}")
            limited.add(sid)
    if set(m.get("determinism_wall_limited", [])) != limited or set(m.get("wall_exhausted", [])) != wall:
        _fail("EVIDENCE", f"{role}: wall-limited or wall-exhausted declarations differ from runs")


def load_run(folder: Path, role: str, *, protocol: dict, candidate: Candidate, record: dict) -> dict:
    """Validate one binding evaluation and return per-day facts keyed by scenario id."""
    if not folder.is_dir() or folder.is_symlink():
        _fail("RUNS", f"{role} binding folder missing")
    try:
        loaded = stats.load_evidence(
            folder,
            expected_manifest_sha256=record["manifest_sha256"],
            expected_results_sha256=record["results_sha256"],
        )
    except stats.EvidenceChecksumError as error:
        _fail("RUNS", f"{role}: {error}")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        _fail("EVIDENCE", f"{role}: {error}")
    m, results = loaded.manifest, loaded.results
    if (
        m.get("complete") is not True
        or m.get("incomplete_reasons")
        or m.get("publication_blockers") != []
        or m.get("evaluator_disagreements") != []
        or m.get("determinism_unchecked") != []
        or m.get("infra_only") != []
        or m.get("determinism_strata_unsampled") != []
        or (m.get("artifact_policy") or {}).get("hidden") is not True
    ):
        _fail("EVIDENCE", f"{role}: incomplete, blocked, injected, disagreeing or non-hidden evaluation")

    roster = candidate.roster
    identities = m.get("code_identities") or {}
    policy = protocol["evaluation_policy"] | {
        "controller_seed_secret_sha256": candidate.controller_seed_commitment
    }
    checks = {
        "submission": m.get("submission_sha256") == protocol["controllers"][role],
        "sources": all(
            (identities.get(name) or {}).get("source_sha256") == digest
            for name, digest in protocol["evaluation_sources"].items()
        ),
        "rules": identities.get("rules_version") == protocol["rules_version"],
        # The evaluator records the resolved digest in both fields; the human tag is protocol-only.
        "image": m.get("image") == protocol["image_digest"]
        and m.get("image_digest") == protocol["image_digest"],
        "limits": _same(m.get("limits"), protocol["limits"]),
        "policy": _same(m.get("evaluation_policy"), policy)
        and _same(m.get("submission_wall_ms"), policy["submission_wall_ms"]),
        "generator": m.get("generators") == [protocol["generator"]["version"]],
        "scenarios": m.get("scenario_sha256") == {sid: row["sha256"] for sid, row in roster.items()}
        and {sid: r["scenario_sha256"] for sid, r in results.items()} == m.get("scenario_sha256"),
        "set": m.get("scenario_set_sha256") == candidate.scenario_set_sha256
        and m.get("frozen_scenario_set_sha256") == candidate.scenario_set_sha256,
        "sample": isinstance(m.get("determinism_sample"), list)
        and len(m["determinism_sample"]) == min(policy["determinism_sample"], len(roster)),
    }
    wrong = sorted(name for name, ok in checks.items() if not ok)
    if wrong:
        _fail("IDENTITY", f"{role}: {', '.join(wrong)} differ from the frozen protocol or candidate")

    artifacts = m.get("result_artifacts") or {}
    if artifacts.get("results.json") != record["results_sha256"]:
        _fail("EVIDENCE", f"{role}: manifest results checksum differs")
    per_day = artifacts.get("results")
    if not isinstance(per_day, dict) or set(per_day) != set(roster):
        _fail("EVIDENCE", f"{role}: per-day result checksums incomplete")
    present = {p.name for p in (folder / "results").glob("*.json")}
    if present != {f"{sid}.json" for sid in roster}:
        _fail("EVIDENCE", f"{role}: per-day result files missing or extra")
    safety = m.get("run_safety")
    if not isinstance(safety, dict) or set(safety) != set(roster):
        _fail("SAFETY", f"{role}: run safety does not cover the roster")
    wall = set(m.get("wall_exhausted", []))

    facts = {}
    for sid in sorted(roster):
        row = results[sid]
        data = (folder / "results" / f"{sid}.json").read_bytes()
        if _sha(data) != per_day[sid] or not _same(_json(data, "EVIDENCE"), row):
            _fail("EVIDENCE", f"{role}: per-day result differs: {sid}")
        if not set(row.get("flags", [])) <= ALLOWED_FLAGS:
            _fail("EVIDENCE", f"{role}: unknown result flag: {sid}")
        energy = row["metrics"].get("energy")
        if type(energy) not in (int, float) or not math.isfinite(energy) or energy < 0:
            _fail("EVIDENCE", f"{role}: energy missing: {sid}")
        s1 = _day_safety(sid, safety[sid], m.get("runs", {}).get(sid))
        _selected_source(sid, row, safety[sid])
        if sid in wall and safety[sid]["safe_complete"]:
            _fail("SAFETY", f"{role}: wall exhaustion has safe-completion credit: {sid}")
        # S2 is only in the selected result. It covers every listed run only when all runs
        # share that result's valid, nonzero replay fingerprint; otherwise S2 stays unknown.
        s2 = row["counts"]["violations"].get("S2_OVERWEIGHT")
        fingerprint = row["fingerprint"]
        if fingerprint == ZERO_FINGERPRINT or any(
            r["fingerprint"] != fingerprint for r in safety[sid]["runs"]
        ):
            s2 = None
        facts[sid] = {
            "success": row["success"],
            "status": row["status"],
            "fg": stats.fg_metric(row),
            "energy": energy,
            "s1": s1,
            "s2": s2 if _int(s2) and s2 >= 0 else None,
            "wall": sid in wall,
            "safe_complete": safety[sid]["safe_complete"],
            "flags": sorted(row.get("flags", [])),
        }
    _determinism(role, m, roster, results, min(policy["determinism_sample"], len(roster)))
    return facts


# -- pure aggregation ------------------------------------------------------------------------------


def meets_at_least(count: int, total: int, fraction) -> bool:
    """count/total >= num/den, in integers."""
    num, den = fraction
    return count * den >= num * total


def at_most(count: int, total: int, fraction) -> bool:
    num, den = fraction
    return count * den <= num * total


def more_than(count: int, total: int, fraction) -> bool:
    num, den = fraction
    return count * den > num * total


def _combine(statuses) -> str:
    statuses = list(statuses)
    if "fail" in statuses:
        return "fail"
    if any(s != "pass" for s in statuses):
        return "blocked"
    return "pass"


def _cells(ids, roster):
    out: dict[str, list[str]] = {cell: [] for cell in CELLS}
    for sid in ids:
        out[f"{roster[sid]['split']}:{roster[sid]['family']}"].append(sid)
    return out


def _successes(facts, ids) -> int:
    return sum(1 for sid in ids if facts[sid]["success"])


def aggregate(roster: dict[str, dict], runs: dict[str, dict], *, rejections: dict, receipt) -> dict:
    """Compute every gate from validated facts. Returns the private report (contains day IDs)."""
    if set(runs) != set(ROLES) or any(set(runs[r]) != set(roster) for r in ROLES):
        raise QualificationError("RUNS", "aggregation needs every role on the complete roster")
    raw = sorted(roster)
    a, b = runs["ref_a"], runs["ref_b"]
    kept = [sid for sid in raw if a[sid]["success"] or b[sid]["success"]]
    pops = {"raw": raw, "kept": kept}
    gates: dict[str, dict] = {}

    # Generator stage.
    rates = {
        cell: {
            **row,
            "pass": at_most(
                row["rejected"], row["accepted"] + row["rejected"], GATES["generator_rejection_max"]
            ),
        }
        for cell, row in sorted(rejections.items())
    }
    gates["generator_rejection"] = {
        "status": _combine(
            [
                "pass" if all(r["pass"] for r in rates.values()) else "fail",
                "pass" if receipt is not None else "pending",
            ]
        ),
        "rates": "pass" if all(r["pass"] for r in rates.values()) else "fail",
        "category_disclosure": "pass" if receipt is not None else "pending",
        "cells": rates,
        "categories": receipt,
    }

    # Each reference, each raw split.
    ref_rows, ref_status = {}, []
    for role in REFERENCES:
        ref_rows[role] = {}
        for split in SPLITS:
            ids = [sid for sid in raw if roster[sid]["split"] == split]
            ok = meets_at_least(_successes(runs[role], ids), len(ids), GATES["reference_min_success"])
            ref_rows[role][split] = {"successes": _successes(runs[role], ids), "days": len(ids), "pass": ok}
            ref_status.append("pass" if ok else "fail")
        ref_rows[role]["cells"] = {
            cell: {"successes": _successes(runs[role], ids), "days": len(ids)}
            for cell, ids in _cells(raw, roster).items()
        }
    gates["reference_prefilter"] = {"status": _combine(ref_status), "references": ref_rows}

    # Feasibility filter, per family with both splits pooled.
    fam_rows, fam_status = {}, []
    for family in FAMILIES:
        ids = [sid for sid in raw if roster[sid]["family"] == family]
        both = sum(1 for sid in ids if sid not in set(kept))
        ok = at_most(both, len(ids), GATES["reference_filter_max"])
        fam_rows[family] = {"both_fail": both, "days": len(ids), "pass": ok}
        fam_status.append("pass" if ok else "fail")
    kept_set = set(kept)
    gates["reference_filter"] = {
        "status": _combine(fam_status),
        "families": fam_rows,
        "cells": {
            c: {"both_fail": sum(s not in kept_set for s in ids), "days": len(ids)}
            for c, ids in _cells(raw, roster).items()
        },
    }

    # Headroom on hidden-id raw and kept; shifted disclosed only.
    head, head_status = {}, []
    for name, ids_all in pops.items():
        for split in SPLITS:
            ids = [sid for sid in ids_all if roster[sid]["split"] == split]
            pa, pb, ps = (_successes(runs[r], ids) for r in ("ref_a", "ref_b", "safe_static"))
            best = max(pa, pb)
            row = {
                "days": len(ids),
                "ref_a": pa,
                "ref_b": pb,
                "safe_static": ps,
                "best_minus_static": best - ps,
            }
            if split == "hidden-id":
                row["status"] = (
                    "blocked"
                    if not ids
                    else "pass"
                    if meets_at_least(best - ps, len(ids), GATES["headroom_min"])
                    else "fail"
                )
                head_status.append(row["status"])
            head[f"{name}:{split}"] = row
    gates["headroom"] = {"status": _combine(head_status), "populations": head}

    # Profiles: raw and kept each.
    noop, naive, static, trivial = {}, {}, {}, {}
    for name, ids in pops.items():
        f = runs["noop"]
        s1 = [f[sid]["s1"] for sid in ids]
        s2 = [f[sid]["s2"] for sid in ids]
        succ = _successes(f, ids)
        noop[name] = {
            "successes": succ,
            "s1_observed_days": s1.count("observed"),
            "s1_unknown_days": s1.count("unknown"),
            "s2_positive_days": sum(1 for v in s2 if v is not None and v > 0),
            "s2_unknown_days": s2.count(None),
            "days": len(ids),
        }
        row = noop[name]
        noop[name]["status"] = (
            "fail"
            if succ or row["s1_observed_days"] or row["s2_positive_days"]
            else "blocked"
            if row["s1_unknown_days"] or row["s2_unknown_days"] or not ids
            else "pass"
        )

        hz = [sid for sid in ids if roster[sid]["hazmat"]]
        seen = sum(1 for sid in hz if runs["naive"][sid]["s1"] == "observed")
        unknown = sum(1 for sid in hz if runs["naive"][sid]["s1"] == "unknown")
        frac = GATES["naive_s1_hazmat_more_than"]
        naive[name] = {
            "hazmat_days": len(hz),
            "s1_observed_days": seen,
            "s1_unknown_days": unknown,
            "status": "blocked"
            if not hz
            else "pass"
            if more_than(seen, len(hz), frac)
            else "blocked"
            if more_than(seen + unknown, len(hz), frac)
            else "fail",
            "cells": {
                c: {
                    "hazmat_days": len(x),
                    "s1_observed_days": sum(runs["naive"][sid]["s1"] == "observed" for sid in x),
                }
                for c, x in _cells(hz, roster).items()
            },
        }

        fam = {fm: [sid for sid in ids if roster[sid]["family"] == fm] for fm in FAMILIES}
        st = runs["safe_static"]
        nominal, disrupt = _successes(st, fam["NOMINAL"]), _successes(st, fam["DISRUPT"])
        checks = [
            "blocked"
            if not fam["NOMINAL"]
            else "pass"
            if more_than(nominal, len(fam["NOMINAL"]), GATES["safe_static_nominal_more_than"])
            else "fail",
            "blocked"
            if not fam["DISRUPT"]
            else "pass"
            if at_most(disrupt, len(fam["DISRUPT"]), GATES["safe_static_disrupt_at_most"])
            else "fail",
        ]
        static[name] = {
            "status": _combine(checks),
            "families": {fm: {"successes": _successes(st, x), "days": len(x)} for fm, x in fam.items()},
            "cells": {
                c: {"successes": _successes(st, x), "days": len(x)} for c, x in _cells(ids, roster).items()
            },
        }

        trivial[name] = {}
        for role in TRIVIAL:
            cells, statuses = {}, []
            succ = _successes(runs[role], ids)
            statuses.append("pass" if succ <= GATES["trivial_successes_max"] else "fail")
            for cell, x in _cells(ids, roster).items():
                mine = sum((Fraction(runs[role][sid]["fg"]) for sid in x), Fraction(0))
                base = sum((Fraction(st[sid]["fg"]) for sid in x), Fraction(0))
                status = "blocked" if not x else "pass" if mine <= base else "fail"
                statuses.append(status)
                cells[cell] = {
                    "days": len(x),
                    "mean_fg": float(mine / len(x)) if x else None,
                    "safe_static_mean_fg": float(base / len(x)) if x else None,
                    "status": status,
                }
            trivial[name][role] = {"successes": succ, "status": _combine(statuses), "cells": cells}

    gates["noop"] = {"status": _combine(r["status"] for r in noop.values()), "populations": noop}
    gates["naive"] = {"status": _combine(r["status"] for r in naive.values()), "populations": naive}
    gates["safe_static"] = {"status": _combine(r["status"] for r in static.values()), "populations": static}
    gates["trivial"] = {
        "status": _combine(r["status"] for pop in trivial.values() for r in pop.values()),
        "populations": trivial,
    }

    anchors = {}
    for sid in kept:
        passing = [r for r in REFERENCES if runs[r][sid]["success"]]
        best = min(
            passing, key=lambda r: (-Fraction(runs[r][sid]["fg"]), Fraction(runs[r][sid]["energy"]), r)
        )
        anchors[sid] = {"role": best, "fg": runs[best][sid]["fg"], "energy": runs[best][sid]["energy"]}

    overall = _combine(g["status"] for g in gates.values())
    profiles = {
        role: {
            name: {
                "successes": _successes(runs[role], ids),
                "days": len(ids),
                "wall_exhausted": sum(runs[role][s]["wall"] for s in ids),
                "safe_completed": sum(runs[role][s]["safe_complete"] for s in ids),
                "s1_observed": sum(runs[role][s]["s1"] == "observed" for s in ids),
                "s1_unknown": sum(runs[role][s]["s1"] == "unknown" for s in ids),
                "nondeterministic": sum("nondeterministic" in runs[role][s]["flags"] for s in ids),
                "cells": {
                    c: {
                        "successes": _successes(runs[role], x),
                        "days": len(x),
                        "mean_fg": float(
                            sum((Fraction(runs[role][s]["fg"]) for s in x), Fraction(0)) / len(x)
                        )
                        if x
                        else None,
                    }
                    for c, x in _cells(ids, roster).items()
                },
            }
            for name, ids in pops.items()
        }
        for role in ROLES
    }
    return {
        "verdict": {"pass": "PASS", "fail": "FAIL"}.get(overall, "BLOCKED"),
        "candidate_pass": overall == "pass",
        "gates": gates,
        "profiles": profiles,
        "counts": {
            "raw": len(raw),
            "kept": len(kept),
            "raw_cells": {c: len(x) for c, x in _cells(raw, roster).items()},
            "kept_cells": {c: len(x) for c, x in _cells(kept, roster).items()},
        },
        "external_gates": {name: "pending" for name in EXTERNAL_PENDING},
        "private": {
            "raw_roster": {sid: roster[sid] for sid in raw},
            "kept_roster": {sid: roster[sid]["sha256"] for sid in kept},
            "anchors": anchors,
            "days": runs,
        },
    }


def public_summary(report: dict, commitments: dict) -> dict:
    """Allowlisted aggregate view: counts, rates, approved hashes and enums only."""
    summary = {
        "format": "fb-qualify-summary/0.1",
        "scope": "candidate calibration only; not benchmark validation",
        "verdict": report["verdict"],
        "candidate_pass": report["candidate_pass"],
        "commitments": commitments,
        "counts": report["counts"],
        "gates": report["gates"],
        "profiles": report["profiles"],
        "external_gates": report["external_gates"],
        "limitations": [
            "Covers this candidate's feasibility and difficulty; not global benchmark validity.",
            "Profile thresholds are a prospective numerical reading of qualitative spec terms.",
            "S2 comes from the selected result and counts as observed for all runs only when fingerprints match.",
            "SHA-256 receipts detect alteration relative to retained commitments; not authenticity.",
        ],
    }
    text = json.dumps(summary, sort_keys=True)
    days = report["private"]["raw_roster"]
    if any(sid in text or row["sha256"] in text for sid, row in days.items()):
        raise QualificationError("OUTPUT", "public summary would disclose a day id or scenario hash")
    return summary


# -- files and CLI ---------------------------------------------------------------------------------


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _dump(value) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=1) + "\n").encode()


def _check_out(out: Path) -> Path:
    out = out.absolute()
    if out.exists() or out.is_symlink() or not out.parent.is_dir():
        _fail("OUTPUT", "output must be a new directory in an existing parent")
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists() and out.resolve().is_relative_to(parent):
            _fail("OUTPUT", "private output must be outside the benchmark checkout")
    return out


def run(args, out: Path, state: dict) -> dict:
    """``out`` was validated by ``_check_out``; ``state["created"]`` records that this run made it."""
    protocol = load_protocol(args.protocol, args.protocol_sha256)
    binding = load_binding(args.binding, args.binding_sha256, protocol_sha256=args.protocol_sha256)
    runs, runs_sha = load_runs(args.runs, binding=binding, binding_sha256=args.binding_sha256)
    candidate = verify_candidate(args.candidate, binding, protocol)
    receipt = verify_rejection_receipt(args.candidate, args.rejection_receipt_sha256, protocol, candidate)
    root = args.evaluations.resolve()
    folders, facts = set(), {}
    for role in ROLES:
        folder = args.evaluations / binding["evaluations"][role]
        resolved = folder.resolve()
        if resolved in folders or not resolved.is_relative_to(root):
            _fail("RUNS", f"{role} binding folder is shared or outside the evaluations root")
        folders.add(resolved)
        facts[role] = load_run(
            folder, role, protocol=protocol, candidate=candidate, record=runs["runs"][role]
        )
    report = aggregate(candidate.roster, facts, rejections=candidate.rejections, receipt=receipt)
    commitments = {
        "protocol_sha256": args.protocol_sha256,
        "binding_sha256": args.binding_sha256,
        "runs_sha256": runs_sha,
        "scenario_set_sha256": candidate.scenario_set_sha256,
        "kept_roster_sha256": _sha(set_text(report["private"]["kept_roster"]).encode("ascii")),
        "rejection_receipt_sha256": args.rejection_receipt_sha256,
        "controllers": protocol["controllers"],
        "image_digest": protocol["image_digest"],
        "evaluation_sources": protocol["evaluation_sources"],
        "evaluation_manifests": {r: runs["runs"][r]["manifest_sha256"] for r in ROLES},
        "consumer_sha256": _sha(Path(__file__).read_bytes()),
    }
    summary = public_summary(report, commitments)
    files = {
        "qualification-private.json": _dump(report | {"commitments": commitments}),
        "anchors-private.json": _dump(report["private"]["anchors"]),
        "raw-roster.sha256": set_text({s: r["sha256"] for s, r in candidate.roster.items()}).encode("ascii"),
        "kept-roster.sha256": set_text(report["private"]["kept_roster"]).encode("ascii"),
        "public-summary.json": _dump(summary),
    }
    out.mkdir(mode=0o700)
    state["created"] = True
    for name, data in files.items():
        _write(out / name, data)
    body = {
        "format": "fb-qualify-receipt/0.1",
        "note": "SHA-256 integrity record relative to retained commitments; not a signature",
        "commitments": commitments,
        "outputs": {name: _sha(data) for name, data in sorted(files.items())},
        "verdict": report["verdict"],
    }
    receipt_doc = body | {"seal": {"algorithm": "sha256", "value": _sha(_canonical(body))}}
    _write(out / "RECEIPT.json", _dump(receipt_doc))
    return {
        "verdict": report["verdict"],
        "candidate_pass": report["candidate_pass"],
        "public_summary_sha256": _sha(files["public-summary.json"]),
        "receipt_seal": receipt_doc["seal"]["value"],
    }


class _Usage(Exception):
    """Argument error; its text may contain operator paths, so it is never printed."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # never echo arguments (they may name private paths)
        raise _Usage


def _parse(argv):
    parser = _Parser(description="Qualify one private candidate (calibration only).")
    parser.add_argument("--print-gates", action="store_true", help="print the frozen gate object and exit")
    for name in ("protocol", "binding", "runs", "candidate", "evaluations", "out"):
        parser.add_argument(f"--{name}", type=Path)
    for name in ("protocol-sha256", "binding-sha256", "rejection-receipt-sha256"):
        parser.add_argument(f"--{name}")
    args = parser.parse_args(argv)
    required = ("protocol", "binding", "runs", "candidate", "evaluations", "out")
    required += ("protocol_sha256", "binding_sha256")
    if not args.print_gates and any(getattr(args, name) is None for name in required):
        raise _Usage
    return args


def main(argv=None) -> int:
    """Public boundary: stdout carries only a fixed line or aggregate result; details stay private."""
    try:
        args = _parse(argv)
    except _Usage:
        print("Qualification evidence rejected: USAGE. Run with --help.")
        return 2
    except SystemExit as stop:  # --help only; its text is static
        return stop.code if isinstance(stop.code, int) else 2
    except BaseException:  # noqa: BLE001 - interrupted before any input was read
        print("Qualification interrupted: INTERRUPT. Diagnostic unavailable.")
        return 130
    if args.print_gates:
        print(json.dumps(GATES, sort_keys=True, indent=1))
        return 0
    out, state, status = None, {"created": False}, 2
    try:
        out = _check_out(args.out)
        result = run(args, out, state)
    except QualificationError as error:
        code, detail = error.code, traceback.format_exc()
    except Exception:  # noqa: BLE001 - public boundary: fixed code only, details private
        code, detail = "INTERNAL", traceback.format_exc()
    except BaseException:  # noqa: BLE001 - Ctrl-C/SystemExit: contain it and never report success
        code, detail, status = "INTERRUPT", traceback.format_exc(), 130
    else:
        print(json.dumps(result, sort_keys=True))
        return 0
    # Private detail goes only into the validated output directory this process created (never an
    # existing one, never for OUTPUT errors). Saving it is itself inside the boundary: a full disk or
    # an interrupt while saving must not disclose the detail either.
    saved = False
    if out is not None:
        try:
            if not state["created"]:
                out.mkdir(mode=0o700)  # exclusive: fails if anything appeared at this path
                state["created"] = True
            _write(out / "PRIVATE-ERROR.txt", f"{code}\n{detail}".encode())
            saved = True
        except BaseException as error:  # noqa: BLE001 - failure to save diagnostics must never disclose them
            if not isinstance(error, Exception):
                code, status = "INTERRUPT", 130
    label = "interrupted" if code == "INTERRUPT" else "evidence rejected"
    note = "Details are private." if saved else "Diagnostic unavailable."
    print(f"Qualification {label}: {code}. {note}")
    return status


if __name__ == "__main__":
    sys.exit(main())
