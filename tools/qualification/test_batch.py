"""Synthetic tests for run_batch.py. No engine, Docker, model, private data or real evaluation."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import run_batch as rb

PUBLIC = Path(__file__).resolve().parents[2]
LIMITS = {"reset_ms": 30000, "step_ms": 500, "episode_ms": 600000, "max_actions_per_tick": 10000, "memory_mb": 1024}
SOURCES = {"engine": "e" * 64, "validator": "f" * 64, "evaluator": "d" * 64, "rules_version": "rules-test"}
# No final newline: a key file holds exactly the key bytes (audit IN-03, run_batch.read_secret).
SECRET = b"SYNTHETIC-SEED-KEY-NOT-REAL-0123456789"
IMAGE = "sha256:" + "a" * 64
PRIVATE_ID = "priv-ZZZ-0001"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fake_canonical(raw):
    return sha(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode())


class FakeFrozen:
    def __init__(self, data):
        text = data.decode("ascii")
        self.entries = dict(line.split("  ") for line in text.splitlines())
        if "".join(f"{k}  {v}\n" for k, v in sorted(self.entries.items())) != text:
            raise ValueError("unsorted")


class World:
    """Everything the driver reads, built synthetically in tmp_path."""

    def __init__(self, tmp, mutate_binding=None, canonical=None, gates=None):
        tmp.mkdir(parents=True, exist_ok=True)
        self.canonical = canonical or fake_canonical
        self.gates = gates if gates is not None else {"x": 1}
        self.tmp = tmp
        self.repo = tmp / "repo"
        self.repo.mkdir()
        self.candidate = tmp / "candidate"
        self.controls = tmp / "controls"
        self.calls, self.imports, self.verifications, self.identities = [], [], [], dict(SOURCES)
        self.behaviour = {}  # role -> callable(world, role, out) overriding the default fake evaluation
        self.make_candidate()
        self.make_controls()
        self.protocol = {
            "format": "fb-qualify-protocol/0.1", "scope": "candidate-calibration",
            "generator": {"version": "gen/0.4", "engine_source_sha256": "c" * 64, "source_tree": "t" * 40},
            "rules_version": SOURCES["rules_version"],
            "evaluation_sources": {k: SOURCES[k] for k in ("engine", "validator", "evaluator")},
            "image_tag": "conveyorbench/controller-py312:synthetic", "image_digest": IMAGE, "limits": dict(LIMITS),
            "evaluation_policy": dict(rb.POLICY), "controllers": self.controller_hashes,
            "rejection_audit_driver_sha256": "9" * 64, "gates": self.gates}
        self.write_protocol_binding(mutate_binding)

    def make_candidate(self):
        c = self.candidate
        (c / "keys").mkdir(parents=True)
        (c / "keys/controller-seed.key").write_bytes(SECRET)
        self.roster, manifest, entries = [], [], {}
        for split, count in rb.SPLITS.items():
            (c / split).mkdir()
            for index in range(count):
                family = rb.FAMILIES[index % 3]
                sid = f"{split}-{index:03d}-{PRIVATE_ID if index == 0 else 'x'}"
                raw = {"id": sid, "provenance": {"split": split, "family": family, "generator": "gen/0.4"}}
                data = json.dumps(raw).encode()
                (c / split / f"{sid}.json").write_bytes(data)
                manifest.append(f"{sha(data)}  {split}/{sid}.json\n")
                entries[sid] = self.canonical(raw)
                self.roster.append({"id": sid, "sha256": entries[sid], "split": split, "family": family,
                                    "hazmat": index % 2 == 0})
        text = "".join(f"{sid}  {h}\n" for sid, h in sorted(entries.items()))
        files = {"SCENARIO-HASHES.sha256": text, "MANIFEST.sha256": "".join(sorted(manifest)),
                 "GENERATOR.txt": "gen/0.4\nengine_source_sha256=" + "c" * 64 + "\n",
                 "REJECTIONS.tsv": "split_family\taccepted\trejected\n" + "".join(
                     f"{s}:{f}\t{n // 3}\t0\n" for s, n in rb.SPLITS.items() for f in rb.FAMILIES),
                 "KEY-COMMITMENTS.sha256": f"{'b' * 64}  generation.key\n{sha(SECRET)}  controller-seed.key\n"}
        for name, body in files.items():
            (c / name).write_text(body)
        self.files = files

    def make_controls(self):
        (self.controls / "tars").mkdir(parents=True)
        self.controller_hashes = {}
        for role in rb.ORDER:
            data = f"synthetic-archive-{role}".encode()
            (self.controls / "tars" / f"{role}.tar").write_bytes(data)
            self.controller_hashes[role] = sha(data)
        report = json.dumps({"format": "fb-qualification-controls/0.1", "controllers": self.controller_hashes},
                            sort_keys=True).encode()
        (self.controls / "CONTROLLERS.json").write_bytes(report)
        self.controls_sha = sha(report)

    def write_protocol_binding(self, mutate=None):
        self.protocol_bytes = json.dumps(self.protocol, sort_keys=True).encode()
        (self.tmp / "protocol.json").write_bytes(self.protocol_bytes)
        self.protocol_sha = sha(self.protocol_bytes)
        binding = {
            "format": "fb-qualify-binding/0.1", "protocol_sha256": self.protocol_sha,
            "candidate": {"scenario_set_sha256": sha(self.files["SCENARIO-HASHES.sha256"].encode()),
                          "manifest_file_sha256": sha(self.files["MANIFEST.sha256"].encode()),
                          "key_commitments_file_sha256": sha(self.files["KEY-COMMITMENTS.sha256"].encode()),
                          "generator_file_sha256": sha(self.files["GENERATOR.txt"].encode()),
                          "rejections_file_sha256": sha(self.files["REJECTIONS.tsv"].encode())},
            "roster": self.roster, "evaluations": {role: f"eval-{role}" for role in rb.ORDER}}
        if mutate:
            mutate(binding)
        data = json.dumps(binding, sort_keys=True).encode()
        (self.tmp / "binding.json").write_bytes(data)
        self.binding_sha = sha(data)

    def argv(self, **override):
        values = {
            "repo": self.repo, "protocol": self.tmp / "protocol.json", "protocol-sha256": self.protocol_sha,
            "binding": self.tmp / "binding.json", "binding-sha256": self.binding_sha, "candidate": self.candidate,
            "controls": self.controls, "controls-sha256": self.controls_sha,
            "driver-sha256": sha(rb.DRIVER.read_bytes()), "evaluations": self.tmp / "out" / "evals",
            "ledger": self.tmp / "out" / "ledger.jsonl", "private-dir": self.tmp / "private",
            "runs-out": self.tmp / "out" / "runs.json"}
        (self.tmp / "out").mkdir(exist_ok=True)
        values.update({k.replace("_", "-"): v for k, v in override.items()})
        return [x for k, v in values.items() for x in (f"--{k}", str(v))]

    # -- fake runtime ------------------------------------------------------------------------------

    def runtime(self, repo):
        def import_submission(src, dest):
            src, dest = Path(src), Path(dest)
            if src.is_symlink():
                raise ValueError("symlink source")
            if src.is_dir():  # an extracted tree: exact file set, regular files only
                self.verifications.append(dest.name)
                if sorted(p.name for p in src.iterdir()) != ["name", "payload"] or any(
                        p.is_symlink() or not p.is_file() for p in src.iterdir()):
                    raise ValueError("tree rejected")
                data, name = (src / "payload").read_bytes(), (src / "name").read_text()
            else:
                self.imports.append(src.stem)
                data, name = src.read_bytes(), src.stem
            digest = sha(data)
            if self.imports_lie and not src.is_dir() and src.stem == self.imports_lie:
                digest = "0" * 64
            (dest / digest).mkdir(parents=True, exist_ok=True)
            (dest / digest / "payload").write_bytes(data)
            (dest / digest / "name").write_text(name)
            (dest / f"{digest}.tar").write_bytes(data)
            return SimpleNamespace(path=dest / digest, sha256=digest, manifest={"name": name},
                                   files=("name", "payload"), canonical_tar=dest / f"{digest}.tar")
        return rb.Runtime(self.evaluate, import_submission, FakeFrozen, self.canonical,
                          lambda: dict(self.identities), dict(LIMITS))

    imports_lie = None

    def evaluate(self, imported, paths, out, **kwargs):
        role = imported.manifest["name"]
        ledger = rb.read_ledger(self.tmp / "out" / "ledger.jsonl")
        self.calls.append({"role": role, "kwargs": kwargs, "paths": list(paths), "imports_done": len(self.imports),
                           "registered": sum(e["event"] == "folder_registered" for e in ledger),
                           "started": [e["data"]["role"] for e in ledger if e["event"] == "role_started"]})
        print("PRINTED-BY-EVALUATE", PRIVATE_ID)
        os.write(1, b"RAW-FD-WRITE " + PRIVATE_ID.encode() + b"\n")
        subprocess.run([sys.executable, "-c", f"import sys; print('CHILD-OUT {PRIVATE_ID}'); print('CHILD-ERR', file=sys.stderr)"], check=False)
        if role in self.behaviour:
            return self.behaviour[role](self, role, Path(out))
        return self.write_evaluation(role, Path(out))

    def write_evaluation(self, role, out, *, successes=3, **manifest_changes):
        for sub in ("results", "diagnostics"):
            (out / sub).mkdir(exist_ok=True)
        results = []
        hashes = {}
        for row in self.roster:
            result = {"id": row["id"], "success": False, "scenario_sha256": row["sha256"]}
            data = json.dumps(result, sort_keys=True, indent=1)
            (out / "results" / f"{row['id']}.json").write_text(data)
            hashes[row["id"]] = sha(data.encode())
            results.append(result)
        (out / "results.json").write_text(json.dumps(results, sort_keys=True))
        policy = self.protocol["evaluation_policy"] | {"controller_seed_secret_sha256": sha(SECRET)}
        manifest = {
            "controller": role, "submission_sha256": self.controller_hashes[role],
            "code_identities": {k: {"source_sha256": SOURCES[k]} for k in ("engine", "validator", "evaluator")}
            | {"rules_version": SOURCES["rules_version"]},
            "image": IMAGE, "image_digest": IMAGE, "limits": dict(LIMITS), "evaluation_policy": policy,
            "submission_wall_ms": policy["submission_wall_ms"], "generators": ["gen/0.4"],
            "scenario_sha256": {r["id"]: r["sha256"] for r in self.roster},
            "scenario_set_sha256": sha(self.files["SCENARIO-HASHES.sha256"].encode()),
            "frozen_scenario_set_sha256": sha(self.files["SCENARIO-HASHES.sha256"].encode()),
            "artifact_policy": {"hidden": True}, "scenarios": [r["id"] for r in self.roster],
            "complete": True, "incomplete_reasons": [], "determinism_unchecked": [], "publication_blockers": [],
            "determinism_strata_unsampled": [], "infra_only": [], "evaluator_disagreements": [],
            "wall_exhausted": [], "successes": successes,
            "result_artifacts": {"results.json": sha((out / "results.json").read_bytes()), "results": hashes}}
        manifest.update(manifest_changes)
        (out / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=1))
        return results


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def drive(world, capsys, **override):
    code = rb.main(world.argv(**override), runtime_loader=world.runtime)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def ledger_of(world):
    return rb.read_ledger(world.tmp / "out" / "ledger.jsonl")


def assert_nothing_started(world, expected_code):
    assert not (world.tmp / "out" / "ledger.jsonl").exists()
    assert not (world.tmp / "out" / "evals").exists()
    assert world.calls == []
    assert f"Batch rejected: {expected_code}." in (world.tmp / "last-output").read_text()


def reject(world, capsys, code, **override):
    status, output = drive(world, capsys, **override)
    (world.tmp / "last-output").write_text(output)
    assert status == 2
    assert_nothing_started(world, code)
    assert PRIVATE_ID not in output and str(world.tmp) not in output
    return output


# -- success path and evaluator contract -------------------------------------------------------------


def test_nine_roles_in_fixed_order_with_official_defaults(world, capsys):
    status, _ = drive(world, capsys)
    assert status == 0
    assert [c["role"] for c in world.calls] == list(rb.ORDER)
    for call in world.calls:
        kw = call["kwargs"]
        assert set(kw) == {"controller_seed_secret", "image", "limits", "workers", "determinism_sample", "hidden",
                           "submission_wall_ms", "frozen_set"}  # no scorer / episode_runner injected
        assert kw["image"] == IMAGE and kw["limits"] == LIMITS and kw["workers"] == 2
        assert kw["determinism_sample"] == 24 and kw["hidden"] is True and kw["submission_wall_ms"] == 72_000_000
        assert kw["controller_seed_secret"] == SECRET and kw["frozen_set"] == world.candidate / "SCENARIO-HASHES.sha256"
        assert len(call["paths"]) == 120
    runs = json.loads((world.tmp / "out" / "runs.json").read_text())
    assert set(runs) == {"format", "binding_sha256", "runs"} and runs["format"] == "fb-qualify-runs/0.1"
    assert runs["binding_sha256"] == world.binding_sha and set(runs["runs"]) == set(rb.ORDER)
    for role, record in runs["runs"].items():
        folder = world.tmp / "out" / "evals" / f"eval-{role}"
        assert set(record) == {"folder", "manifest_sha256", "results_sha256"} and record["folder"] == f"eval-{role}"
        assert record["manifest_sha256"] == sha((folder / "manifest.json").read_bytes())
        assert record["results_sha256"] == sha((folder / "results.json").read_bytes())
    assert oct((world.tmp / "out" / "evals").stat().st_mode & 0o777) == "0o700"


def test_ledger_registers_everything_before_first_execution(world, capsys):
    drive(world, capsys)
    entries = ledger_of(world)
    kinds = [e["event"] for e in entries]
    assert kinds[0] == "batch_registered" and kinds[1:10] == ["folder_registered"] * 9
    assert kinds[10:28] == ["role_started", "role_terminal"] * 9 and kinds[-1] == "batch_complete"
    head = entries[0]["data"]
    assert head["driver_sha256"] == sha(rb.DRIVER.read_bytes()) and head["controller_hashes"] == world.controller_hashes
    assert head["protocol_sha256"] == world.protocol_sha and head["binding_sha256"] == world.binding_sha
    assert head["controls_sha256"] == world.controls_sha and head["order"] == list(rb.ORDER)
    assert [e["data"]["folder"] for e in entries[1:10]] == [f"eval-{r}" for r in rb.ORDER]
    for call in world.calls:  # at the first and every later evaluation, all 9 were already registered and imported
        assert call["registered"] == 9 and call["imports_done"] == 9
    assert world.calls[0]["started"] == ["noop"]


def test_terminal_events_bind_exact_hashes_and_chain_detects_edits(world, capsys):
    drive(world, capsys)
    entries = ledger_of(world)
    for entry in (e for e in entries if e["event"] == "role_terminal"):
        folder = world.tmp / "out" / "evals" / entry["data"]["folder"]
        assert entry["data"]["manifest_sha256"] == sha((folder / "manifest.json").read_bytes())
        assert entry["data"]["results_sha256"] == sha((folder / "results.json").read_bytes())
        assert entry["data"]["outcome"] == "complete" and entry["data"]["code"] is None
    path = world.tmp / "out" / "ledger.jsonl"
    original = path.read_bytes()
    path.write_bytes(original.replace(b'"outcome":"complete"', b'"outcome":"complet3"', 1))
    with pytest.raises(ValueError):
        rb.read_ledger(path)
    path.write_bytes(b"".join(original.splitlines(True)[:3] + original.splitlines(True)[4:]))
    with pytest.raises(ValueError):
        rb.read_ledger(path)
    path.write_bytes(original[:-5])
    with pytest.raises(ValueError):
        rb.read_ledger(path)


def test_public_output_is_fixed_and_logs_are_private(world, capfd):
    status = rb.main(world.argv(), runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    shown = out + err
    assert status == 0
    assert PRIVATE_ID not in shown and "PRINTED-BY-EVALUATE" not in shown and "CHILD-" not in shown
    assert "RAW-FD-WRITE" not in shown and str(world.tmp) not in shown
    for line in out.splitlines():
        fields = json.loads(line)
        assert set(fields) <= {"role", "event", "code", "roles_completed", "scenarios", "successes"}
        assert fields.get("role", rb.ORDER[0]) in rb.ORDER
    log = (world.tmp / "private" / "logs" / "noop.log").read_text()
    for needle in ("PRINTED-BY-EVALUATE", "RAW-FD-WRITE", "CHILD-OUT", "CHILD-ERR"):
        assert needle in log
    assert oct((world.tmp / "private" / "logs" / "noop.log").stat().st_mode & 0o777) == "0o600"


# -- negative preflight checks -----------------------------------------------------------------------


def test_wrong_protocol_hash(world, capsys):
    reject(world, capsys, "PROTOCOL", protocol_sha256="1" * 64)


def test_wrong_binding_hash(world, capsys):
    reject(world, capsys, "BINDING", binding_sha256="1" * 64)


def test_wrong_controls_hash(world, capsys):
    reject(world, capsys, "CONTROLS", controls_sha256="1" * 64)


def test_wrong_driver_hash(world, capsys):
    reject(world, capsys, "SOURCE", driver_sha256="1" * 64)


def test_strict_json_identity_and_constants(tmp_path, capsys):
    for number, change in enumerate((lambda p: p["limits"].update(memory_mb=1024.0),
                                     lambda p: p["limits"].update(memory_mb=True),
                                     lambda p: p["evaluation_policy"].update(hidden=1),
                                     lambda p: p["evaluation_policy"].update(workers=2.0))):
        w = World(tmp_path / f"s{number}")
        change(w.protocol)
        w.write_protocol_binding()
        reject(w, capsys, "PROTOCOL")
    w = World(tmp_path / "nan")
    text = w.protocol_bytes.replace(b'"workers": 2', b'"workers": 2, "nan": NaN')
    (w.tmp / "protocol.json").write_bytes(text)
    reject_args = {"protocol_sha256": sha(text)}
    status, output = drive(w, capsys, **reject_args)
    assert status == 2 and w.calls == [] and "Batch rejected: PROTOCOL" in output
    w = World(tmp_path / "dup")
    text = w.protocol_bytes.replace(b'"scope": ', b'"scope": "candidate-calibration", "scope": ')
    (w.tmp / "protocol.json").write_bytes(text)
    status, output = drive(w, capsys, protocol_sha256=sha(text))
    assert status == 2 and w.calls == [] and "Batch rejected: PROTOCOL" in output


def test_manifest_float_or_bool_limits_are_not_identical(world, capsys):
    world.behaviour["noop"] = lambda w, role, out: w.write_evaluation(role, out, limits=dict(LIMITS, memory_mb=1024.0))
    status, _ = drive(world, capsys)
    assert status == 2 and halted(world)[0]["data"]["code"] == "IDENTITY"


def test_protocol_with_unknown_key_or_policy_drift_is_rejected(tmp_path, capsys):
    for change in (lambda p: p.update(extra=1), lambda p: p["evaluation_policy"].update(workers=4),
                   lambda p: p["limits"].update(step_ms=1), lambda p: p["controllers"].update(ref_b=p["controllers"]["ref_a"])):
        w = World(tmp_path / str(id(change)))
        (w.tmp).mkdir(exist_ok=True)
        change(w.protocol)
        w.write_protocol_binding()
        reject(w, capsys, "PROTOCOL")


@pytest.mark.parametrize("name", ["../escape", "a/b", ".hidden", "", "x" * 65, "-lead", "bad name", "eval-noop-twin"])
def test_unsafe_or_duplicate_folder_names(tmp_path, capsys, name):
    def mutate(b):
        b["evaluations"]["naive"] = name if name != "eval-noop-twin" else "EVAL-NOOP"
    w = World(tmp_path, mutate)
    reject(w, capsys, "BINDING")


def test_duplicate_folder_and_missing_role(tmp_path, capsys):
    w = World(tmp_path / "dup", lambda b: b["evaluations"].update(naive="eval-noop"))
    reject(w, capsys, "BINDING")
    w = World(tmp_path / "missing", lambda b: b["evaluations"].pop("ref_b"))
    reject(w, capsys, "BINDING")


def test_roster_must_be_the_raw_120(tmp_path, capsys):
    reject(World(tmp_path, lambda b: b["roster"].pop()), capsys, "BINDING")


def test_missing_changed_and_extra_tar(world, capsys):
    tar = world.controls / "tars" / "ref_a.tar"
    tar.chmod(0o600)
    original = tar.read_bytes()
    tar.write_bytes(original + b"x")
    reject(world, capsys, "CONTROLS")
    tar.write_bytes(original)
    tar.unlink()
    reject(world, capsys, "CONTROLS", private_dir=world.tmp / "private2")
    tar.write_bytes(original)
    (world.controls / "tars" / "extra.tar").write_bytes(b"x")
    reject(world, capsys, "CONTROLS", private_dir=world.tmp / "private3")


def test_symlinked_tar_is_rejected(world, capsys):
    tar = world.controls / "tars" / "ref_a.tar"
    data = tar.read_bytes()
    tar.unlink()
    real = world.tmp / "real.tar"
    real.write_bytes(data)
    tar.symlink_to(real)
    reject(world, capsys, "CONTROLS")


def test_every_import_must_match_before_anything_executes(world, capsys):
    world.imports_lie = "trivial_recirculate"  # the LAST role's archive imports to a different canonical hash
    reject(world, capsys, "CONTROLS")
    assert world.imports == list(rb.ORDER)  # all nine were attempted, none executed, no ledger, no output


def test_sources_must_match_protocol_before_ledger(world, capsys):
    world.identities["engine"] = "0" * 64
    reject(world, capsys, "SOURCE")


def test_candidate_scenario_tamper_and_extra_file(world, capsys):
    victim = next((world.candidate / "hidden-id").glob("*.json"))
    victim.write_text(victim.read_text() + " ")
    reject(world, capsys, "CANDIDATE")
    victim.write_text(victim.read_text().rstrip())
    (world.candidate / "hidden-id" / "extra.json").write_text("{}")
    reject(world, capsys, "CANDIDATE", private_dir=world.tmp / "p2")


def test_secret_key_must_match_its_commitment(world, capsys):
    (world.candidate / "keys/controller-seed.key").write_bytes(b"A-DIFFERENT-KEY-0123456789")
    out = reject(world, capsys, "SECRET")
    assert "DIFFERENT" not in out and SECRET.decode().strip() not in out


def _key_dir(tmp_path, data):
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "controller-seed.key").write_bytes(data)
    return tmp_path


@pytest.mark.parametrize("length", [16, 64])
def test_read_secret_accepts_exactly_the_committed_bytes(tmp_path, length):
    key = (b"0123456789abcdef" * 4)[:length]
    assert rb.read_secret(_key_dir(tmp_path, key), sha(key)) == key


@pytest.mark.parametrize("length", [65, 96])
def test_read_secret_refuses_a_key_longer_than_the_hmac_block(tmp_path, length):
    # Such a key would be replaced by its SHA-256, which is the commitment itself.
    key = (b"0123456789abcdef" * 8)[:length]
    with pytest.raises(rb.Rejected) as caught:
        rb.read_secret(_key_dir(tmp_path, key), sha(key))
    assert caught.value.code == "SECRET" and "16 to 64 bytes" in str(caught.value.detail)


@pytest.mark.parametrize("raw_commitment", [True, False])
def test_read_secret_refuses_a_trailing_newline_whichever_bytes_were_committed(tmp_path, raw_commitment):
    key = b"0123456789abcdef" * 4  # 64 hex-style characters; with the newline the file is 65 bytes
    data = key + b"\n"
    with pytest.raises(rb.Rejected) as caught:
        rb.read_secret(_key_dir(tmp_path, data), sha(data if raw_commitment else key))
    assert caught.value.code == "SECRET" and "whitespace" in str(caught.value.detail)


def test_read_secret_refuses_a_short_key(tmp_path):
    with pytest.raises(rb.Rejected) as caught:
        rb.read_secret(_key_dir(tmp_path, b"short-key-15-by"), sha(b"short-key-15-by"))
    assert caught.value.code == "SECRET"


@pytest.mark.parametrize("which", ["evaluations", "ledger", "runs_out", "private_dir"])
def test_existing_output_is_never_overwritten(world, capsys, which):
    target = world.tmp / "out" / "taken"
    (world.tmp / "out").mkdir(exist_ok=True)
    target.write_text("KEEP")
    status, _ = drive(world, capsys, **{which: target})
    assert status == 2 and target.read_text() == "KEEP" and world.calls == []
    assert not (world.tmp / "out" / "ledger.jsonl").exists() or which != "ledger"


def test_outputs_may_not_sit_inside_inputs(world, capsys):
    reject(world, capsys, "OUTPUT", ledger=world.candidate / "ledger.jsonl")


# -- execution-time behaviour --------------------------------------------------------------------------


def halted(world):
    return [e for e in ledger_of(world) if e["event"] == "batch_halted"]


def test_scored_controller_failure_incl_wall_budget_is_recorded_and_batch_continues(world, capsys):
    world.behaviour["naive"] = lambda w, role, out: w.write_evaluation(
        role, out, successes=0, wall_exhausted=[w.roster[0]["id"]], determinism_wall_limited=[w.roster[0]["id"]])
    status, output = drive(world, capsys)
    assert status == 0 and len(world.calls) == 9
    assert json.loads((world.tmp / "out" / "runs.json").read_text())["runs"]["naive"]["folder"] == "eval-naive"
    assert '"successes": 0' in output


@pytest.mark.parametrize("change,code", [
    ({"complete": False, "incomplete_reasons": ["determinism_unchecked"]}, "INCOMPLETE"),
    ({"publication_blockers": ["incomplete"]}, "INCOMPLETE"),
    ({"infra_only": ["x"]}, "INFRA"),
    ({"evaluator_disagreements": ["x"]}, "DISAGREEMENT"),
    ({"submission_sha256": "5" * 64}, "IDENTITY"),
    ({"image_digest": "sha256:" + "b" * 64}, "IDENTITY"),
    ({"limits": {"step_ms": 1}}, "IDENTITY"),
    ({"artifact_policy": {"hidden": False}}, "IDENTITY"),
])
def test_incomplete_or_mismatched_evaluation_halts_without_retry(world, capsys, change, code):
    world.behaviour["safe_static"] = lambda w, role, out: w.write_evaluation(role, out, **change)
    status, output = drive(world, capsys)
    assert status == 2
    assert [c["role"] for c in world.calls] == ["noop", "naive", "safe_static"]  # no retry, nothing after the halt
    assert not (world.tmp / "out" / "runs.json").exists()
    partial = json.loads((world.tmp / "private" / "runs.partial.json").read_text())
    assert partial["format"] == "fb-qualify-runs-partial/0.1" and partial["runs"]["safe_static"]["outcome"] == "halted"
    assert partial["format"] != "fb-qualify-runs/0.1"
    entries = ledger_of(world)
    terminal = [e for e in entries if e["event"] == "role_terminal"][-1]["data"]
    folder = world.tmp / "out" / "evals" / "eval-safe_static"
    assert terminal["outcome"] == "halted" and terminal["code"] == code
    assert terminal["manifest_sha256"] == sha((folder / "manifest.json").read_bytes())
    assert halted(world)[0]["data"] == {"role": "safe_static", "code": code, "roles_completed": 2}
    assert f'"code": "{code}"' in output and entries[-1]["event"] == "batch_halted"
    assert folder.is_dir()  # partial evidence retained


def test_missing_output_files_halt_and_are_retained(world, capsys):
    def partial(w, role, out):
        (out / "diagnostics").mkdir()
        (out / "diagnostics" / "note").write_text("kept")
    world.behaviour["naive"] = partial
    status, _ = drive(world, capsys)
    assert status == 2 and (world.tmp / "out/evals/eval-naive/diagnostics/note").read_text() == "kept"
    terminal = [e for e in ledger_of(world) if e["event"] == "role_terminal"][-1]["data"]
    assert terminal["code"] == "OUTPUT" and terminal["manifest_sha256"] is None


def test_exception_is_private_not_stdout(world, capfd):
    def boom(w, role, out):
        out.joinpath("partial.txt").write_text("kept")
        raise RuntimeError(f"failure naming {PRIVATE_ID} at /secret/path")
    world.behaviour["naive"] = boom
    status = rb.main(world.argv(), runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    shown = out + err
    assert status == 2 and PRIVATE_ID not in shown and "/secret/path" not in shown and "Traceback" not in shown
    private = (world.tmp / "private" / "logs" / "naive.error.txt").read_text()
    assert "RuntimeError" in private and PRIVATE_ID in private
    assert [c["role"] for c in world.calls] == ["noop", "naive"]
    assert (world.tmp / "out/evals/eval-naive/partial.txt").read_text() == "kept"
    assert halted(world)[0]["data"]["code"] == "EXCEPTION"


def test_source_change_during_a_role_halts(world, capsys):
    def change(w, role, out):
        w.write_evaluation(role, out)
        w.identities["validator"] = "0" * 64
    world.behaviour["naive"] = change
    status, _ = drive(world, capsys)
    assert status == 2 and [c["role"] for c in world.calls] == ["noop", "naive"]
    assert halted(world)[0]["data"] == {"role": "naive", "code": "SOURCE", "roles_completed": 1}
    assert not (world.tmp / "out" / "runs.json").exists()


def test_existing_role_folder_is_not_overwritten(world, capsys):
    def plant(w, role, out):
        planted = out.parent / "eval-safe_static"
        planted.mkdir()
        (planted / "keep.txt").write_text("KEEP")
        return w.write_evaluation(role, out)
    world.behaviour["naive"] = plant
    status, _ = drive(world, capsys)
    assert status == 2 and [c["role"] for c in world.calls] == ["noop", "naive"]
    assert (world.tmp / "out/evals/eval-safe_static/keep.txt").read_text() == "KEEP"
    assert halted(world)[0]["data"]["code"] == "EXISTS"


@pytest.mark.parametrize("tamper,code", [
    (lambda w: (w.candidate / "keys/controller-seed.key").write_bytes(b"CHANGED-KEY-0123456789-ABCDEF"), "SECRET"),
    (lambda w: (w.candidate / "SCENARIO-HASHES.sha256").write_text("changed\n"), "TAMPER"),
    (lambda w: (w.controls.parent / "private/imports/naive").joinpath(w.controller_hashes["naive"] + ".tar").write_bytes(b"x"), "TAMPER"),
])
def test_bound_input_changed_between_preflight_and_role_halts_before_evaluate(world, capsys, tamper, code):
    def change(w, role, out):
        tamper(w)
        return w.write_evaluation(role, out)
    world.behaviour["noop"] = change
    status, output = drive(world, capsys)
    assert status == 2 and [c["role"] for c in world.calls] == ["noop"]
    assert halted(world)[0]["data"] == {"role": "naive", "code": code, "roles_completed": 1}
    assert "CHANGED-KEY" not in output
    assert not (world.tmp / "out/evals/eval-naive").exists()


# -- R1: extracted-tree identity -----------------------------------------------------------------------------


def tree_of(world, role):
    return world.tmp / "private/imports" / role / world.controller_hashes[role]


def mutate_tree(tree, kind):
    if kind == "payload":
        (tree / "payload").write_bytes(b"changed")
    elif kind == "name":
        (tree / "name").write_text("renamed")  # same digest, different manifest
    elif kind == "add_file":
        (tree / "extra.py").write_text("x")
    elif kind == "delete_payload":
        (tree / "payload").unlink()
    elif kind == "symlink_payload":
        outside = tree.parent / "outside"
        outside.write_bytes((tree / "payload").read_bytes())
        (tree / "payload").unlink()
        (tree / "payload").symlink_to(outside)


TREE_KINDS = ["payload", "name", "add_file", "delete_payload", "symlink_payload"]


@pytest.mark.parametrize("kind", TREE_KINDS)
def test_changed_tree_halts_before_the_next_role_executes(world, capsys, kind):
    world.behaviour["noop"] = lambda w, role, out: (mutate_tree(tree_of(w, "naive"), kind),
                                                    w.write_evaluation(role, out))[1]
    status, output = drive(world, capsys)
    assert status == 2 and [c["role"] for c in world.calls] == ["noop"]  # naive never executed
    assert halted(world)[0]["data"] == {"role": "naive", "code": "TAMPER", "roles_completed": 1}
    assert not (world.tmp / "out/evals/eval-naive").exists() and not (world.tmp / "out/runs.json").exists()
    assert "noop-pre" in world.verifications and "noop-post" in world.verifications
    assert (world.tmp / "private/verify/noop-pre").is_dir()  # fresh verification destinations are kept
    assert PRIVATE_ID not in output and str(world.tmp) not in output


@pytest.mark.parametrize("kind", TREE_KINDS)
def test_tree_changed_during_a_role_never_yields_accepted_evidence(world, capsys, kind):
    world.behaviour["noop"] = lambda w, role, out: (mutate_tree(tree_of(w, "noop"), kind),
                                                    w.write_evaluation(role, out))[1]
    status, _ = drive(world, capsys)
    assert status == 2 and [c["role"] for c in world.calls] == ["noop"]
    terminal = [e for e in ledger_of(world) if e["event"] == "role_terminal"][-1]["data"]
    folder = world.tmp / "out/evals/eval-noop"
    assert terminal["outcome"] == "halted" and terminal["code"] == "TAMPER"
    assert terminal["manifest_sha256"] == sha((folder / "manifest.json").read_bytes())  # evidence retained, bound
    partial = json.loads((world.tmp / "private/runs.partial.json").read_text())
    assert partial["runs"]["noop"]["outcome"] == "halted" and not (world.tmp / "out/runs.json").exists()


def test_unchanged_trees_are_verified_twice_per_role(world, capsys):
    status, _ = drive(world, capsys)
    assert status == 0
    assert sorted(world.verifications) == sorted(f"{r}-{t}" for r in rb.ORDER for t in ("pre", "post"))


@pytest.mark.skipif(not PUBLIC.is_dir(), reason="public checkout absent")
@pytest.mark.parametrize("mutation", ["none", "helper", "entrypoint", "manifest", "add_file", "delete_helper",
                                      "symlink_helper"])
def test_real_importer_detects_every_extracted_tree_change(tmp_path, mutation):
    done = subprocess.run([sys.executable, "-I", str(Path(__file__).parent / "real_tree_check.py"), str(PUBLIC),
                           str(tmp_path), mutation], capture_output=True, text=True, check=False, cwd=tmp_path,
                          env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"})
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout)["code"] == (None if mutation == "none" else "TAMPER")


# -- R1: output namespace ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [
    "ledger-partial", "ledger-partial-tmp", "ledger-in-private", "evaluations-in-private", "runs-in-private",
    "runs-in-evaluations", "ledger-in-evaluations", "ledger-is-evaluations", "runs-is-ledger", "private-in-evaluations",
    "alias-of-private", "private-in-ledger-alias"])
def test_output_roots_may_not_nest_or_collide(world, capsys, name):
    out, private = world.tmp / "out", world.tmp / "private"
    out.mkdir(exist_ok=True)
    (out / "alias").symlink_to(world.tmp, target_is_directory=True)  # alias of the tmp root that holds private/
    override = {
        "ledger-partial": {"ledger": private / "runs.partial.json"},
        "ledger-partial-tmp": {"ledger": private / "runs.partial.json.tmp"},
        "ledger-in-private": {"ledger": private / "logs" / "x.jsonl"},
        "evaluations-in-private": {"evaluations": private / "evals"},
        "runs-in-private": {"runs_out": private / "runs.json"},
        "runs-in-evaluations": {"runs_out": out / "evals" / "runs.json"},
        "ledger-in-evaluations": {"ledger": out / "evals" / "ledger.jsonl"},
        "ledger-is-evaluations": {"ledger": out / "evals"},
        "runs-is-ledger": {"runs_out": out / "ledger.jsonl"},
        "private-in-evaluations": {"private_dir": out / "evals" / "p"},
        "alias-of-private": {"ledger": out / "alias" / "private" / "runs.partial.json"},
        "private-in-ledger-alias": {"private_dir": out / "ledger.jsonl" / "p"},
    }[name]
    status, output = drive(world, capsys, **override)
    assert status == 2 and "Batch rejected: OUTPUT" in output and world.calls == []
    assert not (out / "ledger.jsonl").exists() and not (out / "evals").exists()
    assert str(world.tmp) not in output
    for path in override.values():
        assert not path.exists() or path == private or path.is_dir()


def test_default_sibling_layout_still_works(world, capsys):
    status, _ = drive(world, capsys)
    assert status == 0 and (world.tmp / "private/runs.partial.json").is_file()


# -- R1: CLI and interrupt boundary ---------------------------------------------------------------------------

MARKER = "/synthetic-private/SENSITIVE-ID-REVIEW-ONLY"


@pytest.mark.parametrize("bad", [
    ["--misspelled-private-dir", MARKER],
    ["--ledg", MARKER],  # no abbreviations
    ["--ledger", MARKER],  # repeated flag
    ["--protocol-sha256", MARKER],  # repeated flag with a private-looking value
    ["positional-" + MARKER],
])
def test_usage_errors_never_echo_values(world, capfd, bad):
    status = rb.main([*world.argv(), *bad], runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    assert status == 2 and (out + err).strip() == "Batch rejected: USAGE. Run with --help."
    assert not (world.tmp / "private").exists() and world.calls == []


def test_invalid_hash_and_missing_flag_never_echo(world, capfd):
    status = rb.main(world.argv(protocol_sha256=MARKER), runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    assert status == 2 and MARKER not in out + err and "USAGE" in out
    argv = world.argv()
    status = rb.main(argv[:argv.index("--repo")] + argv[argv.index("--repo") + 2:], runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    assert status == 2 and "USAGE" in out and str(world.tmp) not in out + err


def test_help_is_static_and_exits_cleanly(capfd):
    assert rb.main(["--help"]) == 0
    out, err = capfd.readouterr()
    assert "usage" in out.lower() and "Traceback" not in out + err


def test_interrupt_in_a_role_is_contained_and_private(world, capfd):
    def interrupt(w, role, out):
        raise KeyboardInterrupt("SYNTHETIC-PRIVATE-INTERRUPT-DETAIL " + PRIVATE_ID)
    world.behaviour["naive"] = interrupt
    status = rb.main(world.argv(), runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    assert status == 130 and "Traceback" not in out + err and "SYNTHETIC-PRIVATE" not in out + err
    assert PRIVATE_ID not in out + err and str(world.tmp) not in out + err
    assert "Batch interrupted: INTERRUPT. Details are private." in out
    assert "SYNTHETIC-PRIVATE-INTERRUPT-DETAIL" in (world.tmp / "private/logs/naive.error.txt").read_text()
    assert "KeyboardInterrupt" in (world.tmp / "private/PRIVATE-ERROR.txt").read_text()
    entries = ledger_of(world)
    assert [e["event"] for e in entries[-2:]] == ["role_terminal", "batch_halted"]
    assert entries[-2]["data"]["code"] == "INTERRUPT" and not (world.tmp / "out/runs.json").exists()
    again = rb.main(world.argv(), runtime_loader=world.runtime)  # no resume, no overwrite
    capfd.readouterr()
    assert again == 2 and len([c for c in world.calls if c["role"] == "noop"]) == 1


def test_system_exit_inside_a_role_is_contained(world, capfd):
    def leave(w, role, out):
        raise SystemExit("SYNTHETIC-EXIT-DETAIL")
    world.behaviour["noop"] = leave
    status = rb.main(world.argv(), runtime_loader=world.runtime)
    out, err = capfd.readouterr()
    assert status == 130 and "SYNTHETIC-EXIT" not in out + err and "Traceback" not in out + err
    assert [c["role"] for c in world.calls] == ["noop"]


def test_interrupt_during_preflight_is_contained(world, capfd):
    def loader(repo):
        raise KeyboardInterrupt("SYNTHETIC-PREFLIGHT-DETAIL")
    status = rb.main(world.argv(), runtime_loader=loader)
    out, err = capfd.readouterr()
    assert status == 130 and "SYNTHETIC-PREFLIGHT" not in out + err and "Traceback" not in out + err
    assert "SYNTHETIC-PREFLIGHT-DETAIL" in (world.tmp / "private/PRIVATE-ERROR.txt").read_text()
    assert not (world.tmp / "out/ledger.jsonl").exists()


def test_interrupt_across_a_real_process_boundary(tmp_path):
    script = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, %r)\n"
              "from pathlib import Path\nimport test_batch as t\nw = t.World(Path(sys.argv[1]))\n"
              "def boom(imported, paths, out, **kw):\n    raise KeyboardInterrupt('SYNTHETIC-PRIVATE-INTERRUPT-DETAIL')\n"
              "w.evaluate = boom\nraise SystemExit(t.rb.main(w.argv(), runtime_loader=w.runtime))\n"
              ).replace("%r", repr(str(Path(__file__).parent)))
    done = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, check=False)
    assert done.returncode == 130, done.stderr[-1500:]
    assert "Traceback" not in done.stderr + done.stdout and "SYNTHETIC-PRIVATE" not in done.stderr + done.stdout
    assert not (tmp_path / "out/runs.json").exists()
    assert rb.read_ledger(tmp_path / "out/ledger.jsonl")[-1]["event"] == "batch_halted"


# -- R1: ABI shared with the real consumer -------------------------------------------------------------------

CONSUMER = PUBLIC / "packages/cb-eval/src/cb_eval/qualify.py"
# Independent R3: FIT at cebc968 (39bbbdbf6197573b9057207615e5ada6c0ce4a3fcb0a28f58fa2d37b58cdda73, as fb_eval/qualify.py).
# 2026-11-22: the file below is that reviewed file with the FactoryBench -> ConveyorBench rename applied and nothing
# else (checked by applying the rename to the reviewed bytes and comparing). No logic changed, so no new review.
# 2026-11-23: one further change, reviewed in the second hardening round (GPT Daybreak Blue and Mythos 5.2):
# load_run reads manifest and results once and checks their recorded hashes on those bytes.
CONSUMER_SHA256 = "f98251f6150610fc04ace1913236c73fa8adf2f8b64f3e375329c7c1bb10671e"


def consumer_run(*args):
    done = subprocess.run([sys.executable, "-I", str(Path(__file__).parent / "consumer_abi_check.py"), *map(str, args)],
                          capture_output=True, text=True, check=False, cwd=args[-1] if Path(str(args[-1])).is_dir() else None,
                          env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"})
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def real_canonical():
    import importlib.util
    spec = importlib.util.spec_from_file_location("canon_standalone", PUBLIC / "packages/conveyorbench/src/conveyorbench/canon.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.canonical_hash


@pytest.fixture
def shared(tmp_path):
    if not (PUBLIC.is_dir() and CONSUMER.is_file()):
        pytest.skip("public checkout or scratch consumer absent")
    assert sha(CONSUMER.read_bytes()) == CONSUMER_SHA256, "consumer source changed: re-review and re-pin"
    gates = consumer_run("gates", PUBLIC, CONSUMER)
    return World(tmp_path, canonical=real_canonical(), gates=gates)


def consumer_verdict(w):
    return consumer_run("check", PUBLIC, CONSUMER, w.tmp, w.protocol_sha, w.binding_sha, w.candidate)


def test_one_synthetic_protocol_and_binding_accepted_by_consumer_and_batch(shared, capsys):
    w = shared
    verdict = consumer_verdict(w)
    assert verdict == {"ok": True, "days": 120}, verdict
    runtime = w.runtime(w.repo)
    rb.check_protocol(w.protocol_bytes, runtime)
    rb.check_binding((w.tmp / "binding.json").read_bytes(), w.protocol_sha, w.protocol)
    assert set(w.protocol) >= {"image_tag", "image_digest"} and "image" not in w.protocol
    assert "scenario_hashes_file_sha256" not in json.loads((w.tmp / "binding.json").read_text())["candidate"]
    status, _ = drive(w, capsys)  # the full driver also accepts and finishes on the very same files
    assert status == 0 and len(w.calls) == 9


@pytest.mark.parametrize("variant", ["old_image_key", "extra_scenario_hashes_file"])
def test_old_shapes_are_rejected_by_both_sides(shared, variant):
    w = shared
    if variant == "old_image_key":
        w.protocol["image"] = w.protocol.pop("image_tag")
        w.write_protocol_binding()
        expect = "PROTOCOL"
    else:
        def add(b):
            b["candidate"]["scenario_hashes_file_sha256"] = b["candidate"]["scenario_set_sha256"]
        w.write_protocol_binding(add)
        expect = "BINDING"
    verdict = consumer_verdict(w)
    assert verdict["ok"] is False and verdict["code"] == expect
    with pytest.raises(rb.Rejected) as rejected:
        rb.check_protocol(w.protocol_bytes, w.runtime(w.repo))
        rb.check_binding((w.tmp / "binding.json").read_bytes(), w.protocol_sha, w.protocol)
    assert rejected.value.code == expect


def test_consumer_alone_owns_gate_content(shared):
    """The batch driver only requires the key; a wrong gates object is the consumer's rejection (documented limit)."""
    w = shared
    w.protocol["gates"] = {"x": 1}
    w.write_protocol_binding()
    assert consumer_verdict(w)["code"] == "PROTOCOL"
    rb.check_protocol(w.protocol_bytes, w.runtime(w.repo))


