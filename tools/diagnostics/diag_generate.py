"""Generate the public reference-diagnostic cohort once; never overwrite, retry or replace.

Run with the pinned interpreter as `python -I -B diag_generate.py ...` after root has
committed plan.json and this file's hash. Calls the production generate() under a counting
wrapper; every candidate attempt is counted, including exhaustion. No evaluator, Docker,
model or private input is touched. Source is only read (git calls use GIT_OPTIONAL_LOCKS=0).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

WHITESPACE = b" \t\n\r\x0b\x0c"  # bytes.strip() removes these; cli `run` strips the secret file
GUARD_PREFIX = "generated invalid scenario: "
FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")
PACKAGES = ("conveyorbench", "cb-eval", "cb-validator")
SIGNATURES = {  # (module attr, function) -> ([parameter names], [keyword-only names])
    ("gen", "generate"): (["family", "key", "key_id", "index", "split", "params"], ["key", "key_id", "index", "split", "params"]),
    ("gen", "_generate_once"): (["family", "key", "key_id", "index", "split", "params", "attempt"], ["key", "key_id", "index", "split", "params", "attempt"]),
    ("canon", "canonical_json"): (["obj"], []),
    ("canon", "canonical_hash"): (["obj"], []),
    ("release", "set_text"): (["entries"], []),
    ("release", "exam_identity"): (["frozen", "scenarios"], []),
    ("release", "public_replay_overlaps"): (["paths", "exam", "retired_replay_hashes"], ["retired_replay_hashes"]),
    ("release", "public_scenario_overlaps"): (["paths", "exam"], []),
    ("release", "retired_replay_hashes"): (["path"], []),
}


class Refused(Exception):
    """A pre-generation check failed; nothing was drawn."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_exclusive(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def read_regular(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        return stream.read()


def git(repo: Path, *args: str) -> str:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False)
    if done.returncode:
        raise Refused(f"git {args[0]} failed")
    return done.stdout.strip()


# -- checks that run before any generator call ---------------------------------------------------


def load_plan(path: Path, expected_sha256: str, script_sha256: str) -> dict:
    data = read_regular(path)
    if sha256_bytes(data) != expected_sha256:
        raise Refused("plan sha256 mismatch")
    plan = json.loads(data)
    if Path(__file__).resolve().name != plan["generation_script"]["name"]:
        raise Refused("script name differs from plan")
    own = sha256_bytes(Path(__file__).read_bytes())
    if not (own == script_sha256 == plan["generation_script"]["sha256"]):
        raise Refused("script sha256 differs from argument or plan")
    return plan


def check_runtime(plan: dict) -> None:
    required = tuple(plan["evaluation"]["python_version"])
    if sys.version_info[:3] != required or sys.executable != plan["evaluation"]["python"]:
        raise Refused("interpreter is not the pinned CPython")
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise Refused("run with python -I -B (isolated, no bytecode writes into the read-only source)")


def check_source(repo: Path, plan: dict) -> None:
    src = plan["frozen_source"]
    if git(repo, "rev-parse", "HEAD") != src["head"]:
        raise Refused("repository HEAD differs from plan")
    if git(repo, "rev-parse", "HEAD:packages/conveyorbench/src") != src["source_tree_packages_conveyorbench_src"]:
        raise Refused("generator source tree differs from plan")
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise Refused("tracked source is dirty")
    for rel, expected in {**src["file_sha256"], src["protocol_json"]["path"]: src["protocol_json"]["sha256"]}.items():
        if rel.startswith("/"):
            continue  # operator-side files (wrapper) are not source
        if sha256_bytes(read_regular(repo / rel)) != expected:
            raise Refused(f"source file hash differs: {rel}")


