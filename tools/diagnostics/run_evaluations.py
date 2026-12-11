"""Trusted local glue: run the two frozen references once each through the official CLI, A then B.

Not a framework: it verifies bindings, calls `python -B -P -m cb_eval.cli` as a managed child, checks each
finished evaluation BEFORE the next starts, and emits a fixed public-safe summary. Never generates, retries,
resumes, rescopes or classifies. Details/tracebacks stay in the new private directory.
Run: <wrapper> <PY> -B -P run_evaluations.py --repo ... (see HANDOFF.md).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import traceback
import types
from pathlib import Path

ROLES = ("ref_a", "ref_b")
RECORD_FORMAT = "fb-public-ref-diagnostic-run-record/0.2"
RECEIPT_FORMAT = "fb-public-ref-diagnostic-generation-receipt/0.2"
RECEIPT_KEYS = {"format", "exit_code", "run_record_sha256", "plan_sha256", "generation_script_sha256", "results_jsonl_sha256", "scenario_set_sha256", "public_out",
                "public_replays"}
RECORD_KEYS = {"format", "plan_sha256", "generation_script_sha256", "evaluation_script_sha256", "controller_secret_sha256",
               "served_replays_sha256", "archive_sha256", "public_out", "private_out", "repo"}
OUTPUT_FORMAT = "fb-public-ref-diagnostic-output/0.1"
CODES = {"ARGS", "PLAN", "RECORD", "RUNTIME", "SOURCE", "INPUT", "ARCHIVE", "OUTPUT_DIR", "EXIT", "INCOMPLETE", "SAFETY", "IDENTITY", "MANIFEST",
         "TAMPER", "INTERRUPT", "EXCEPTION", "WRITE", "COMPLETE"}  # the only values the process ever prints
PROBE = ("import json,conveyorbench,cb_eval,cb_validator;from cb_eval.evidence import code_identities as c;"
         "print(json.dumps({'files':[m.__file__ for m in (conveyorbench,cb_eval,cb_validator)],'ids':c()}))")


class _Usage(Exception):
    """Argument error; its text may contain operator paths, so it is never printed."""


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            raise _Usage
        setattr(namespace, self.dest, values)


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse would echo the offending argument
        raise _Usage


class Stop(Exception):
    """A fixed public code; `detail` goes to a private file only."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cjson(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def same(a, b) -> bool:
    try:
        return cjson(a) == cjson(b)
    except (TypeError, ValueError):
        return False


def read(path, code="INPUT") -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            return stream.read()
    except OSError as error:
        raise Stop(code, f"cannot read {path}: {type(error).__name__}") from None


def parse(data: bytes, code="INPUT"):
    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("duplicate key")
        return out

    try:
        return json.loads(data, object_pairs_hook=unique, parse_constant=lambda t: (_ for _ in ()).throw(ValueError(t)))
    except ValueError:
        raise Stop(code, "invalid JSON") from None