# -- real packages: load_runtime pins sources and the archive importer accepts canonical tars ----------------


@pytest.mark.skipif(not PUBLIC.is_dir(), reason="public checkout absent")
def test_real_runtime_loads_only_from_explicit_repo(tmp_path):
    code = f"""
import sys, json
sys.dont_write_bytecode = True
sys.path.insert(0, {str(Path(__file__).parent)!r})
import run_batch as rb
rt = rb.load_runtime({str(PUBLIC)!r})
ids = rt.identities()
assert set(ids) == {{'engine','validator','evaluator','rules_version'}}
assert all(len(ids[k]) == 64 for k in ('engine','validator','evaluator'))
import conveyorbench, cb_eval, cb_validator
for m in (conveyorbench, cb_eval, cb_validator):
    assert rb.within(m.__file__, {str(PUBLIC / 'packages')!r}), m.__file__
assert rt.default_limits['step_ms'] == 500 and rt.default_limits['memory_mb'] == 1024
sub = {str(PUBLIC / 'packages/cb-eval/src/cb_eval/knownbad/trivial_all_stop')!r}
first = rt.import_submission(sub, {str(tmp_path / 'i1')!r})
second = rt.import_submission(first.canonical_tar, {str(tmp_path / 'i2')!r})
assert first.sha256 == second.sha256
print('REAL-OK')
"""
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False, cwd=tmp_path,
                          env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"})
    assert "REAL-OK" in done.stdout, done.stderr[-2000:]