def load_modules(repo: Path, plan: dict) -> SimpleNamespace:
    for name in reversed(PACKAGES):
        sys.path.insert(0, str(repo / "packages" / name / "src"))
    from conveyorbench import canon
    from cb_eval import release
    from cb_eval.evidence import code_identities

    gen = importlib.import_module("conveyorbench.scenarios.generate")  # the package re-exports a function under this name
    mods = SimpleNamespace(gen=gen, canon=canon, release=release)
    for module in (gen, canon, release):
        if not Path(module.__file__).resolve().is_relative_to(repo):
            raise Refused("module imported from outside the frozen checkout")
    src = plan["frozen_source"]
    if gen.GENERATOR_VERSION != src["generator"]:
        raise Refused("generator version differs from plan")
    ids = code_identities()
    wanted = {"engine": src["engine_source_sha256"], "validator": src["validator_source_sha256"], "evaluator": src["evaluator_source_sha256"]}
    if {k: ids[k]["source_sha256"] for k in wanted} != wanted:
        raise Refused("engine/validator/evaluator source identity differs from plan")
    check_signatures(mods)
    return mods


def check_signatures(mods) -> None:
    for (holder, name), (names, keyword_only) in SIGNATURES.items():
        params = inspect.signature(getattr(getattr(mods, holder), name)).parameters
        kinds = [p for p, v in params.items() if v.kind is inspect.Parameter.KEYWORD_ONLY]
        if list(params) != names or kinds != keyword_only:
            raise Refused(f"production signature changed: {holder}.{name}")


def check_secret(path: Path, commitment: str) -> None:
    data = read_regular(path)
    if len(data) != 32 or data[:1] in WHITESPACE or data[-1:] in WHITESPACE or sha256_bytes(data) != commitment:
        raise Refused("controller secret is not the committed 32 bytes (or edge byte would be stripped)")


def mint_secret(path: Path) -> str:
    """Write 32 random bytes whose edge bytes survive bytes.strip(); print only the commitment."""
    while True:
        data = os.urandom(32)
        if data[:1] not in WHITESPACE and data[-1:] not in WHITESPACE:
            break
    write_exclusive(path, data)
    return sha256_bytes(data)


# -- counting ------------------------------------------------------------------------------------


def guard_categories(error: ValueError):
    """Same acceptance test as the production retry loop; None means a non-guard error."""
    message = str(error)
    if not message.startswith(GUARD_PREFIX):
        return None
    problems = message[len(GUARD_PREFIX):].split("; ")
    if not all(p.startswith(("feasibility:", "generated SURGE ")) for p in problems):
        return None
    return sorted({"necessary_bound" if p.startswith("feasibility:") else p for p in problems})


def counting(original, sink: list):
    def wrapped(family, **kwargs):
        attempt = kwargs.get("attempt", 0)
        try:
            result = original(family, **kwargs)
        except ValueError as error:
            categories = guard_categories(error)
            sink.append({"a": attempt, "o": "error" if categories is None else "rejected", "c": categories or [], "t": type(error).__name__})
            raise
        except BaseException as error:
            sink.append({"a": attempt, "o": "error", "c": [], "t": type(error).__name__})
            raise
        sink.append({"a": attempt, "o": "accepted", "c": []})
        return result

    return wrapped


def declared_days(plan: dict):
    for cohort in plan["generation"]["cohorts"]:
        for family in FAMILIES:
            for index in range(cohort["first_index"], cohort["first_index"] + cohort["per_family"]):
                yield cohort["split"], family, index


# -- run -----------------------------------------------------------------------------------------


class Journal:
    def __init__(self, path: Path) -> None:
        self.stream = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb")

    def row(self, row: dict) -> None:
        self.stream.write(json.dumps(row, sort_keys=True).encode("ascii") + b"\n")
        self.stream.flush()
        os.fsync(self.stream.fileno())