def write_new(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


@contextlib.contextmanager
def shielded():
    """Ignore SIGINT/SIGTERM across a cleanup/finalization region so a second signal cannot skip it."""
    old = {s: signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)


def emit(status: str, code: str, stopped=None) -> int:
    """The only stdout: one fixed line from fixed vocabularies. Exit: 0 COMPLETE, 2 REFUSED, 3 INCOMPLETE, 130 INTERRUPT."""
    code = code if code in CODES else "EXCEPTION"
    stopped = stopped if stopped in (None, "preflight", *ROLES) else None
    with contextlib.suppress(Exception):
        sys.stdout.write(json.dumps({"status": status, "code": code, "stopped_at": stopped}) + "\n")
        sys.stdout.flush()
    return 0 if status == "COMPLETE" else 130 if code == "INTERRUPT" else 2 if status == "REFUSED" else 3


def diag(private: Path, name: str, text: str) -> None:
    """Best-effort private diagnostic, only into the directory this invocation created; a writer failure changes nothing."""
    with contextlib.suppress(Exception):
        write_new(private / "logs" / name, text.encode("utf-8", "replace"))


def load_script(path: Path, expected: str) -> types.ModuleType:
    """Execute the hashed bytes, not a re-read of the file."""
    data = read(path, "RECORD")
    if sha(data) != expected:
        raise Stop("RECORD", "generation script hash differs")
    module = types.ModuleType("diag_generate")
    module.__file__ = str(path)
    exec(compile(data, str(path), "exec"), module.__dict__)  # noqa: S102 - hashed, root-reviewed bytes
    return module


# -- official CLI as a managed child --------------------------------------------------------------


class ManagedRunner:
    def __init__(self, python: str, pythonpath: str) -> None:
        self.python = python
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")} | {
            "PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1", "LC_ALL": "C.UTF-8"}

    def probe(self) -> dict:
        done = subprocess.run([self.python, "-B", "-P", "-c", PROBE], env=self.env, capture_output=True, text=True, check=False)
        if done.returncode:
            raise Stop("SOURCE", "module probe failed")
        return parse(done.stdout.encode(), "SOURCE")

    def run_cli(self, argv, stdout: Path, stderr: Path) -> int:
        """Foreground child in its own process group. Normal exit sweeps the group's stragglers; the first signal reaps the whole
        group with later signals ignored (they stay ignored for the caller's cleanup; main restores them)."""
        old = os.umask(0o022)
        sigs = (signal.SIGINT, signal.SIGTERM)
        handlers = {s: signal.getsignal(s) for s in sigs}
        proc, interrupted = None, False

        def on_signal(signum, frame):  # only unwind: waiting on the child here would deadlock on Popen's own wait lock
            nonlocal interrupted
            interrupted = True
            for s in sigs:
                signal.signal(s, signal.SIG_IGN)
            raise KeyboardInterrupt

        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(os.open(stdout, flags, 0o600), "wb") as out, os.fdopen(os.open(stderr, flags, 0o600), "wb") as err:
                for s in sigs:  # ignored only while the child is being created, so it cannot be orphaned unreferenced
                    signal.signal(s, signal.SIG_IGN)
                proc = subprocess.Popen([self.python, "-B", "-P", "-m", "cb_eval.cli", *map(str, argv)], env=self.env, cwd=stdout.parent,
                                        stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True, preexec_fn=self.child_signals)  # noqa: PLW1509 - this dedicated launcher is single-threaded
                for s in sigs:
                    signal.signal(s, on_signal)
                try:
                    code = proc.wait()  # no timeout: the official evaluator owns its wall budget
                    self.sweep(proc)  # stragglers must not outlive the leader or write after the logs are hashed
                    return code
                except BaseException:  # a signal (later ones ignored) or any fault: reap the whole group before anything is hashed
                    interrupted = True
                    for s in sigs:
                        signal.signal(s, signal.SIG_IGN)
                    self.reap(proc)
                    raise
        finally:
            os.umask(old)
            if not interrupted:
                for s, handler in handlers.items():
                    signal.signal(s, handler)

    @staticmethod
    def child_signals() -> None:
        """The child must not inherit the parent's SIG_IGN (an ignored SIGTERM would defeat the reap)."""
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_DFL)

    @staticmethod
    def sweep(proc) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)

    @staticmethod
    def reap(proc) -> None:
        with shielded():
            for sig, grace in ((signal.SIGTERM, 30), (signal.SIGKILL, None)):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, sig)
                try:
                    proc.wait(grace)
                    break
                except subprocess.TimeoutExpired:
                    continue
            ManagedRunner.sweep(proc)


# -- preflight --------------------------------------------------------------------------------------


def check_runtime(plan: dict) -> None:
    ev = plan["evaluation"]
    if sys.version_info[:3] != tuple(ev["python_version"]) or sys.executable != ev["python"]:
        raise Stop("RUNTIME", "interpreter is not the pinned CPython")
    if not (sys.flags.dont_write_bytecode and sys.flags.safe_path):
        raise Stop("RUNTIME", "run with -B -P")


def check_record(args, plan, record_data: bytes, own_sha: str) -> dict:
    rec = parse(record_data, "RECORD")
    if not isinstance(rec, dict) or set(rec) != RECORD_KEYS or rec["format"] != RECORD_FORMAT:
        raise Stop("RECORD", "run record keys differ")
    want = {"plan_sha256": args.plan_sha256, "generation_script_sha256": sha(read(args.generation_script, "RECORD")),
            "evaluation_script_sha256": own_sha, "controller_secret_sha256": sha(read(args.controller_secret, "RECORD")),
            "served_replays_sha256": sha(read(args.served_replays, "RECORD")),
            "archive_sha256": {r: sha(read(plan["evaluation"]["references"][r]["archive"], "ARCHIVE")) for r in ROLES}, "public_out": str(Path(args.public_out).resolve()),
            "private_out": str(Path(args.private_out).absolute()), "repo": str(Path(args.repo).resolve())}
    if any(rec[k] != v for k, v in want.items()) or plan["generation_script"]["sha256"] != rec["generation_script_sha256"]:
        raise Stop("RECORD", "run record does not bind these inputs")
    return rec


