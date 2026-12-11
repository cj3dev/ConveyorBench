"""Run the nine frozen qualification controllers once each (operator driver, SCRATCH ARTIFACT).

Launch only after root's reviewed preparation and binding, through agent-build-scope.sh.
Sequential; each role calls the existing cb_eval.evaluate with official defaults and two
workers. Never discovers, resumes, retries, overwrites or chooses among runs. Anything that
could carry a scenario ID, path, secret or free-form error goes to private files only; stdout
carries fixed role names, fixed codes and counts.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import stat
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

ORDER = ("noop", "naive", "safe_static", "ref_a", "ref_b", "trivial_random", "trivial_nearest",
         "trivial_all_stop", "trivial_recirculate")
SPLITS = {"hidden-id": 90, "hidden-shift": 30}
FAMILIES = ("NOMINAL", "SURGE", "DISRUPT")
POLICY = {"submission_wall_ms": 72_000_000, "determinism_sample": 24, "workers": 2, "hidden": True}
PROTOCOL_KEYS = {"format", "scope", "generator", "rules_version", "evaluation_sources", "image_tag", "image_digest",
                 "limits", "evaluation_policy", "controllers", "rejection_audit_driver_sha256", "gates"}
LEDGER_FORMAT = "fb-qualify-batch-ledger/0.1"
CODES = {"PROTOCOL", "BINDING", "CANDIDATE", "CONTROLS", "SOURCE", "OUTPUT", "SECRET", "TAMPER", "EXISTS",
         "INCOMPLETE", "INFRA", "DISAGREEMENT", "IDENTITY", "EXCEPTION", "INTERRUPT", "USAGE"}
HEX = re.compile(r"[0-9a-f]{64}")
FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
DRIVER = Path(__file__).resolve()


class Rejected(Exception):
    """A fixed public code plus private detail."""

    def __init__(self, code, detail=""):
        assert code in CODES
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def read_regular(path, code, limit=64 * 1024 * 1024):
    """Read one regular file without following a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        raise Rejected(code, f"cannot open {path}: {error.__class__.__name__}") from None
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Rejected(code, f"not a regular file: {path}")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Rejected(code, f"file too large: {path}")
    return data


def bound(path, expected, code):
    data = read_regular(path, code)
    if sha(data) != expected:
        raise Rejected(code, f"hash differs: {path}")
    return data


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _no_constants(token):
    raise ValueError("NaN/Infinity are not JSON")


def same(a, b):
    """Exact JSON identity like the consumer: true is not 1 and 1.0 is not 1 (Python == accepts both)."""
    try:
        return canonical(a) == canonical(b)
    except (TypeError, ValueError):
        return False


