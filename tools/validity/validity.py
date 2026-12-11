"""Exam validity protocols (docs/validation/): draw one private exam, then judge it.

    python -I -B validity.py draw    [--protocol-file F] --repo REPO --private NEW_DIR [--ledger FILE]
    python -I -B validity.py verdict [--protocol-file F] [--protocol-sha256 HEX] --receipt DRAW-RECEIPT.json
                                     --receipt-sha256 HEX --ledger FILE
                                     --witness NAME=EVAL_DIR ... --control NAME=EVAL_DIR ... --out FILE
    python -I -B validity.py plan    [--protocol-file F]

Everything a protocol fixes before its draw is data in one definition file (protocols/*.json): cohorts, gate
thresholds, witness and control hashes, controller image, limits, worker count and repeat sample. The code below
holds no protocol value, so a later protocol adds a definition file and leaves this file unchanged.

`draw` first appends a hash-chained row (protocol id, key commitment, UTC time) to a draw ledger kept outside the
private directory, and refuses when that protocol id already has a row. It then calls the production generator
unchanged, once per declared day, with a new random key that is written to a 0600 file and never printed, and
closes the ledger entry with the roster hash and the receipt hash. Nothing is retried, replaced or redrawn.

`verdict` reads the receipt, the draw ledger and each run's results.json and manifest.json. It ties every results
file to its manifest by hash, checks the run conditions the protocol fixes, and prints fixed codes, counts and day
ids. Evidence of the wrong shape is INCOMPLETE (exit 2) with a written verdict, never a traceback.
Exit status: 0 PASS, 1 FAIL, 2 INCOMPLETE or refused.

What this cannot do: nothing here authenticates the operator. Someone who replaces the ledger, the receipt and
every evaluation directory together is not detected. The checks close one-file edits and honest mix-ups.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

PROTOCOL_DIR = Path(__file__).resolve().with_name("protocols")
STATUSES = ("OK", "CONTROLLER_CRASH", "CONTROLLER_TIMEOUT", "PROTOCOL_ERROR", "RESOURCE_LIMIT", "EVAL_INFRA_ERROR")
HEX64 = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
SPLIT = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
ZERO = "0" * 64
# Evaluator manifest keys that mean "evidence is missing". Each must be present and exactly empty.
MUST_BE_EMPTY = ("incomplete_reasons", "infra_only", "determinism_unchecked")
# Outcome lists a gate reads. Each must be present and a list of day ids; a missing key is a defect, not "none".
MUST_BE_LISTS = ("evaluator_disagreements", "nondeterministic_scenarios", "determinism_wall_limited", "determinism_sample")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def strict_json(data: bytes):
    """json.loads that refuses duplicate keys and non-finite numbers (both would make a hash-bound file ambiguous)."""

    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("duplicate key")
        return out

    def constant(name):
        raise ValueError(f"non-finite number {name}")

    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


def same(a, b) -> bool:
    """Equality that does not let True pass for 1 or 1.0 for 1."""
    try:
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    except (TypeError, ValueError):
        return False


def is_int(value, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def id_list(value) -> bool:
    return type(value) is list and all(type(v) is str for v in value)


def cell_of(day_id: str) -> str | None:
    """'S-hidden-shift-surge-003' -> 'hidden-shift:SURGE'; None when the id has another shape."""
    if type(day_id) is not str or not day_id.startswith("S-"):
        return None
    body = day_id[2:].rsplit("-", 2)
    if len(body) != 3 or not all(body):
        return None
    return f"{body[0]}:{body[1].upper()}"


def write_new(path: Path, data: bytes, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


# -- protocol definition -------------------------------------------------------------------------


@dataclass(frozen=True)
class Protocol:
    """Everything a protocol fixes before its draw. Built only by `load_protocol`."""

    id: str
    key_id_prefix: str
    generator: str
    families: tuple
    cohorts: tuple  # ((split, days per family), ...)
    max_rejection: tuple  # generation: rejected / attempted <= ratio in every cell
    min_scored: tuple  # V1: scored days / drawn days >= ratio overall
    min_scored_cell: tuple  # V1: and >= ratio in every split x family cell
    max_control: tuple  # V4: each control passes <= ratio of drawn days and of scored days
    witnesses: dict  # name -> submission sha256
    controls: dict
    image_digest: str
    limits: dict
    workers: int
    submission_wall_ms: int
    control_repeat: int  # days a control repeats; witnesses always repeat every day
    control_ran_statuses: tuple  # final row statuses that mean "the control ran the day"
    sha256: str  # of the definition file's bytes
    baselines: dict = field(default_factory=dict)  # name -> {"sha256", "more_than", "at_most", "gap_to_best_witness"}

    @property
    def drawn(self) -> int:
        return sum(n for _, n in self.cohorts) * len(self.families)

    @property
    def cells(self) -> dict:
        """Cell name -> days drawn in it, from the cohorts. Never taken from a receipt."""
        return {f"{split}:{family}": n for split, n in self.cohorts for family in self.families}

    @property
    def pins(self) -> dict:
        return {**self.witnesses, **self.controls, **{n: b["sha256"] for n, b in self.baselines.items()}}

    @property
    def weak_programs(self) -> set:
        """Every program run with the control settings: the zero-score controls and the baselines."""
        return set(self.controls) | set(self.baselines)


def _ratio(value) -> tuple:
    if type(value) is not list or len(value) != 2 or not is_int(value[0]) or not is_int(value[1], 1) or value[0] > value[1]:
        raise ValueError("a ratio is [part, whole] with 0 <= part <= whole")
    return (value[0], value[1])


def _pins(value) -> dict:
    if type(value) is not dict or not value or not all(NAME.fullmatch(k) and type(v) is str and HEX64.fullmatch(v) for k, v in value.items()):
        raise ValueError("witnesses and controls map a name to a submission sha256")
    return dict(value)


def _baselines(value, families, splits) -> dict:
    """A baseline is a simple working program with an expected profile, not a zero-score control.

    more_than {FAMILY: [a, b]}: it passes strictly more than a/b of that family's days.
    at_most   {FAMILY: [a, b]}: it passes at most a/b of that family's days.
    gap_to_best_witness {"split": S, "ratio": [a, b]}: on split S, the witness with the most passed days
    passes at least a/b of the days more than the baseline does.
    Every rule is applied to the drawn days and again to the scored days; an empty population fails.
    """
    if type(value) is not dict:
        raise ValueError("baselines must be an object")
    out = {}
    for name, rule in value.items():
        if not NAME.fullmatch(name) or type(rule) is not dict or set(rule) != {"sha256", "more_than", "at_most", "gap_to_best_witness"} \
                or type(rule["sha256"]) is not str or not HEX64.fullmatch(rule["sha256"]):
            raise ValueError("a baseline needs sha256, more_than, at_most and gap_to_best_witness")
        bounds = {}
        for key in ("more_than", "at_most"):
            if type(rule[key]) is not dict or not set(rule[key]) <= set(families):
                raise ValueError("baseline family rules must name the protocol's families")
            bounds[key] = {family: _ratio(ratio) for family, ratio in rule[key].items()}
        gap = rule["gap_to_best_witness"]
        if type(gap) is not dict or set(gap) != {"split", "ratio"} or gap["split"] not in splits:
            raise ValueError("gap_to_best_witness needs one of the protocol's splits and a ratio")
        if not bounds["more_than"] and not bounds["at_most"]:
            raise ValueError("a baseline needs at least one family rule")
        out[name] = {"sha256": rule["sha256"], **bounds, "gap_to_best_witness": {"split": gap["split"], "ratio": _ratio(gap["ratio"])}}
    return out


def baseline_row(rule: dict, passed: set, witness_passed: dict, populations: dict) -> dict:
    """One baseline against its profile, on each population (drawn, scored). Integer arithmetic only."""
    row, ok = {}, True
    for label, days in populations.items():
        checks = {}
        for family, (a, b) in sorted(rule["more_than"].items()):
            group = [d for d in days if cell_of(d).split(":")[1] == family]
            n = sum(1 for d in group if d in passed)
            checks[f"more_than:{family}"] = {"passed": n, "days": len(group), "ok": bool(group) and n * b > a * len(group)}
        for family, (a, b) in sorted(rule["at_most"].items()):
            group = [d for d in days if cell_of(d).split(":")[1] == family]
            n = sum(1 for d in group if d in passed)
            checks[f"at_most:{family}"] = {"passed": n, "days": len(group), "ok": bool(group) and n * b <= a * len(group)}
        split, (a, b) = rule["gap_to_best_witness"]["split"], rule["gap_to_best_witness"]["ratio"]
        group = [d for d in days if cell_of(d).split(":")[0] == split]
        own = sum(1 for d in group if d in passed)
        best = max((sum(1 for d in group if d in w) for w in witness_passed.values()), default=0)
        checks[f"gap:{split}"] = {"passed": own, "best_witness": best, "days": len(group), "ok": bool(group) and (best - own) * b >= a * len(group)}
        row[label] = checks
        ok = ok and all(c["ok"] for c in checks.values())
    return row | {"ok": ok}


def load_protocol(path: Path) -> Protocol:
    """Read and check one definition file. Any defect raises ValueError; nothing is defaulted."""
    data = Path(path).read_bytes()
    raw = strict_json(data)
    keys = {"protocol", "key_id_prefix", "generator", "families", "cohorts", "gates", "witnesses", "controls", "evaluation", "control_ran_statuses"}
    baselines_raw = raw.pop("baselines", {}) if type(raw) is dict else {}  # optional: protocol 1 has none
    gate_keys = {"max_rejection", "min_scored", "min_scored_cell", "max_control"}
    eval_keys = {"image_digest", "limits", "workers", "submission_wall_ms", "control_repeat"}
    if type(raw) is not dict or set(raw) != keys or type(raw["gates"]) is not dict or set(raw["gates"]) != gate_keys \
            or type(raw["evaluation"]) is not dict or set(raw["evaluation"]) != eval_keys:
        raise ValueError("protocol definition has missing or unknown keys")
    ev = raw["evaluation"]
    if not all(type(raw[k]) is str and raw[k] for k in ("protocol", "generator")) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", str(raw["key_id_prefix"])):
        raise ValueError("protocol, generator and key_id_prefix must be plain strings")
    families, cohorts = raw["families"], raw["cohorts"]
    if type(families) is not list or not families or len(set(families)) != len(families) or not all(type(f) is str and re.fullmatch(r"[A-Z]+", f) for f in families):
        raise ValueError("families must be distinct upper-case names")
    if type(cohorts) is not list or not cohorts or not all(type(c) is list and len(c) == 2 and type(c[0]) is str and SPLIT.fullmatch(c[0]) and is_int(c[1], 1) for c in cohorts) \
            or len({c[0] for c in cohorts}) != len(cohorts):
        raise ValueError("cohorts must be [split, days per family] with distinct splits")
    witnesses, controls = _pins(raw["witnesses"]), _pins(raw["controls"])
    if set(witnesses) & set(controls) or len(set(witnesses.values()) | set(controls.values())) != len(witnesses) + len(controls):
        raise ValueError("witness and control names and hashes must all differ")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(ev["image_digest"])):
        raise ValueError("image_digest must be an immutable sha256 digest")
    if type(ev["limits"]) is not dict or not ev["limits"] or not all(type(k) is str and re.fullmatch(r"[a-z_]+", k) and is_int(v, 1) for k, v in ev["limits"].items()):
        raise ValueError("limits must map names to positive integers")
    if not all(is_int(ev[k], 1) for k in ("workers", "submission_wall_ms", "control_repeat")):
        raise ValueError("workers, submission_wall_ms and control_repeat must be positive integers")
    statuses = raw["control_ran_statuses"]
    if type(statuses) is not list or not statuses or not all(s in STATUSES and s != "EVAL_INFRA_ERROR" for s in statuses):
        raise ValueError("control_ran_statuses must name evaluator statuses")
    gates = {k: _ratio(v) for k, v in raw["gates"].items()}
    baselines = _baselines(baselines_raw, families, [c[0] for c in cohorts])
    if set(baselines) & (set(witnesses) | set(controls)) or {b["sha256"] for b in baselines.values()} & (set(witnesses.values()) | set(controls.values())) \
            or len({b["sha256"] for b in baselines.values()}) != len(baselines):
        raise ValueError("baseline names and hashes must differ from every witness and control")
    return Protocol(baselines=baselines, id=raw["protocol"], key_id_prefix=raw["key_id_prefix"], generator=raw["generator"], families=tuple(families),
                    cohorts=tuple((c[0], c[1]) for c in cohorts), **gates, witnesses=witnesses, controls=controls,
                    image_digest=ev["image_digest"], limits=dict(ev["limits"]), workers=ev["workers"],
                    submission_wall_ms=ev["submission_wall_ms"], control_repeat=ev["control_repeat"],
                    control_ran_statuses=tuple(statuses), sha256=sha(data))


# -- draw ledger ---------------------------------------------------------------------------------
# One JSON object per line. `begin` is appended before any day is generated, `end` after the receipt is written.
# Each row carries the hash of the previous row and its own hash. A protocol id may begin once and end once.


def _row_sha(row: dict) -> str:
    return sha(json.dumps({k: v for k, v in row.items() if k != "row_sha256"}, sort_keys=True, separators=(",", ":")).encode("ascii"))


def read_ledger(data: bytes) -> list:
    """Parse and verify a whole ledger. ValueError on any broken line, hash, chain link or repeated protocol."""
    if data and not data.endswith(b"\n"):
        raise ValueError("draw ledger ends in a truncated row")
    rows, previous, begun = [], ZERO, {}
    for line in data.split(b"\n")[:-1]:
        row = strict_json(line)
        if type(row) is not dict or row.get("previous_sha256") != previous or row.get("row_sha256") != _row_sha(row):
            raise ValueError("draw ledger row or chain is broken")
        event, protocol, key = row.get("event"), row.get("protocol"), row.get("exam_key_sha256")
        if type(protocol) is not str or type(key) is not str or not HEX64.fullmatch(key):
            raise ValueError("draw ledger row lacks a protocol id or key commitment")
        if event == "begin" and protocol not in begun:
            begun[protocol] = {"key": key, "ended": False}
        elif event == "end" and protocol in begun and not begun[protocol]["ended"] and begun[protocol]["key"] == key:
            begun[protocol]["ended"] = True
        else:
            raise ValueError("draw ledger has a repeated, unmatched or out-of-order protocol entry")
        previous = row["row_sha256"]
        rows.append(row)
    return rows


def append_ledger(path: Path, make) -> dict:
    """Under an exclusive lock: verify the ledger, build the next row from it, append and fsync."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        existing = stream.read()
        rows = read_ledger(existing)
        row = make(rows) | {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "previous_sha256": rows[-1]["row_sha256"] if rows else ZERO}
        row["row_sha256"] = _row_sha(row)
        line = json.dumps(row, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"
        read_ledger(existing + line)  # a row that would break the rules (a second draw of one protocol) is never written
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    return row


class Refused(Exception):
    pass


def ledger_problems(protocol: Protocol, receipt: dict, receipt_sha256: str, ledger: bytes | None) -> tuple:
    """(problems, the two ledger rows of this protocol). The receipt must be the one this ledger recorded."""
    try:
        rows = read_ledger(ledger) if ledger is not None else None
    except (ValueError, RecursionError):
        rows = None
    if rows is None:
        return ["draw_ledger:unreadable"], None
    mine = [r for r in rows if r["protocol"] == protocol.id]
    if len(mine) != 2:
        return ["draw_ledger:no_completed_draw"], None
    begin, end = mine
    ok = (end.get("status") == "COMPLETE" and begin.get("exam_key_sha256") == receipt.get("exam_key_sha256")
          and begin.get("key_id") == receipt.get("key_id") and end.get("scenario_set_sha256") == receipt.get("scenario_set_sha256")
          and end.get("receipt_sha256") == receipt_sha256)
    problems = [] if ok else ["draw_ledger:receipt_differs"]
    if begin.get("protocol_sha256") != protocol.sha256:
        # The definition judged with must be the file the draw was made under: no threshold changes after the draw.
        problems.append("draw_ledger:protocol_differs")
    entry = {"begin": begin, "end": end, "head_sha256": rows[-1]["row_sha256"], "rows": len(rows)}
    return problems, entry


# -- draw ----------------------------------------------------------------------------------------


def draw(repo: Path, private: Path, protocol: Protocol, ledger: Path | None = None) -> int:
    ledger = ledger if ledger is not None else private.absolute().parent / "DRAW-LEDGER.jsonl"
    git = lambda *a: subprocess.check_output(["git", "-C", str(repo), *a], text=True).strip()  # noqa: E731
    if git("status", "--porcelain", "--untracked-files=no"):
        print("REFUSED: tracked source is dirty")
        return 2
    for name in ("cb-validator", "cb-eval", "conveyorbench"):
        sys.path.insert(0, str(repo / "packages" / name / "src"))
    gen = importlib.import_module("conveyorbench.scenarios.generate")
    from conveyorbench import canon
    from cb_eval import release
    from cb_eval.evidence import code_identities

    if not all(Path(m.__file__).resolve().is_relative_to(repo.resolve()) for m in (gen, canon, release)):
        print("REFUSED: modules imported from outside the repository")
        return 2
    if gen.GENERATOR_VERSION != protocol.generator:
        print("REFUSED: generator version differs from the protocol")
        return 2
    if os.path.lexists(private):
        print("REFUSED: the private directory already exists")
        return 2
    if ledger.absolute().parent.resolve().is_relative_to(private.absolute().parent.resolve() / private.name):
        print("REFUSED: the draw ledger must live outside the private directory")
        return 2
    key = secrets.token_hex(32).encode("ascii")
    key_id = f"{protocol.key_id_prefix}-{sha(key)[:12]}"

    def begin(rows):
        if any(r["protocol"] == protocol.id for r in rows):
            raise Refused
        return {"event": "begin", "protocol": protocol.id, "protocol_sha256": protocol.sha256, "exam_key_sha256": sha(key), "key_id": key_id}

    try:
        append_ledger(ledger, begin)  # before anything is generated: from here on this protocol's one draw is spent
    except Refused:
        print("REFUSED: the draw ledger already has a draw for this protocol")
        return 2
    except (OSError, ValueError) as error:
        print(f"REFUSED: draw ledger unusable ({type(error).__name__})")
        return 2
    os.mkdir(private, 0o700)  # exclusive
    write_new(private / "exam.key", key)
    write_new(private / "controller-seed.key", secrets.token_hex(32).encode("ascii"))
    days = private / "days"
    days.mkdir(mode=0o700)
    cells, hashes, scenarios, status = {}, {}, [], "COMPLETE"
    for split, per_family in protocol.cohorts:
        (days / split).mkdir(mode=0o700)
        for family in protocol.families:
            cell = cells.setdefault(f"{split}:{family}", {"accepted": 0, "rejected": 0})
            for index in range(per_family):
                try:
                    raw = gen.generate(family, key=key, key_id=key_id, index=index, split=split)
                except Exception as error:  # noqa: BLE001 - an exhausted or failed day ends the draw; no replacement
                    status = f"INCOMPLETE:{type(error).__name__}"
                    break
                rejected = raw["provenance"]["params"]["generation_attempt"]
                cell["accepted"] += 1
                cell["rejected"] += rejected
                hashes[raw["id"]] = canon.canonical_hash(raw)
                scenarios.append(raw)
                write_new(days / split / f"{raw['id']}.json", canon.canonical_json(raw) + b"\n")
            if status != "COMPLETE":
                break
        if status != "COMPLETE":
            break
    receipt = {"protocol": protocol.id, "protocol_sha256": protocol.sha256, "status": status, "repo_head": git("rev-parse", "HEAD"),
               "generator": gen.GENERATOR_VERSION, "exam_key_sha256": sha(key), "key_id": key_id,
               "controller_seed_sha256": sha((private / "controller-seed.key").read_bytes()),
               "code_identities": {k: v["source_sha256"] for k, v in code_identities().items() if isinstance(v, dict)},
               "cells": cells, "accepted": len(hashes)}
    if status == "COMPLETE":
        if len(hashes) != protocol.drawn or len(set(hashes.values())) != protocol.drawn:
            receipt["status"] = "INCOMPLETE:roster"
        else:
            frozen = release.set_text(hashes).encode("ascii")
            write_new(days / "SCENARIO-HASHES.sha256", frozen)
            receipt |= {"scenario_set_sha256": sha(frozen), "day_ids": sorted(hashes)}
            exam = release.exam_identity(scenarios=scenarios)
            retired = release.retired_replay_hashes(repo / "scenarios/retired/REPLAYS.sha256")
            replays = list(repo.rglob("*.cbr.jsonl.gz")) + list(repo.rglob("*.cbr.jsonl"))
            public = [p for area in ("dev", "retired") for p in (repo / "scenarios" / area).rglob("*.json")]
            overlaps = release.public_replay_overlaps(replays, exam, retired_replay_hashes=retired)
            overlaps.update(release.public_scenario_overlaps(public, exam))
            receipt |= {"overlap_checked_replays": len(replays), "overlap_checked_scenarios": len(public), "overlaps": len(overlaps)}
            if overlaps:
                receipt["status"] = "INVALID:overlap"
    receipt_bytes = json.dumps(receipt, sort_keys=True, indent=1).encode() + b"\n"
    write_new(private / "DRAW-RECEIPT.json", receipt_bytes)
    append_ledger(ledger, lambda rows: {"event": "end", "protocol": protocol.id, "exam_key_sha256": sha(key), "status": receipt["status"],
                                        "scenario_set_sha256": receipt.get("scenario_set_sha256"), "receipt_sha256": sha(receipt_bytes)})
    print(json.dumps({"status": receipt["status"], "accepted": receipt["accepted"], "receipt_sha256": sha(receipt_bytes)}))
    return 0 if receipt["status"] == "COMPLETE" else 2


# -- verdict -------------------------------------------------------------------------------------


def load_run(folder: Path) -> dict | None:
    """None when the evaluator left no readable evidence; the verdict is then INCOMPLETE.

    The hashes are of the bytes that were parsed, so what is judged is what is recorded.
    """
    try:
        results, manifest = (folder / "results.json").read_bytes(), (folder / "manifest.json").read_bytes()
        return {"results": strict_json(results), "manifest": strict_json(manifest), "results_sha256": sha(results), "manifest_sha256": sha(manifest)}
    except (OSError, ValueError, RecursionError):
        return None


def receipt_problems(protocol: Protocol, receipt) -> list:
    """Defects of the draw receipt against the protocol. Cells and counts come from the protocol's cohorts."""
    if type(receipt) is not dict:
        return ["draw:malformed"]
    out = []
    if receipt.get("protocol") != protocol.id or receipt.get("status") != "COMPLETE":
        out.append("draw:status")
    if receipt.get("generator") != protocol.generator:
        out.append("draw:generator")
    if not same(receipt.get("overlaps"), 0):
        out.append("draw:overlap")
    days, cells, identities = receipt.get("day_ids"), receipt.get("cells"), receipt.get("code_identities")
    if not id_list(days) or days != sorted(set(days)) or len(days) != protocol.drawn or not same(receipt.get("accepted"), protocol.drawn) \
            or {c: sum(1 for d in days if cell_of(d) == c) for c in protocol.cells} != protocol.cells:
        out.append("draw:roster")
    if type(cells) is not dict or set(cells) != set(protocol.cells) or not all(
            type(v) is dict and same(v.get("accepted"), protocol.cells[c]) and is_int(v.get("rejected")) for c, v in cells.items()):
        out.append("draw:cells")
    if not all(type(receipt.get(k)) is str and HEX64.fullmatch(receipt[k]) for k in ("scenario_set_sha256", "controller_seed_sha256", "exam_key_sha256")) \
            or type(identities) is not dict or not identities or not all(type(v) is str for v in identities.values()):
        out.append("draw:identity")
    return out


def run_shape_ok(run: dict) -> bool:
    """Whether results.json and manifest.json have the shape every later check relies on."""
    rows, m = run.get("results"), run.get("manifest")
    if type(rows) is not list or not rows or type(m) is not dict:
        return False
    for r in rows:
        if type(r) is not dict or type(r.get("scenario_id")) is not str or type(r.get("success")) is not bool or r.get("status") not in STATUSES \
                or type(r.get("validator_errors")) is not list or not id_list(r.get("flags")) or (r["success"] and r["status"] != "OK"):
            return False
    return True


def episode_counts(m: dict, days: list) -> dict | None:
    """Episodes the evaluator ran and how many of them the validator graded and confirmed, from the manifest.

    `runs` lists every episode of every day. `run_safety` holds per-episode validator facts: `s1` is a mapping only
    when a replay existed, the validator read it without error and it agreed with the engine. An episode without a
    replay (budget exhausted before it started) is therefore not counted as graded. None when either is malformed.
    """
    runs, safety = m.get("runs"), m.get("run_safety")
    if type(runs) is not dict or type(safety) is not dict or set(runs) != set(days) or set(safety) != set(days):
        return None
    ran, graded, statuses = 0, 0, {}
    for day in days:
        listed = safety[day].get("runs") if type(safety[day]) is dict else None
        if type(runs[day]) is not list or not runs[day] or type(listed) is not list or len(listed) > len(runs[day]):
            return None
        for entry in runs[day]:
            if type(entry) is not dict or entry.get("status") not in STATUSES:
                return None
            statuses[entry["status"]] = statuses.get(entry["status"], 0) + 1
        if not all(type(entry) is dict for entry in listed):
            return None
        ran += len(runs[day])
        graded += sum(1 for entry in listed if type(entry.get("s1")) is dict)
    return {"run": ran, "graded": graded, "ungraded": ran - graded, "status_counts": dict(sorted(statuses.items()))}


def run_problems(name: str, run: dict, receipt: dict, protocol: Protocol, *, witness: bool) -> list:
    """Evidence defects of one evaluator run. Any defect makes the verdict INCOMPLETE, never PASS."""
    m, rows, days = run["manifest"], run["results"], receipt["day_ids"]
    policy = m.get("evaluation_policy") if type(m.get("evaluation_policy")) is dict else {}
    artifacts = m.get("result_artifacts") if type(m.get("result_artifacts")) is dict else {}
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    out = []
    if m.get("submission_sha256") != protocol.pins[name]:
        out.append("submission")
    if sorted(r["scenario_id"] for r in rows) != days or m.get("scenarios") != days:
        out.append("roster")
    # The manifest must describe exactly these result bytes; identity lives in the manifest, outcomes in the rows.
    if artifacts.get("results.json") != run["results_sha256"]:
        out.append("results_binding")
    if not same(m.get("successes"), sum(1 for r in rows if r["success"])) or not same(m.get("status_counts"), dict(sorted(counts.items()))):
        out.append("results_summary")
    if m.get("frozen_scenario_set_sha256") != receipt["scenario_set_sha256"] or m.get("scenario_set_sha256") != receipt["scenario_set_sha256"]:
        out.append("frozen_set")
    if m.get("generators") != [protocol.generator]:
        out.append("generator")
    if m.get("complete") is not True or any(not same(m.get(key), []) for key in MUST_BE_EMPTY):
        out.append("incomplete")
    if not same(m.get("publication_blockers"), []):
        out.append("blockers")
    if any(not id_list(m.get(key)) or not set(m[key]) <= set(days) or len(set(m[key])) != len(m[key]) for key in MUST_BE_LISTS):
        out.append("keys")
    artifact_policy = m.get("artifact_policy")
    if policy.get("hidden") is not True or type(artifact_policy) is not dict or artifact_policy.get("hidden") is not True:
        out.append("not_hidden")  # the evaluator writes the mode twice; both must say hidden
    if policy.get("controller_seed_secret_sha256") != receipt["controller_seed_sha256"]:
        out.append("seed")
    identities = m.get("code_identities") if type(m.get("code_identities")) is dict else {}
    if {k: v.get("source_sha256") for k, v in identities.items() if type(v) is dict} != receipt["code_identities"]:
        out.append("code_identity")
    if m.get("image_digest") != protocol.image_digest or m.get("image") != protocol.image_digest:
        out.append("image")
    if not same(m.get("limits"), protocol.limits):
        out.append("limits")
    repeat = len(days) if witness else protocol.control_repeat
    if not same(policy.get("workers"), protocol.workers) or not same(policy.get("submission_wall_ms"), protocol.submission_wall_ms) \
            or not same(m.get("submission_wall_ms"), protocol.submission_wall_ms) or not same(policy.get("determinism_sample"), repeat):
        out.append("policy")
    episodes = episode_counts(m, days)
    if episodes is None:
        out.append("runs")
    sample = m.get("determinism_sample") if id_list(m.get("determinism_sample")) else []
    if len(sample) != min(repeat, len(days)) or len(set(sample)) != len(sample) or not set(sample) <= set(days) \
            or (episodes is not None and any(len(m["runs"][day]) < 2 for day in sample)):
        out.append("repeat_coverage")
    if not witness and any(r["status"] not in protocol.control_ran_statuses for r in rows):
        # A control that crashed, hit a limit or never started has not shown that its strategy scores nothing.
        out.append("did_not_run")
    return [f"{name}:{p}" for p in out]


def disagreeing_days(run: dict) -> set:
    """V2: days where the independent validator did not confirm the engine."""
    listed = run["manifest"].get("evaluator_disagreements")
    return set(listed if id_list(listed) else ()) | {
        r["scenario_id"] for r in run["results"] if r["validator_errors"] or "evaluator_disagreement" in r["flags"]}


def solved_twice(run: dict) -> set:
    """Days this witness passed in two runs with identical outcomes."""
    m = run["manifest"]
    lists = [m.get(key) if id_list(m.get(key)) else None for key in ("nondeterministic_scenarios", "determinism_unchecked", "determinism_wall_limited", "determinism_sample")]
    if any(value is None for value in lists):
        return set()
    bad, repeated = set(lists[0]) | set(lists[1]) | set(lists[2]), set(lists[3])
    return {r["scenario_id"] for r in run["results"] if r["success"] is True and r["status"] == "OK"
            and r["scenario_id"] in repeated and r["scenario_id"] not in bad}


def at_least(part: int, whole: int, ratio: tuple) -> bool:
    return part * ratio[1] >= whole * ratio[0]


def at_most(part: int, whole: int, ratio: tuple) -> bool:
    return part * ratio[1] <= whole * ratio[0]


def assess(receipt, witnesses: dict, controls: dict, protocol: Protocol) -> dict:
    """The whole decision. Pure: same inputs, same output. Each run is `load_run` output or None."""
    runs = {**witnesses, **controls}
    problems = receipt_problems(protocol, receipt)
    if set(witnesses) != set(protocol.witnesses) or len(runs) != len(witnesses) + len(controls):
        problems.append("witness_set")
    if set(controls) != protocol.weak_programs:
        problems.append("control_set")
    problems += [f"{name}:missing" for name, run in runs.items() if run is None]
    problems += [f"{name}:malformed" for name, run in runs.items() if run is not None and not run_shape_ok(run)]
    if problems:  # nothing below can be computed from a wrong receipt, run set or file shape
        return {"protocol": protocol.id, "verdict": "INCOMPLETE", "problems": problems}
    for name, run in runs.items():
        problems += run_problems(name, run, receipt, protocol, witness=name in witnesses)
    days, cells = receipt["day_ids"], protocol.cells
    generation = {c: at_most(v["rejected"], v["accepted"] + v["rejected"], protocol.max_rejection) for c, v in receipt["cells"].items()}
    solved = {name: solved_twice(run) for name, run in witnesses.items()}
    scored = sorted(d for d in days if any(d in s for s in solved.values()))
    dropped = sorted(set(days) - set(scored))
    per_cell = {c: {"drawn": n, "scored": sum(1 for d in scored if cell_of(d) == c)} for c, n in sorted(cells.items())}
    v1 = at_least(len(scored), len(days), protocol.min_scored) and all(at_least(v["scored"], v["drawn"], protocol.min_scored_cell) for v in per_cell.values())
    disagreements = {name: len(disagreeing_days(run)) for name, run in runs.items()}
    episodes = {name: episode_counts(run["manifest"], days) for name, run in runs.items()}
    status_counts = {}
    for name, run in runs.items():
        counts = {}
        for r in run["results"]:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        status_counts[name] = dict(sorted(counts.items()))
    control_rows, baseline_rows = {}, {}
    witness_passed = {name: {r["scenario_id"] for r in run["results"] if r["success"] is True} for name, run in witnesses.items()}
    for name, run in controls.items():
        passed = {r["scenario_id"] for r in run["results"] if r["success"] is True}
        if name in protocol.baselines:
            ran = sum(1 for r in run["results"] if r["status"] in protocol.control_ran_statuses)
            baseline_rows[name] = baseline_row(protocol.baselines[name], passed, witness_passed, {"drawn": days, "scored": scored}) \
                | {"passed_drawn": len(passed), "passed_scored": len(passed & set(scored)), "ran": ran, "did_not_run": len(days) - ran}
            continue
        ran = sum(1 for r in run["results"] if r["status"] in protocol.control_ran_statuses)
        control_rows[name] = {"passed_drawn": len(passed), "passed_scored": len(passed & set(scored)), "ran": ran, "did_not_run": len(days) - ran,
                              "ok": at_most(len(passed), len(days), protocol.max_control) and at_most(len(passed & set(scored)), len(scored), protocol.max_control)}
    gates = {"generation": all(generation.values()), "V1_solvable": v1, "V2_grading": not any(disagreements.values()),
             "V4_floor": all(v["ok"] for v in control_rows.values())}
    if protocol.baselines:  # a protocol without baselines keeps exactly the four gates it was frozen with
        gates["V5_baseline"] = all(v["ok"] for v in baseline_rows.values())
    verdict = "INCOMPLETE" if problems else ("PASS" if all(gates.values()) else "FAIL")
    known = [e for e in episodes.values() if e is not None]
    return {"protocol": protocol.id, "verdict": verdict, "problems": problems, "gates": gates,
            "scenario_set_sha256": receipt["scenario_set_sha256"], "drawn": len(days), "scored": len(scored), "dropped": dropped,
            "per_cell": per_cell, "generation_cells": receipt["cells"],
            "witnesses": {n: {"solved_twice": len(s), "only_this_witness": len(s - set().union(*(o for k, o in solved.items() if k != n)))}
                          for n, s in solved.items()},
            "controls": control_rows, **({"baselines": baseline_rows} if protocol.baselines else {}), "status_counts": status_counts,
            # Disclosure only, no gate: days passed by every program in each split x family cell (drawn days).
            "passed_per_cell": {name: {c: sum(1 for r in run["results"] if r["success"] is True and cell_of(r["scenario_id"]) == c) for c in sorted(cells)}
                                for name, run in runs.items()}, "result_rows": sum(len(run["results"]) for run in runs.values()),
            # Episodes are counted from each manifest's per-day run lists; None when any manifest lacks them.
            "episodes": episodes, "episodes_run": sum(e["run"] for e in known) if len(known) == len(runs) else None,
            "episodes_graded": sum(e["graded"] for e in known) if len(known) == len(runs) else None,
            "grading_disagreements": disagreements, "scored_day_ids": scored}


def judge(protocol: Protocol, receipt_path: Path, receipt_sha256: str, ledger_path: Path, witnesses: dict, controls: dict) -> dict:
    """Read every input once, judge, and record what was read. Never raises on bad evidence."""
    inputs = {"protocol_sha256": protocol.sha256, "receipt_sha256": None, "draw_ledger": None, "runs": {}}
    try:
        try:
            receipt_bytes = Path(receipt_path).read_bytes()
            receipt = strict_json(receipt_bytes)
        except (OSError, ValueError, RecursionError):
            receipt_bytes, receipt = None, None
        try:
            ledger_bytes = Path(ledger_path).read_bytes()
        except OSError:
            ledger_bytes = None
        loaded = {role: {name: load_run(Path(folder)) for name, folder in group.items()} for role, group in (("w", witnesses), ("c", controls))}
        inputs["runs"] = {name: None if run is None else {"manifest_sha256": run["manifest_sha256"], "results_sha256": run["results_sha256"]}
                          for group in loaded.values() for name, run in group.items()}
        result = assess(receipt, loaded["w"], loaded["c"], protocol)
        extra = []
        if receipt_bytes is not None:
            inputs["receipt_sha256"] = sha(receipt_bytes)
            if inputs["receipt_sha256"] != receipt_sha256:
                extra.append("receipt_sha256")
            if type(receipt) is dict:
                found, inputs["draw_ledger"] = ledger_problems(protocol, receipt, inputs["receipt_sha256"], ledger_bytes)
                extra += found
        if extra:
            result["problems"] = extra + result["problems"]
            result["verdict"] = "INCOMPLETE"
    except Exception as error:  # noqa: BLE001 - defective evidence is INCOMPLETE with a written verdict, never a crash
        result = {"protocol": protocol.id, "verdict": "INCOMPLETE", "problems": [f"internal:{type(error).__name__}"]}
    return result | {"inputs": inputs}


def named(pairs: list) -> dict:
    out = {}
    for pair in pairs:
        name, _, folder = pair.partition("=")
        if not name or not folder or name in out:
            raise ValueError("bad NAME=DIR argument")
        out[name] = folder
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    default = str(PROTOCOL_DIR / "validity-1.json")
    p_draw = sub.add_parser("draw")
    p_draw.add_argument("--repo", required=True)
    p_draw.add_argument("--private", required=True)
    p_draw.add_argument("--ledger", help="draw ledger outside the private directory (default: DRAW-LEDGER.jsonl next to it)")
    p_verdict = sub.add_parser("verdict")
    p_verdict.add_argument("--receipt", required=True)
    p_verdict.add_argument("--receipt-sha256", required=True, help="SHA-256 of the receipt as published after the draw")
    p_verdict.add_argument("--ledger", required=True, help="the draw ledger that `draw` appended to")
    p_verdict.add_argument("--protocol-sha256", help="refuse a definition file with another SHA-256")
    p_verdict.add_argument("--witness", action="append", default=[])
    p_verdict.add_argument("--control", action="append", default=[])
    p_verdict.add_argument("--out", required=True)
    p_plan = sub.add_parser("plan", help="print the protocol definition as `key value...` lines for run_protocol.sh")
    for p in (p_draw, p_verdict, p_plan):
        p.add_argument("--protocol-file", default=default, help="protocol definition (default: protocol 1)")
    args = parser.parse_args(argv)
    try:
        protocol = load_protocol(Path(args.protocol_file))
        if getattr(args, "protocol_sha256", None) not in (None, protocol.sha256):
            raise ValueError("protocol definition differs from --protocol-sha256")
        runs = (named(args.witness), named(args.control)) if args.command == "verdict" else None
    except (OSError, ValueError, RecursionError) as error:
        print(f"REFUSED: {error}")
        return 2
    if args.command == "draw":
        return draw(Path(args.repo).resolve(), Path(args.private), protocol, Path(args.ledger) if args.ledger else None)
    if args.command == "plan":
        lines = [("protocol", protocol.id), ("protocol_sha256", protocol.sha256), ("image", protocol.image_digest),
                 ("limits", json.dumps(protocol.limits, sort_keys=True, separators=(",", ":"))), ("workers", protocol.workers),
                 ("drawn", protocol.drawn), ("control_repeat", protocol.control_repeat), ("splits", *(s for s, _ in protocol.cohorts))]
        lines += [("witness", n, h) for n, h in protocol.witnesses.items()] + [("control", n, h) for n, h in protocol.controls.items()] \
            + [("control", n, b["sha256"]) for n, b in protocol.baselines.items()]
        print("\n".join(" ".join(str(part) for part in line) for line in lines))
        return 0
    result = judge(protocol, Path(args.receipt), args.receipt_sha256, Path(args.ledger), *runs)
    try:
        write_new(Path(args.out), json.dumps(result, sort_keys=True, indent=1).encode() + b"\n", 0o644)
    except OSError as error:
        print(f"REFUSED: cannot write the verdict ({type(error).__name__})")
        return 2
    print(json.dumps({"verdict": result["verdict"], "gates": result.get("gates"), "scored": result.get("scored"), "problems": result["problems"]}))
    return {"PASS": 0, "FAIL": 1}.get(result["verdict"], 2)


def _entry() -> int:
    """Exit 0 PASS, 1 FAIL, 2 anything else. An unexpected error must never leave with FAIL's status."""
    try:
        return main()
    except SystemExit as stop:  # argparse usage errors
        return stop.code if stop.code in (0, 2) else 2
    except BaseException as error:  # noqa: BLE001 - last line of the exit-code contract
        print(f"REFUSED: unexpected error: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(_entry())