def check_served(inventory: dict, rec: dict) -> list:
    """The 13-file public replay inventory: every listed file still has its listed sha256."""
    files = inventory["files"]
    if inventory["count"] != 13 or len(files) != 13 or len({f["path"] for f in files}) != 13:
        raise Stop("INPUT", "served inventory is not 13 distinct files")
    for f in files:
        if sha(read(f["path"], "INPUT")) != f["sha256"]:
            raise Stop("INPUT", "a served replay differs from the inventory")
    return [f["path"] for f in files]


def verify_generation(pub: Path, plan, rec, dg, canon, release, served_paths: list, receipt: dict) -> dict:
    """Root's generate wrapper exited 0; RESULTS.jsonl is exactly start + 120 declared-order days + COMPLETE terminal; all files/hashes equal."""
    try:
        return _verify_generation(pub, plan, rec, dg, canon, release, served_paths, receipt)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise Stop("INPUT", "generation evidence is malformed") from None


def _verify_generation(pub, plan, rec, dg, canon, release, served_paths, receipt) -> dict:
    raw_rows = read(pub / "RESULTS.jsonl")
    lines = raw_rows.split(b"\n")
    rows = [parse(line) for line in lines[:-1]]
    if lines[-1] != b"" or len(rows) != 122 or not all(isinstance(r, dict) for r in rows) or (pub / "OVERLAP-FAILURES.txt").exists():
        raise Stop("INPUT", "RESULTS.jsonl is not exactly 122 strict rows, or an overlap failure exists")
    start, days, term = rows[0], rows[1:-1], rows[-1]
    if not (type(receipt["exit_code"]) is int and receipt["exit_code"] == 0 and set(receipt) == RECEIPT_KEYS and receipt["format"] == RECEIPT_FORMAT
            and receipt["run_record_sha256"] == rec["run_record_sha256"] and receipt["plan_sha256"] == rec["plan_sha256"] and receipt["generation_script_sha256"] == rec["generation_script_sha256"]
            and receipt["results_jsonl_sha256"] == sha(raw_rows) and receipt["scenario_set_sha256"] == term["scenario_set_sha256"]
            and receipt["public_out"] == str(pub) and len(receipt["public_replays"]) == 13 and sorted(receipt["public_replays"]) == sorted(served_paths)):
        raise Stop("INPUT", "generation receipt does not show an exit-0 run of exactly these inputs")
    if not (start["kind"] == "start" and start["plan_sha256"] == rec["plan_sha256"] and start["script_sha256"] == rec["generation_script_sha256"]
            and start["controller_secret_sha256"] == rec["controller_secret_sha256"] and start["public_replays_supplied"] == len(served_paths)
            and term["kind"] == "terminal" and term["status"] == "COMPLETE" and term["accepted"] == 120 and term["observed_only"] is False
            and all(d["kind"] == "day" and d["status"] == "accepted" for d in days)
            and [(d["split"], d["family"], d["index"]) for d in days] == list(dg.declared_days(plan))):
        raise Stop("INPUT", "generation journal is not a complete 120-day run for this record")
    entries, files = {}, {"RESULTS.jsonl": None}
    for d in days:
        data = read(pub / d["file"])
        raw = parse(data)
        if not (sha(data) == d["file_sha256"] and canon.canonical_json(raw) + b"\n" == data and canon.canonical_hash(raw) == d["canonical_sha256"]
                and raw["id"] == d["id"]):
            raise Stop("INPUT", f"scenario file differs from its row: {d['id']}")
        entries[d["id"]] = d["canonical_sha256"]
        files[d["file"]] = None
    frozen, manifest = read(pub / "SCENARIO-HASHES.sha256"), read(pub / "MANIFEST.sha256")
    wanted = sorted(f"{d['file_sha256']}  {d['file']}" for d in days)
    if (frozen != release.set_text(entries).encode("ascii") or sha(frozen) != term["scenario_set_sha256"]
            or sorted(manifest.decode().splitlines()) != wanted or sha(manifest) != term["manifest_sha256"]
            or sha(read(pub / "REJECTIONS.tsv")) != term["rejections_tsv_sha256"]):
        raise Stop("INPUT", "roster/set/manifest hashes differ")
    files |= dict.fromkeys(("SCENARIO-HASHES.sha256", "MANIFEST.sha256", "REJECTIONS.tsv"))
    if {p.relative_to(pub).as_posix() for p in pub.rglob("*") if p.is_file() or p.is_symlink()} != set(files):
        raise Stop("INPUT", "unexpected or missing files in the public output")
    return {"entries": entries, "set_sha": sha(frozen), "rows": {d["id"]: d for d in days}, "term": term}