def run(args, *, load=load_modules, source=check_source, runtime=check_runtime) -> int:
    repo, out = Path(args.repo).resolve(), Path(args.out)
    plan = load_plan(Path(args.plan), args.plan_sha256, args.script_sha256)
    runtime(plan)
    source(repo, plan)
    check_secret(Path(args.controller_secret), args.controller_secret_sha256)
    mods = load(repo, plan)
    replays = [Path(p) for p in args.public_replay]
    if any(not p.is_file() for p in replays):
        raise Refused("a --public-replay path is not a file")
    gcfg = plan["generation"]
    key = gcfg["diagnostic_key_utf8"].encode("utf-8")
    if sha256_bytes(key) != gcfg["diagnostic_key_sha256"]:
        raise Refused("key text differs from its committed hash")
    if out.exists() or out.is_symlink() or not out.parent.is_dir():
        raise Refused("output must be a new directory under an existing parent")
    os.mkdir(out, 0o700)  # exclusive; kept on any later failure
    journal = Journal(out / "RESULTS.jsonl")
    journal.row({"kind": "start", "plan_sha256": args.plan_sha256, "script_sha256": args.script_sha256, "head": plan["frozen_source"]["head"],
                 "source_tree": plan["frozen_source"]["source_tree_packages_conveyorbench_src"], "generator": plan["frozen_source"]["generator"],
                 "python": sys.version.split()[0], "key_sha256": gcfg["diagnostic_key_sha256"], "key_id": gcfg["key_id"],
                 "controller_secret_sha256": args.controller_secret_sha256, "declared_days": 120, "public_replays_supplied": len(replays)})
    status, cells, hashes, scenarios, files = "COMPLETE", {}, {}, [], []
    original = mods.gen._generate_once
    try:
        for seq, (split, family, index) in enumerate(declared_days(plan)):
            cell = cells.setdefault(f"{split}:{family}", {"accepted": 0, "rejected": 0})
            sink: list = []
            mods.gen._generate_once = counting(original, sink)
            row = {"kind": "day", "seq": seq, "split": split, "family": family, "index": index, "attempts": sink}
            try:
                raw = mods.gen.generate(family, key=key, key_id=gcfg["key_id"], index=index, split=split)
            except Exception as error:  # noqa: BLE001 - record incomplete generation; never retry unexpected failures
                cell["rejected"] += sum(1 for a in sink if a["o"] == "rejected")
                journal.row(row | {"status": "exhausted" if sink and all(a["o"] == "rejected" for a in sink) else "error", "error_type": type(error).__name__,
                                   "observed_rejected": sum(1 for a in sink if a["o"] == "rejected"), "count_complete": False})
                status = "INVALID_INCOMPLETE"
                break
            finally:
                mods.gen._generate_once = original
            prov = raw["provenance"]
            attempts = prov["params"]["generation_attempt"]
            expected_id = f"S-{split}-{family.lower()}-{index:03d}"
            consistent = (type(attempts) is int and raw["id"] == expected_id and bool(sink) and [a["a"] for a in sink] == list(range(attempts + 1))
                          and all(a["o"] == "rejected" for a in sink[:-1]) and sink[-1]["o"] == "accepted"
                          and (prov["generator"], prov["family"], prov["split"], prov["index"], prov["key_id"])
                          == (plan["frozen_source"]["generator"], family, split, index, gcfg["key_id"]))
            if not consistent:
                journal.row(row | {"status": "inconsistent", "count_complete": False})
                status = "INVALID_INCOMPLETE"
                break
            folder = out / split
            folder.mkdir(mode=0o700, exist_ok=True)
            data = mods.canon.canonical_json(raw) + b"\n"
            write_exclusive(folder / f"{raw['id']}.json", data)
            cell["accepted"] += 1
            cell["rejected"] += attempts
            hashes[raw["id"]] = mods.canon.canonical_hash(raw)
            scenarios.append(raw)
            files.append(folder / f"{raw['id']}.json")
            journal.row(row | {"status": "accepted", "id": raw["id"], "generation_attempt": attempts, "rejected": attempts, "canonical_sha256": hashes[raw["id"]],
                               "file": f"{split}/{raw['id']}.json", "file_sha256": sha256_bytes(data), "bytes": len(data)})
    finally:
        mods.gen._generate_once = original
    terminal = {"kind": "terminal", "status": status, "accepted": len(hashes), "cells": cells, "observed_only": status != "COMPLETE"}
    if status == "COMPLETE":
        terminal |= finish(out, plan, mods, scenarios, hashes, files, cells, replays, repo)
    else:
        terminal["days_not_attempted"] = 120 - len(hashes) - 1
    journal.row(terminal)
    journal.stream.close()
    print(json.dumps({"status": terminal["status"], "accepted": terminal["accepted"]}))
    return 0 if terminal["status"] == "COMPLETE" else 2