def parse_json(data, code):
    try:
        return json.loads(data, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except (ValueError, RecursionError):
        raise Rejected(code, "invalid JSON") from None


def hexed(value, code, what):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise Rejected(code, f"{what} is not a SHA-256")
    return value


def exact(obj, keys, code, what):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise Rejected(code, f"{what} keys differ")
    return obj


def within(path, parent):
    return Path(path).resolve() == Path(parent).resolve() or Path(parent).resolve() in Path(path).resolve().parents


# -- ledger -------------------------------------------------------------------------------------


class Ledger:
    """Exclusive, fsynced, append-only JSON-lines hash chain."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        self.prev, self.seq = "0" * 64, 0
        dirfd = os.open(Path(path).parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)

    def append(self, event, data):
        body = {"seq": self.seq, "prev": self.prev, "time_ms": time.time_ns() // 1_000_000,
                "event": event, "data": data}
        digest = sha(canonical(body))
        line = canonical(body | {"hash": digest}) + b"\n"
        view = memoryview(line)
        while view:
            view = view[os.write(self.fd, view):]
        os.fsync(self.fd)
        self.prev, self.seq = digest, self.seq + 1

    def close(self):
        os.close(self.fd)


def read_ledger(path):
    """Verify the chain and return its entries; raises ValueError on any break."""
    entries, prev = [], "0" * 64
    text = Path(path).read_bytes()
    if text and not text.endswith(b"\n"):
        raise ValueError("ledger ends mid-line")
    for number, line in enumerate(text.splitlines()):
        entry = json.loads(line)
        digest = entry.pop("hash")
        if entry["seq"] != number or entry["prev"] != prev or sha(canonical(entry)) != digest:
            raise ValueError(f"ledger chain broken at entry {number}")
        entries.append(entry)
        prev = digest
    return entries


# -- private capture ------------------------------------------------------------------------------


@contextlib.contextmanager
def captured(path):
    """Send fd 1/2 and sys.stdout/stderr (including child processes) to one new private file."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    stream = os.fdopen(os.dup(fd), "w", buffering=1)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    try:
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            yield
    finally:
        stream.flush()
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for descriptor in (*saved, fd):
            os.close(descriptor)
        stream.close()


def private_text(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(text)


def say(**fields):
    print(json.dumps(fields, sort_keys=True), flush=True)


# -- runtime (public repo packages, loaded lazily so tests can substitute) --------------------------


@dataclass(frozen=True)
class Runtime:
    evaluate: object
    import_submission: object
    parse_frozen_set: object
    canonical_hash: object
    identities: object  # () -> {"engine": sha, "validator": sha, "evaluator": sha, "rules_version": str}
    default_limits: dict


def load_runtime(repo):
    """Import engine, validator and evaluator from the explicit public repo only."""
    packages = Path(repo).resolve() / "packages"
    names = {"conveyorbench": "conveyorbench", "cb_validator": "cb-validator", "cb_eval": "cb-eval"}
    sources = {module: packages / folder / "src" for module, folder in names.items()}
    if any(not path.is_dir() for path in sources.values()):
        raise Rejected("SOURCE", "public repo package sources missing")
    ordered = [str(path) for path in sources.values()]
    sys.path[:0] = ordered
    # Child interpreters (the archive importer) must load the same sources.
    os.environ["PYTHONPATH"] = os.pathsep.join(ordered + [p for p in [os.environ.get("PYTHONPATH")] if p])
    import cb_eval  # noqa: F401
    import cb_validator  # noqa: F401
    import conveyorbench  # noqa: F401
    from cb_eval import evidence
    from cb_eval.evaluate import evaluate
    from cb_eval.importer import import_submission
    from cb_eval.release import parse_frozen_set
    from conveyorbench.canon import canonical_hash
    from conveyorbench.engine.engine import DEFAULT_LIMITS
    for name, module in list(sys.modules.items()):
        top = name.split(".")[0]
        file = getattr(module, "__file__", None)
        if top in sources and file and not within(file, sources[top]):
            raise Rejected("SOURCE", "a package module was imported from outside the public repo")

    def identities():
        ids = evidence.code_identities()
        return {"engine": ids["engine"]["source_sha256"], "validator": ids["validator"]["source_sha256"],
                "evaluator": ids["evaluator"]["source_sha256"], "rules_version": ids["rules_version"]}

    return Runtime(evaluate, import_submission, parse_frozen_set, canonical_hash, identities, dict(DEFAULT_LIMITS))


# -- preflight ------------------------------------------------------------------------------------


@dataclass
class Plan:
    protocol: dict
    protocol_sha: str
    binding: dict
    binding_sha: str
    controls_sha: str
    candidate: Path
    evaluations: Path
    scenario_paths: list
    frozen_path: Path
    frozen_sha: str
    commitment: str  # controller-seed.key commitment
    folders: dict
    imported: dict
    baseline: dict
    runtime: Runtime
    driver_sha: str
    ledger_path: Path


def check_protocol(data, runtime):
    p = exact(parse_json(data, "PROTOCOL"), PROTOCOL_KEYS, "PROTOCOL", "protocol")
    if p["format"] != "fb-qualify-protocol/0.1" or p["scope"] != "candidate-calibration":
        raise Rejected("PROTOCOL", "format or scope")
    exact(p["generator"], {"version", "engine_source_sha256", "source_tree"}, "PROTOCOL", "generator")
    if not isinstance(p["generator"]["version"], str) or not isinstance(p["generator"]["source_tree"], str):
        raise Rejected("PROTOCOL", "generator version and source tree must be strings")
    hexed(p["generator"]["engine_source_sha256"], "PROTOCOL", "generator engine source")
    hexed(p["rejection_audit_driver_sha256"], "PROTOCOL", "rejection audit driver")
    exact(p["evaluation_sources"], {"engine", "validator", "evaluator"}, "PROTOCOL", "sources")
    for value in p["evaluation_sources"].values():
        hexed(value, "PROTOCOL", "source")
    exact(p["controllers"], ORDER, "PROTOCOL", "controllers")
    for value in p["controllers"].values():
        hexed(value, "PROTOCOL", "controller")
    if len(set(p["controllers"].values())) != len(ORDER):
        raise Rejected("PROTOCOL", "controllers are not nine distinct archives")
    if (not isinstance(p["image_tag"], str) or not p["image_tag"]
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(p["image_digest"]))):
        raise Rejected("PROTOCOL", "image identity")
    if not same(p["limits"], runtime.default_limits):
        raise Rejected("PROTOCOL", "limits are not the standard limits")
    policy = p["evaluation_policy"]
    if not same(policy, POLICY):
        raise Rejected("PROTOCOL", "evaluation policy is not the frozen one")
    if not isinstance(p["rules_version"], str) or not p["rules_version"]:
        raise Rejected("PROTOCOL", "rules version")
    return p


def check_binding(data, protocol_sha, protocol):
    b = exact(parse_json(data, "BINDING"), {"format", "protocol_sha256", "candidate", "roster", "evaluations"},
              "BINDING", "binding")
    if b["format"] != "fb-qualify-binding/0.1" or b["protocol_sha256"] != protocol_sha:
        raise Rejected("BINDING", "format or protocol hash")
    files = {"scenario_set_sha256", "manifest_file_sha256",
             "key_commitments_file_sha256", "generator_file_sha256", "rejections_file_sha256"}
    exact(b["candidate"], files, "BINDING", "candidate")
    for value in b["candidate"].values():
        hexed(value, "BINDING", "candidate file")
    roster = b["roster"]
    if not isinstance(roster, list) or len(roster) != sum(SPLITS.values()):
        raise Rejected("BINDING", "roster is not the raw 120-day roster")
    cells = {}
    for row in roster:
        exact(row, {"id", "sha256", "split", "family", "hazmat"}, "BINDING", "roster row")
        hexed(row["sha256"], "BINDING", "roster hash")
        if (not isinstance(row["id"], str) or not SAFE_ID.fullmatch(row["id"]) or row["split"] not in SPLITS
                or row["family"] not in FAMILIES or type(row["hazmat"]) is not bool):
            raise Rejected("BINDING", "roster row invalid")
        cells[row["split"], row["family"]] = cells.get((row["split"], row["family"]), 0) + 1
    if len({r["id"] for r in roster}) != len(roster) or len({r["sha256"] for r in roster}) != len(roster):
        raise Rejected("BINDING", "duplicate roster day")
    if cells != {(s, f): n // 3 for s, n in SPLITS.items() for f in FAMILIES}:
        raise Rejected("BINDING", "roster family and split counts differ")
    folders = exact(b["evaluations"], ORDER, "BINDING", "evaluations")
    for name in folders.values():
        if not isinstance(name, str) or not FOLDER.fullmatch(name):
            raise Rejected("BINDING", "unsafe evaluation folder name")
    if len({name.lower() for name in folders.values()}) != len(ORDER):
        raise Rejected("BINDING", "duplicate evaluation folder name")
    return b


def check_candidate(candidate, binding, protocol, runtime):
    """Verify the files the evaluator will read; returns (scenario paths, frozen file sha, secret commitment)."""
    bound_files = binding["candidate"]
    roster = {row["id"]: row for row in binding["roster"]}
    hashes = bound(candidate / "SCENARIO-HASHES.sha256", bound_files["scenario_set_sha256"], "CANDIDATE")
    try:
        frozen = runtime.parse_frozen_set(hashes)
    except ValueError:
        raise Rejected("CANDIDATE", "frozen set unreadable") from None
    if dict(frozen.entries) != {sid: row["sha256"] for sid, row in roster.items()}:
        raise Rejected("CANDIDATE", "binding roster differs from SCENARIO-HASHES")
    generator = protocol["generator"]
    text = bound(candidate / "GENERATOR.txt", bound_files["generator_file_sha256"], "CANDIDATE")
    if text != f"{generator['version']}\nengine_source_sha256={generator['engine_source_sha256']}\n".encode():
        raise Rejected("CANDIDATE", "generator identity differs from protocol")
    bound(candidate / "REJECTIONS.tsv", bound_files["rejections_file_sha256"], "CANDIDATE")
    commits = bound(candidate / "KEY-COMMITMENTS.sha256", bound_files["key_commitments_file_sha256"], "CANDIDATE")
    found = {}
    for line in commits.decode("ascii", "replace").splitlines():
        digest, _, name = line.partition("  ")
        found[name] = hexed(digest, "CANDIDATE", "key commitment")
    if set(found) != {"generation.key", "controller-seed.key"} or commits.count(b"\n") != 2:
        raise Rejected("CANDIDATE", "key commitments differ")
    manifest = bound(candidate / "MANIFEST.sha256", bound_files["manifest_file_sha256"], "CANDIDATE")
    listed = {}
    for line in manifest.decode("ascii", "replace").splitlines():
        digest, _, rel = line.partition("  ")
        if rel in listed:
            raise Rejected("CANDIDATE", "duplicate manifest entry")
        listed[rel] = hexed(digest, "CANDIDATE", "manifest hash")
    expected = {f"{row['split']}/{sid}.json": sid for sid, row in roster.items()}
    if set(listed) != set(expected):
        raise Rejected("CANDIDATE", "manifest does not list exactly the roster files")
    present = set()
    for split in SPLITS:
        folder = candidate / split
        if folder.is_symlink() or not folder.is_dir():
            raise Rejected("CANDIDATE", "split folder missing")
        present |= {f"{split}/{p.name}" for p in folder.iterdir()}
    if present != set(expected):
        raise Rejected("CANDIDATE", "split folders hold missing or extra files")
    paths = []
    for rel, sid in sorted(expected.items(), key=lambda item: item[1]):
        data = read_regular(candidate / rel, "CANDIDATE")
        if sha(data) != listed[rel]:
            raise Rejected("CANDIDATE", f"scenario file changed: {rel}")
        raw = parse_json(data, "CANDIDATE")
        prov = raw.get("provenance", {}) if isinstance(raw, dict) else {}
        row = roster[sid]
        if (raw.get("id") != sid or runtime.canonical_hash(raw) != row["sha256"] or prov.get("split") != row["split"]
                or prov.get("family") != row["family"] or prov.get("generator") != generator["version"]):
            raise Rejected("CANDIDATE", f"scenario identity differs: {sid}")
        paths.append(candidate / rel)
    return paths, found["controller-seed.key"]


def read_secret(candidate, commitment):
    """Read the controller-seed key locally; never print it.

    Exactly one encoding: the file's bytes are the key, 16 to 64 of them, with no leading or trailing
    whitespace. HMAC-SHA256 replaces a key over 64 bytes by its SHA-256, which is the commitment this
    function compares against and which the release publishes; 64 hex characters plus a newline is
    already 65 bytes. Accepting "raw or stripped" let such a file through when its commitment was
    taken over the raw bytes.
    """
    data = read_regular(candidate / "keys" / "controller-seed.key", "SECRET", 4096)
    if data != data.strip():
        raise Rejected("SECRET", "controller seed key file starts or ends with whitespace")
    if not 16 <= len(data) <= 64:
        raise Rejected("SECRET", "controller seed key must be 16 to 64 bytes")
    if sha(data) != commitment:
        raise Rejected("SECRET", "controller seed key differs from its commitment")
    return data


def check_controls(controls, controls_sha, protocol):
    data = bound(controls / "CONTROLLERS.json", controls_sha, "CONTROLS")
    report = parse_json(data, "CONTROLS")
    if (not isinstance(report, dict) or report.get("format") != "fb-qualification-controls/0.1"
            or report.get("controllers") != protocol["controllers"]):
        raise Rejected("CONTROLS", "controller bundle differs from protocol")
    folder = controls / "tars"
    if folder.is_symlink() or not folder.is_dir():
        raise Rejected("CONTROLS", "tars folder missing")
    if {p.name for p in folder.iterdir()} != {f"{role}.tar" for role in ORDER}:
        raise Rejected("CONTROLS", "tar set is not exactly the nine roles")
    return {role: folder / f"{role}.tar" for role in ORDER}


def preflight(args, private, runtime_loader):
    driver_sha = sha(read_regular(DRIVER, "SOURCE"))
    if driver_sha != args.driver_sha256:
        raise Rejected("SOURCE", "driver file differs from its frozen hash")
    repo, candidate, controls = Path(args.repo), Path(args.candidate), Path(args.controls)
    outputs = {"evaluations": Path(args.evaluations), "ledger": Path(args.ledger), "runs": Path(args.runs_out)}
    for path in outputs.values():
        if os.path.lexists(path) or not path.parent.is_dir():
            raise Rejected("OUTPUT", "an output path exists or has no parent")
        if any(within(path, root) or within(root, path) for root in (repo, candidate, controls)):
            raise Rejected("OUTPUT", "output overlaps a source or input tree")
    # The private folder owns imports, logs, errors and progress/temp files: no output root may equal,
    # contain or sit inside it or each other (aliases resolved), so a ledger can never be an internal write.
    roots = [Path(p).resolve() for p in (*outputs.values(), private)]
    for index, first in enumerate(roots):
        for second in roots[index + 1:]:
            if first == second or first in second.parents or second in first.parents:
                raise Rejected("OUTPUT", "output roots collide or nest")
    if any(within(private, root) or within(root, private) for root in (repo, candidate, controls)):
        raise Rejected("OUTPUT", "private folder inside a source or input tree")
    runtime = runtime_loader(repo)
    protocol_sha = args.protocol_sha256
    protocol = check_protocol(bound(args.protocol, protocol_sha, "PROTOCOL"), runtime)
    binding_data = bound(args.binding, args.binding_sha256, "BINDING")
    binding = check_binding(binding_data, protocol_sha, protocol)
    baseline = runtime.identities()
    if baseline != {**protocol["evaluation_sources"], "rules_version": protocol["rules_version"]}:
        raise Rejected("SOURCE", "loaded sources or rules version differ from the protocol")
    paths, commitment = check_candidate(candidate, binding, protocol, runtime)
    read_secret(candidate, commitment)
    tars = check_controls(controls, args.controls_sha256, protocol)
    imported = {}
    for role in ORDER:  # every archive must import to its protocol hash before anything executes
        tar = tars[role]
        if sha(read_regular(tar, "CONTROLS")) != protocol["controllers"][role]:
            raise Rejected("CONTROLS", f"archive hash differs: {role}")
        done = runtime.import_submission(tar, private / "imports" / role)
        if done.sha256 != protocol["controllers"][role]:
            raise Rejected("CONTROLS", f"imported canonical hash differs: {role}")
        imported[role] = done
    return Plan(protocol, protocol_sha, binding, args.binding_sha256, args.controls_sha256, candidate,
                outputs["evaluations"], paths, candidate / "SCENARIO-HASHES.sha256",
                binding["candidate"]["scenario_set_sha256"], commitment, binding["evaluations"], imported,
                baseline, runtime, driver_sha, outputs["ledger"])


# -- execution ------------------------------------------------------------------------------------


def check_outputs(plan, role, out):
    """Classify one finished evaluation; returns (code or None, manifest sha, results sha, scenarios, successes)."""
    m_sha = r_sha = None
    try:
        m_data = read_regular(out / "manifest.json", "OUTPUT")
        r_data = read_regular(out / "results.json", "OUTPUT")
    except Rejected:
        return "OUTPUT", m_sha, r_sha, None, None
    m_sha, r_sha = sha(m_data), sha(r_data)
    try:
        m = json.loads(m_data)
        results = json.loads(r_data)
        n = len(plan.binding["roster"])
        protocol = plan.protocol
        policy = protocol["evaluation_policy"] | {"controller_seed_secret_sha256": plan.commitment}
        ids = {row["id"]: row["sha256"] for row in plan.binding["roster"]}
        if not isinstance(results, list) or len(results) != n or m["scenario_sha256"] != ids:
            return "IDENTITY", m_sha, r_sha, None, None
        if sorted(p.name for p in (out / "results").glob("*.json")) != sorted(f"{sid}.json" for sid in ids):
            return "OUTPUT", m_sha, r_sha, None, None
        if m["result_artifacts"]["results.json"] != r_sha or sorted(m["result_artifacts"]["results"]) != sorted(ids):
            return "OUTPUT", m_sha, r_sha, None, None
        if m["infra_only"]:
            return "INFRA", m_sha, r_sha, None, None
        if m["evaluator_disagreements"]:
            return "DISAGREEMENT", m_sha, r_sha, None, None
        if (m["complete"] is not True or m["incomplete_reasons"] or m["determinism_unchecked"]
                or m["publication_blockers"] != [] or m["determinism_strata_unsampled"]):
            return "INCOMPLETE", m_sha, r_sha, None, None
        identity = m["code_identities"]
        checks = (
            m["submission_sha256"] == protocol["controllers"][role],
            m["controller"] == plan.imported[role].manifest.get("name"),
            all(identity[k]["source_sha256"] == v for k, v in protocol["evaluation_sources"].items()),
            identity["rules_version"] == protocol["rules_version"],
            m["image"] == protocol["image_digest"] and m["image_digest"] == protocol["image_digest"],
            same(m["limits"], protocol["limits"]),
            same(m["evaluation_policy"], policy) and same(m["submission_wall_ms"], policy["submission_wall_ms"]),
            m["generators"] == [protocol["generator"]["version"]],
            m["scenario_set_sha256"] == plan.binding["candidate"]["scenario_set_sha256"]
            and m["frozen_scenario_set_sha256"] == plan.binding["candidate"]["scenario_set_sha256"],
            m["artifact_policy"]["hidden"] is True,
            sorted(m["scenarios"]) == sorted(ids),
        )
        if not all(checks):
            return "IDENTITY", m_sha, r_sha, None, None
        scenarios, successes = len(m["scenarios"]), m["successes"]
        if type(successes) is not int or not 0 <= successes <= scenarios:
            return "OUTPUT", m_sha, r_sha, None, None
        return None, m_sha, r_sha, scenarios, successes
    except (ValueError, KeyError, TypeError, AttributeError):
        return "OUTPUT", m_sha, r_sha, None, None


def verify_tree(plan, private, role, tag):
    """Reimport the ACTUAL extracted directory into a fresh destination (public importer: exact file set, no
    links, manifest, entrypoint and helpers); the canonical digest, file list and manifest must equal the
    committed archive's. Fresh copies stay under <private>/verify as evidence."""
    expected = plan.imported[role]
    dest = private / "verify" / f"{role}-{tag}"
    if os.path.lexists(dest):
        raise Rejected("TAMPER", "verification destination exists")
    try:
        fresh = plan.runtime.import_submission(expected.path, dest)
    except Exception as error:  # noqa: BLE001 - any importer rejection means the tree no longer matches
        raise Rejected("TAMPER", f"extracted tree no longer imports: {error.__class__.__name__}") from None
    if (fresh.sha256 != plan.protocol["controllers"][role] or tuple(fresh.files) != tuple(expected.files)
            or fresh.manifest != expected.manifest):
        raise Rejected("TAMPER", "extracted tree differs from the committed archive")


def _bind_partial(record, out):
    """Partial evidence is bound by hash even when the role halts."""
    for key, name in (("manifest_sha256", "manifest.json"), ("results_sha256", "results.json")):
        if record[key] is None and (out / name).is_file():
            record[key] = sha(read_regular(out / name, "OUTPUT"))


def run_role(plan, ledger, private, role):
    """Execute one registered role once. Returns (code or None, record, scenarios, successes)."""
    folder = plan.folders[role]
    out = plan.evaluations / folder
    record = {"folder": folder, "manifest_sha256": None, "results_sha256": None}
    ledger.append("role_started", {"role": role, "folder": folder, "submission_sha256": plan.protocol["controllers"][role],
                                   "sources": plan.baseline})
    code, scenarios, successes = "EXCEPTION", None, None
    try:
        if sha(read_regular(DRIVER, "TAMPER")) != plan.driver_sha:
            raise Rejected("TAMPER", "driver changed")
        for path, expected in ((plan.frozen_path, plan.frozen_sha),
                               (plan.imported[role].canonical_tar, plan.protocol["controllers"][role])):
            if sha(read_regular(path, "TAMPER")) != expected:
                raise Rejected("TAMPER", "bound input changed")
        if plan.runtime.identities() != plan.baseline:
            raise Rejected("SOURCE", "sources changed before the role")
        verify_tree(plan, private, role, "pre")
        secret = read_secret(plan.candidate, plan.commitment)
        try:
            out.mkdir(mode=0o700)
        except FileExistsError:
            raise Rejected("EXISTS", "evaluation folder already exists") from None
        with captured(private / "logs" / f"{role}.log"):
            plan.runtime.evaluate(
                plan.imported[role], plan.scenario_paths, out,
                controller_seed_secret=secret, image=plan.protocol["image_digest"],
                limits=plan.protocol["limits"], workers=plan.protocol["evaluation_policy"]["workers"],
                determinism_sample=plan.protocol["evaluation_policy"]["determinism_sample"], hidden=True,
                submission_wall_ms=plan.protocol["evaluation_policy"]["submission_wall_ms"], frozen_set=plan.frozen_path)
        code, record["manifest_sha256"], record["results_sha256"], scenarios, successes = check_outputs(plan, role, out)
        if plan.runtime.identities() != plan.baseline:
            code = "SOURCE"
        try:  # evidence is accepted only if the code that produced it is still exactly the committed archive
            verify_tree(plan, private, role, "post")
        except Rejected as error:
            code = error.code
            private_text(private / "logs" / f"{role}.error.txt", f"{error.code}: {error.detail}\n")
    except Rejected as error:
        code = error.code
        private_text(private / "logs" / f"{role}.error.txt", f"{error.code}: {error.detail}\n")
    except BaseException as error:  # recorded privately, never printed
        code = "EXCEPTION" if isinstance(error, Exception) else "INTERRUPT"
        private_text(private / "logs" / f"{role}.error.txt", traceback.format_exc())
        if code == "INTERRUPT":
            _bind_partial(record, out)
            _terminal(ledger, role, record, code, scenarios, successes)
            raise
    _bind_partial(record, out)
    _terminal(ledger, role, record, code, scenarios, successes)
    return code, record, scenarios, successes


def _terminal(ledger, role, record, code, scenarios, successes):
    ledger.append("role_terminal", {"role": role, **record, "outcome": "complete" if code is None else "halted",
                                    "code": code, "scenarios": scenarios, "successes": successes})


def write_runs(path, binding_sha, runs, final):
    body = {"format": "fb-qualify-runs/0.1" if final else "fb-qualify-runs-partial/0.1",
            "binding_sha256": binding_sha, "runs": runs}
    data = json.dumps(body, sort_keys=True, indent=1).encode() + b"\n"
    if final:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    else:  # the partial file is the driver's own progress note; it is never a consumer input
        temp = Path(str(path) + ".tmp")
        temp.write_bytes(data)
        os.replace(temp, path)
    return sha(data)


def execute(plan, private, runs_out):
    os.mkdir(plan.evaluations, 0o700)
    ledger = Ledger(plan.ledger_path)
    try:
        return _execute_registered(plan, private, runs_out, ledger)
    except BaseException as error: # account for the stop in the ledger, then let main contain it
        try:
            ledger.append("batch_halted", {"role": None, "roles_completed": None,
                                           "code": "EXCEPTION" if isinstance(error, Exception) else "INTERRUPT"})
        except (OSError, ValueError):
            pass
        raise
    finally:
        with contextlib.suppress(OSError):
            ledger.close()


def _execute_registered(plan, private, runs_out, ledger):
    ledger.append("batch_registered", {
        "format": LEDGER_FORMAT, "protocol_sha256": plan.protocol_sha, "binding_sha256": plan.binding_sha,
        "driver_sha256": plan.driver_sha, "controls_sha256": plan.controls_sha,
        "controller_hashes": plan.protocol["controllers"], "order": list(ORDER),
        "scenario_set_sha256": plan.binding["candidate"]["scenario_set_sha256"],
        "controller_seed_commitment": plan.commitment, "sources": plan.baseline,
        "image_tag": plan.protocol["image_tag"], "image_digest": plan.protocol["image_digest"],
        "limits": plan.protocol["limits"], "evaluation_policy": plan.protocol["evaluation_policy"]})
    for index, role in enumerate(ORDER):
        ledger.append("folder_registered", {"index": index, "role": role, "folder": plan.folders[role]})
    partial, done = {}, 0
    for role in ORDER:
        say(role=role, event="start")
        code, record, scenarios, successes = run_role(plan, ledger, private, role)
        partial[role] = record | {"outcome": "complete" if code is None else "halted"}
        write_runs(private / "runs.partial.json", plan.binding_sha, partial, final=False)
        if code is not None:
            ledger.append("batch_halted", {"role": role, "code": code, "roles_completed": done})
            say(role=role, event="halt", code=code, roles_completed=done)
            return 2
        done += 1
        say(role=role, event="done", roles_completed=done, scenarios=scenarios, successes=successes)
    runs_sha = write_runs(runs_out, plan.binding_sha, {r: {k: partial[r][k] for k in ("folder", "manifest_sha256", "results_sha256")}
                                                      for r in ORDER}, final=True)
    ledger.append("batch_complete", {"runs_sha256": runs_sha, "roles_completed": done})
    say(event="batch_complete", roles_completed=done)
    return 0


class UsageError(Exception):
    """Argument problem; the message is deliberately never kept because it can echo private values."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error("repeated")
        setattr(namespace, self.dest, values)


def parse(argv):
    parser = _Parser(description="Run the nine frozen qualification controllers once each.", allow_abbrev=False)
    for name in ("repo", "protocol", "protocol-sha256", "binding", "binding-sha256", "candidate", "controls",
                 "controls-sha256", "driver-sha256", "evaluations", "ledger", "private-dir", "runs-out"):
        parser.add_argument("--" + name, required=True, action=_Once)
    args = parser.parse_args(argv)
    for name in ("protocol_sha256", "binding_sha256", "controls_sha256", "driver_sha256"):
        if not HEX.fullmatch(getattr(args, name)):
            raise UsageError
    return args


def main(argv=None, runtime_loader=load_runtime):
    try:
        args = parse(argv)
    except UsageError:
        print("Batch rejected: USAGE. Run with --help.")
        return 2
    except SystemExit as stop:  # --help only; its text is static
        return stop.code if isinstance(stop.code, int) else 2
    private = Path(args.private_dir)
    private_owned = False
    status, label = 2, "rejected"
    try:
        os.umask(0o077)
        try:
            private.mkdir(mode=0o700)
            private_owned = True
            (private / "logs").mkdir(mode=0o700)
        except OSError:
            raise Rejected("OUTPUT", "private output unavailable") from None
        with captured(private / "logs" / "preflight.log"):
            plan = preflight(args, private, runtime_loader)
        return execute(plan, private, Path(args.runs_out))
    except Rejected as error:
        code, detail = error.code, f"{error.code}: {error.detail}\n"
    except Exception:  # noqa: BLE001
        code, detail = "EXCEPTION", traceback.format_exc()
    except BaseException:  # noqa: BLE001 - Ctrl-C / SystemExit inside the run: contain, keep evidence private
        code, detail, status, label = "INTERRUPT", traceback.format_exc(), 130, "interrupted"
    saved = False
    if private_owned:
        try:
            private_text(private / "PRIVATE-ERROR.txt", detail)
            saved = True
        except BaseException as error:  # noqa: BLE001 - failure to save diagnostics must never disclose them
            if not isinstance(error, Exception):
                code, status, label = "INTERRUPT", 130, "interrupted"
    note = "Details are private." if saved else "Diagnostic unavailable."
    print(f"Batch {label}: {code}. {note}")
    return status


if __name__ == "__main__":
    sys.exit(main())