def private_contract(private: Path, secret: Path, repo: Path, pub: Path) -> None:
    """Private-path contract: the 0700 owner-only PARENT already holds the 0600 secret (made before the pre-draw commit);
    private_out is a NEW child of it, so every launcher artifact is exclusive. Nothing private lies in a repo/worktree or public output."""
    def clean(p: Path) -> bool:
        return not (p in (repo, pub) or repo in p.parents or pub in p.parents) and not any((q / ".git").exists() for q in (p, *p.parents))

    try:
        parent, sec = os.lstat(private.parent), os.lstat(secret)
    except OSError:
        raise Stop("OUTPUT_DIR", "private parent or secret missing") from None
    real = secret.resolve()
    if not (stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.getuid() and not parent.st_mode & 0o077
            and stat.S_ISREG(sec.st_mode) and sec.st_uid == os.getuid() and not sec.st_mode & 0o077
            and not os.path.lexists(private) and clean(private) and clean(real) and private not in real.parents):
        raise Stop("OUTPUT_DIR", "private contract violated (modes, ownership, newness or location)")


def hash_inputs(paths) -> dict:
    return {str(p): sha(read(p, "TAMPER")) for p in sorted(paths)}


def check_run(role, out: Path, gen: dict, plan: dict, rec: dict, known: dict) -> list:
    """Official evaluation for one reference is complete and bound to the frozen inputs; returns per-day result rows."""
    ev, ids = plan["evaluation"], sorted(gen["entries"])
    try:
        m_data, r_data = read(out / "manifest.json", "MANIFEST"), read(out / "results.json", "MANIFEST")
        m, results = parse(m_data, "MANIFEST"), parse(r_data, "MANIFEST")
        if m["infra_only"] or m["evaluator_disagreements"] or m["complete"] is not True or m["incomplete_reasons"] \
                or m["determinism_unchecked"] or m["publication_blockers"] != [] or m["determinism_strata_unsampled"]:
            raise Stop("INCOMPLETE", "official completeness fields")
        safety = m["run_safety"]
        if not (isinstance(safety, dict) and sorted(safety) == ids and isinstance(m["runs"], dict) and sorted(m["runs"]) == ids
                and isinstance(m["safe_completion"], dict) and m["safe_completion"].get("scenarios") == 120):
            raise Stop("SAFETY", "run-safety or raw-run inventory missing")
        policy = {"submission_wall_ms": ev["submission_wall_ms"], "determinism_sample": ev["determinism_sample"],
                  "workers": ev["workers"], "hidden": True, "controller_seed_secret_sha256": rec["controller_secret_sha256"]}
        ident, src = m["code_identities"], plan["frozen_source"]
        bound = (m["submission_sha256"] == ev["references"][role]["canonical_sha256"], m["image"] == ev["image_digest"] == m["image_digest"],
                 same(m["limits"], ev["limits"]), same(m["evaluation_policy"], policy), m["submission_wall_ms"] == ev["submission_wall_ms"],
                 m["generators"] == [src["generator"]], m["scenario_set_sha256"] == m["frozen_scenario_set_sha256"] == gen["set_sha"],
                 same(m["scenario_sha256"], gen["entries"]), sorted(m["scenarios"]) == ids, m["artifact_policy"]["hidden"] is True,
                 (ident["engine"]["source_sha256"], ident["validator"]["source_sha256"], ident["evaluator"]["source_sha256"])
                 == (src["engine_source_sha256"], src["validator_source_sha256"], src["evaluator_source_sha256"]),
                 len(m["determinism_sample"]) == ev["determinism_sample"] and set(m["determinism_sample"]) <= set(ids))
        if not all(bound):
            raise Stop("IDENTITY", f"binding checks {[i for i, ok in enumerate(bound) if not ok]}")
        arts = m["result_artifacts"]
        if arts["results.json"] != sha(r_data) or sorted(arts["results"]) != ids or not isinstance(results, list) or len(results) != 120:
            raise Stop("MANIFEST", "result artifact hashes or roster differ")
        if sorted(p.name for p in (out / "results").glob("*.json")) != [f"{i}.json" for i in ids]:
            raise Stop("MANIFEST", "per-day result files differ from roster")
        rows, by_id = [], dict(zip(ids, results))
        for sid, row in zip(ids, results):
            day = read(out / "results" / f"{sid}.json", "MANIFEST")
            if sha(day) != arts["results"][sid] or not same(parse(day, "MANIFEST"), row) or row["scenario_id"] != sid \
                    or row["scenario_sha256"] != gen["entries"][sid]:
                raise Stop("MANIFEST", f"per-day result differs: {sid}")
            if row["status"] == "EVAL_INFRA_ERROR":
                raise Stop("INCOMPLETE", "infrastructure error day")
            if not (isinstance(row["success"], bool) and row["status"] in known["status"] and set(row["failed_objectives"]) <= known["objectives"]
                    and set(row["flags"]) <= known["flags"]):
                raise Stop("MANIFEST", "value outside the known public vocabulary")
            rows.append({"scenario_id": sid, "success": row["success"], "status": row["status"],
                         "failed_objectives": sorted(row["failed_objectives"]), "flags": sorted(row["flags"])})
        q, roster, wall = known["qualify"], {s: {"split": d["split"], "family": d["family"]} for s, d in gen["rows"].items()}, set(m["wall_exhausted"])
        try:  # the reviewed qualifier's own checks: full run inventory, selected-result source, unique stratified sample, repeat coverage
            for sid in ids:
                q._day_safety(sid, safety[sid], m["runs"][sid])
                q._selected_source(sid, by_id[sid], safety[sid])
                if sid in wall and safety[sid]["safe_complete"]:
                    raise q.QualificationError("SAFETY", f"wall exhaustion has safe-completion credit: {sid}")
            q._determinism(role, m, roster, by_id, ev["determinism_sample"])
        except q.QualificationError as error:
            raise Stop("SAFETY", f"{error.code}: {error}") from None
        return [rows, sha(m_data), sha(r_data)]
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise Stop("MANIFEST", f"malformed evidence: {type(error).__name__}") from None