def finish(out, plan, mods, scenarios, hashes, files, cells, replays, repo) -> dict:
    if len(hashes) != 120 or len(set(hashes.values())) != 120:
        return {"status": "INVALID_INCOMPLETE", "reason": "roster is not 120 distinct days"}
    for path in files:  # exact-copy check: bytes round-trip to the recorded canonical hash
        data = read_regular(path)
        raw = json.loads(data)
        if mods.canon.canonical_json(raw) + b"\n" != data or mods.canon.canonical_hash(raw) != hashes[raw["id"]]:
            return {"status": "INVALID_INCOMPLETE", "reason": f"file bytes differ from canonical form: {path.name}"}
    frozen = mods.release.set_text(hashes).encode("ascii")
    write_exclusive(out / "SCENARIO-HASHES.sha256", frozen)
    write_exclusive(out / "MANIFEST.sha256", "".join(f"{sha256_bytes(read_regular(p))}  {p.relative_to(out).as_posix()}\n" for p in sorted(files)).encode("ascii"))
    table = "split_family\taccepted\trejected\n" + "".join(f"{g}\t{c['accepted']}\t{c['rejected']}\n" for g, c in sorted(cells.items()))
    write_exclusive(out / "REJECTIONS.tsv", table.encode("ascii"))
    retired = mods.release.retired_replay_hashes(repo / "scenarios/retired/REPLAYS.sha256")
    exam = mods.release.exam_identity(scenarios=scenarios)
    paths = list(repo.rglob("*.cbr.jsonl.gz")) + list(repo.rglob("*.cbr.jsonl")) + replays
    overlaps = mods.release.public_replay_overlaps(paths, exam, retired_replay_hashes=retired)
    overlaps.update(mods.release.public_scenario_overlaps([p for area in ("dev", "retired") for p in (repo / "scenarios" / area).rglob("*.json")], exam))
    if overlaps:
        write_exclusive(out / "OVERLAP-FAILURES.txt", "\n".join(sorted(overlaps)).encode("utf-8"))
        return {"status": "INVALID_OVERLAP", "overlaps": len(overlaps)}
    rejected = sum(c["rejected"] for c in cells.values())
    return {"observed_only": False, "scenario_set_sha256": sha256_bytes(frozen), "rejected_total": rejected, "attempted_total": 120 + rejected,
            "manifest_sha256": sha256_bytes(read_regular(out / "MANIFEST.sha256")), "rejections_tsv_sha256": sha256_bytes(table.encode("ascii")),
            "overlap_checked_replays": len(paths)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    mint = sub.add_parser("mint-secret", help="write 32 random bytes (new file, 0600); print only the sha256")
    mint.add_argument("--out", required=True)
    gen = sub.add_parser("generate")
    for name in ("repo", "plan", "plan-sha256", "script-sha256", "controller-secret", "controller-secret-sha256", "out"):
        gen.add_argument("--" + name, required=True)
    gen.add_argument("--public-replay", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        if args.command == "mint-secret":
            print(mint_secret(Path(args.out)))
            return 0
        return run(args)
    except Refused as error:
        print(f"refused before any generator call: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