def public_summary(gen: dict, a: list, b: list) -> dict:
    cells: dict = {}
    for ra, rb in zip(a, b):
        row = gen["rows"][ra["scenario_id"]]
        c = cells.setdefault(f"{row['split']}:{row['family']}", {"days": 0, "ref_a_successes": 0, "ref_b_successes": 0, "both_fail": 0, "a_only": 0, "b_only": 0})
        c["days"] += 1
        c["ref_a_successes"] += ra["success"]
        c["ref_b_successes"] += rb["success"]
        c["both_fail"] += not (ra["success"] or rb["success"])
        c["a_only"] += ra["success"] and not rb["success"]
        c["b_only"] += rb["success"] and not ra["success"]
    return {"denominator": {"total": 120, "dev": 90, "hidden-shift": 30}, "cells": dict(sorted(cells.items())),
            "days": [{"scenario_id": x["scenario_id"], "ref_a": {k: x[k] for k in ("success", "status", "failed_objectives", "flags")},
                      "ref_b": {k: y[k] for k in ("success", "status", "failed_objectives", "flags")}} for x, y in zip(a, b)]}


# -- run --------------------------------------------------------------------------------------------


def run(args, runner=None, runtime=check_runtime, source=None) -> int:
    own = sha(read(Path(__file__).resolve(), "RECORD"))
    plan_data = read(args.plan, "PLAN")
    if sha(plan_data) != args.plan_sha256:
        raise Stop("PLAN", "plan sha256 differs")
    plan = parse(plan_data, "PLAN")
    runtime(plan)
    rec_data = read(args.run_record, "RECORD")
    if sha(rec_data) != args.run_record_sha256:
        raise Stop("RECORD", "run record sha256 differs")
    rec = check_record(args, plan, rec_data, own) | {"run_record_sha256": args.run_record_sha256}
    repo, pub, private = Path(rec["repo"]), Path(rec["public_out"]), Path(rec["private_out"])
    dg = load_script(Path(args.generation_script), rec["generation_script_sha256"])
    try:
        (source or dg.check_source)(repo, plan)
        dg.check_secret(Path(args.controller_secret), rec["controller_secret_sha256"])
    except dg.Refused as error:  # the generator's refusal type, mapped to a fixed code
        raise Stop("SOURCE", str(error)) from None
    served_paths = check_served(parse(read(args.served_replays)), rec)
    receipt = parse(read(args.generation_receipt))
    for name in ("cb-eval", "conveyorbench"):
        sys.path.insert(0, str(repo / "packages" / name / "src"))
    from conveyorbench import canon
    from cb_eval import qualify, release

    if not all(Path(m.__file__).resolve().is_relative_to(repo) for m in (canon, release, qualify)):
        raise Stop("SOURCE", "helper modules imported from outside the frozen checkout")
    gen = verify_generation(pub, plan, rec, dg, canon, release, served_paths, receipt)
    schema = parse(read(repo / "schemas/conveyorbench-0.1.schema.json"))["$defs"]
    props = schema["Result"]["properties"]
    known = {"status": set(schema["EpisodeStatus"]["enum"]), "flags": set(props["flags"]["items"]["enum"]),
             "objectives": set(props["failed_objectives"]["items"]["enum"]), "qualify": qualify}
    ev = plan["evaluation"]
    tars = {r: Path(ev["references"][r]["archive"]) for r in ROLES}
    inputs = [Path(args.plan), Path(args.run_record), Path(args.generation_script), Path(__file__).resolve(), Path(args.controller_secret),
              Path(args.served_replays), Path(args.generation_receipt), *map(Path, served_paths), *tars.values(), *(pub / f for f in [d["file"] for d in gen["rows"].values()]),
              *(pub / n for n in ("RESULTS.jsonl", "SCENARIO-HASHES.sha256", "MANIFEST.sha256", "REJECTIONS.tsv"))]
    baseline = hash_inputs(inputs)
    private_contract(private, Path(args.controller_secret), repo, pub)
    try:
        os.mkdir(private, 0o700)  # exclusive: only a directory THIS invocation created ever receives diagnostics
    except OSError:
        raise Stop("OUTPUT_DIR", "private output could not be created exclusively") from None
    (private / "logs").mkdir(mode=0o700)
    pythonpath = ":".join(str(repo / "packages" / n / "src") for n in ("conveyorbench", "cb-eval", "cb-harness", "cb-validator"))
    runner = runner or ManagedRunner(ev["python"], pythonpath)
    roles = {r: {"state": "NOT_RUN"} for r in ROLES}
    code, stopped, results = "COMPLETE", None, {}
    commitments = {k: rec[k] for k in sorted(RECORD_KEYS - {"format", "public_out", "private_out", "repo"})} | {
        "run_record_sha256": args.run_record_sha256, "generation_receipt_sha256": sha(read(args.generation_receipt)),
        "scenario_set_sha256": gen["set_sha"], "head": plan["frozen_source"]["head"]}
    current, detail, summary_rows = "preflight", None, None
    try:
        def check_sources():
            probe = runner.probe()
            if not all(Path(f).resolve().is_relative_to(repo) for f in probe["files"]) or \
                    {k: probe["ids"][k]["source_sha256"] for k in ("engine", "validator", "evaluator")} != \
                    {"engine": plan["frozen_source"]["engine_source_sha256"], "validator": plan["frozen_source"]["validator_source_sha256"],
                     "evaluator": plan["frozen_source"]["evaluator_source_sha256"]}:
                raise Stop("SOURCE", "CLI would import from outside the frozen checkout or with other hashes")

        check_sources()
        for role in ROLES:  # canonical identity of each frozen archive, via the official importer (umask 022 inside the 0700 dir)
            dest = private / f"imp-{role}"
            os.mkdir(dest, 0o700)
            exit_code = runner.run_cli(["import", tars[role], dest], private / f"{role}-import.stdout", private / f"{role}-import.stderr")
            if exit_code or parse(read(private / f"{role}-import.stdout"))["sha256"] != ev["references"][role]["canonical_sha256"]:
                raise Stop("ARCHIVE", f"import of {role}")
        for role in ROLES:
            current = role
            out = private / f"eval-{role}-r1"
            os.mkdir(out, 0o700)
            argv = ["run", "--submission", tars[role], "--scenarios", pub / "dev", pub / "hidden-shift", "--frozen-set", pub / "SCENARIO-HASHES.sha256",
                    "--secret-file", args.controller_secret, "--image", ev["image_digest"], "--limits", cjson(ev["limits"]).decode(),
                    "--workers", str(ev["workers"]), "--determinism-sample", str(ev["determinism_sample"]), "--out", out]
            summary, stderr = private / f"{role}-r1.summary.json", private / f"{role}-r1.stderr"
            roles[role] = {"state": "INCOMPLETE", "exit_code": None}
            try:
                roles[role]["exit_code"] = runner.run_cli(argv, summary, stderr)
            finally:  # after the child group is reaped (also on interrupt): bind whatever exists
                for key, path in (("manifest_sha256", out / "manifest.json"), ("results_sha256", out / "results.json"),
                                  ("summary_sha256", summary), ("stderr_sha256", stderr)):
                    if path.is_file():
                        roles[role][key] = sha(path.read_bytes())
            if roles[role]["exit_code"] != 0:
                raise Stop("EXIT", f"cli exit {roles[role]['exit_code']}")
            rows, _, _ = check_run(role, out, gen, plan, rec, known)
            if hash_inputs(inputs) != baseline:
                raise Stop("TAMPER", "a bound input changed during the run")
            check_sources()
            roles[role]["state"] = "COMPLETE"
            results[role] = rows
            write_new(private / f"ROLE-{role}.json", cjson({"role": role} | roles[role]) + b"\n")
        summary_rows = public_summary(gen, results["ref_a"], results["ref_b"])
    except Stop as error:
        code, stopped, detail = error.code, current, f"{current} {error.code} {error.detail}\n"
    except KeyboardInterrupt:
        code, stopped = "INTERRUPT", current
    except Exception:  # noqa: BLE001 - recorded privately, never printed
        code, stopped, detail = "EXCEPTION", current, traceback.format_exc()
    with shielded():  # finalization cannot be skipped by a second signal; every failure here is a fixed code
        complete = code == "COMPLETE" and summary_rows is not None
        if detail:
            diag(private, "stop.txt" if code != "EXCEPTION" else "exception.txt", detail)
        public = {"format": OUTPUT_FORMAT, "status": "COMPLETE" if complete else "INCOMPLETE", "code": code, "stopped_at": stopped,
                  "roles": roles, "commitments": commitments} | (summary_rows if complete else {})
        try:
            write_new(private / "PUBLIC-OUTPUT.json", json.dumps(public, sort_keys=True, indent=1).encode() + b"\n")
        except Exception:  # noqa: BLE001 - e.g. ENOSPC: nothing public exists, so the run is INCOMPLETE
            diag(private, "public-write.txt", traceback.format_exc())
            return emit("INCOMPLETE", "WRITE", stopped)
        return emit(public["status"], code, stopped)


ARG_NAMES = ("repo", "plan", "plan-sha256", "generation-script", "generation-receipt", "controller-secret", "served-replays", "public-out", "private-out",
             "run-record", "run-record-sha256")


def _parse(argv):
    parser = _Parser(add_help=False, allow_abbrev=False)  # no abbreviations; each flag exactly once; nothing is echoed
    for name in ARG_NAMES:
        parser.add_argument("--" + name, action=_Once, default=None)
    args = parser.parse_args(argv)
    if any(getattr(args, n.replace("-", "_")) is None for n in ARG_NAMES):
        raise _Usage
    return args


def main(argv=None, **hooks) -> int:
    """Fixed-output boundary: whatever happens, stdout is one fixed line and stderr is silent; details stay in private_out."""
    originals = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    args = None
    try:
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            args = _parse(argv)
        except _Usage:
            return emit("REFUSED", "ARGS")
        return run(args, **hooks)
    except Stop as error:
        return emit("REFUSED", error.code)  # nothing was created or run
    except KeyboardInterrupt:
        return emit("INCOMPLETE" if args and os.path.lexists(args.private_out) else "REFUSED", "INTERRUPT")
    except BaseException:  # noqa: BLE001 - any unexpected fault: incomplete, never retried, nothing printed
        return emit("INCOMPLETE" if args and os.path.lexists(args.private_out) else "REFUSED", "EXCEPTION")
    finally:
        for s, handler in originals.items():
            signal.signal(s, handler)


if __name__ == "__main__":
    sys.exit(main())
