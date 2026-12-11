# ruff: noqa: SIM117 -- nested contexts keep the refusal and the ledger scope visibly separate
"""One-time 0.4-q2 revision admission. Every fixture, key and receipt here is synthetic."""

import hashlib
import json
import os
import pathlib
import stat
import subprocess
import sys
import threading

import pytest
from cb_eval import candidate_registry as registry
from cb_eval import release_candidate as candidate
from cb_eval.candidate_registry import RevisionRefused
from cb_eval.evidence import code_identities

GENERATOR = "factorybench.scenarios/0.4"
SOURCE = code_identities()["engine"]["source_sha256"]


def h(label):
    return hashlib.sha256(label.encode()).hexdigest()


class Root(pathlib.PosixPath):
    """A path that also carries the call counters of the patched generator and key source."""


@pytest.fixture
def public(tmp_path, monkeypatch):
    root = Root(tmp_path / "public")
    (root / "scenarios/dev").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    calls = {"generate": 0, "keys": 0}

    def generate(family, *, split, index, **kwargs):
        calls["generate"] += 1
        return {
            "id": f"S-{split}-{family.lower()}-{index:03d}",
            "layout": {},
            "destinations": [],
            "trucks": [],
            "provenance": {"family": family, "split": split, "params": {"generation_attempt": 0}},
        }

    token = candidate.secrets.token_hex

    def counting_token(n):
        calls["keys"] += 1
        return token(n)

    monkeypatch.setattr(candidate, "generate", generate)
    monkeypatch.setattr(candidate.secrets, "token_hex", counting_token)
    # The one-time 0.4-q2 authorization names generator 0.4 (registry.REVISION_GENERATOR). The current
    # generator is 0.5, so these tests pin the generator the authorization was written for;
    # test_the_current_generator_cannot_use_the_0_4_q2_authorization shows what happens without the pin.
    monkeypatch.setattr(candidate, "GENERATOR_VERSION", GENERATOR)
    root.calls = calls
    return root


def ledger_path(tmp_path):
    return tmp_path / "CANDIDATE-LEDGER.tsv"


def rows(tmp_path):
    return [line.split("\t") for line in ledger_path(tmp_path).read_text().splitlines()]


def original(tmp_path, public):
    candidate.prepare_candidate(tmp_path / "orig", public_root=public, key_id="synthetic")
    public.calls.update(generate=0, keys=0)


def receipt_fields(tmp_path, **overrides):
    table = rows(tmp_path)
    fields = {
        "format": registry.RECEIPT_FORMAT,
        "revision": "0.4-q2",
        "decision": 13,
        "generator": GENERATOR,
        "engine_source_sha256": SOURCE,
        "original_candidate": "orig",
        "original_row_sha256": table[0][-1],
        "parent_ledger_head_sha256": table[-1][-1],
        "protocol_sha256": h("protocol-q2"),
        "prior_protocol_sha256": h("protocol-0.4"),
        "reference_manifest_sha256": h("refs-q2"),
        "prior_reference_manifest_sha256": h("refs-0.4"),
        "owner_decision_sha256": h("decision-13"),
        "public_validation_verdict": "PASS",
        "public_validation_sha256": h("public-validation"),
        "revision_candidate": "orig-q2",
    }
    fields.update(overrides)
    return {key: value for key, value in fields.items() if value is not ...}


def write_receipt(tmp_path, raw=None, **overrides):
    if raw is None:
        raw = json.dumps(receipt_fields(tmp_path, **overrides), sort_keys=True).encode()
    path = tmp_path / "receipt.json"
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def authorization(tmp_path, **overrides):
    path, digest = write_receipt(tmp_path, **overrides)
    return registry.load_revision_authorization(path, digest)


def revise(tmp_path, public, auth=None, name="orig-q2"):
    return candidate.prepare_candidate(
        tmp_path / name, public_root=public, key_id="synthetic", revision=auth or authorization(tmp_path)
    )


def untouched(tmp_path, public, before, name="orig-q2"):
    assert ledger_path(tmp_path).read_bytes() == before
    assert public.calls == {"generate": 0, "keys": 0}
    assert not (tmp_path / name).exists()


def test_the_current_generator_cannot_use_the_0_4_q2_authorization(tmp_path, public, monkeypatch):
    """Generator 0.5 renumbered maintenance ids (docs/generator-0.5.md). The 0.4-q2 revision was authorized for
    generator 0.4 only, so with the real generator the admission is refused before any key or ledger row."""
    from conveyorbench.scenarios.generate import GENERATOR_VERSION as current

    assert registry.REVISION_GENERATOR == GENERATOR == "factorybench.scenarios/0.4"
    assert current != registry.REVISION_GENERATOR
    original(tmp_path, public)  # an original candidate as generator 0.4 recorded it
    before = ledger_path(tmp_path).read_bytes()
    auth = authorization(tmp_path)
    monkeypatch.setattr(candidate, "GENERATOR_VERSION", current)
    with pytest.raises(RevisionRefused, match="generator version or engine source differs"):
        revise(tmp_path, public, auth)
    untouched(tmp_path, public, before)


def test_admission_precedes_key_mint_and_history_is_byte_identical(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    before = ledger_path(tmp_path).read_bytes()
    auth = authorization(tmp_path)
    seen = []
    token = candidate.secrets.token_hex

    def spy(n):
        seen.append(ledger_path(tmp_path).read_bytes())
        return token(n)

    monkeypatch.setattr(candidate.secrets, "token_hex", spy)
    report = revise(tmp_path, public, auth)
    assert report["scenarios"] == 120 and not report["qualified"]
    after = ledger_path(tmp_path).read_bytes()
    assert after.startswith(before)  # historical 7-column rows are never rewritten
    assert registry.ADMISSION.encode() in seen[0] and registry.REGISTRATION.encode() not in seen[0]
    assert seen[0].startswith(before)
    table = rows(tmp_path)
    assert [r[0] for r in table[1:]] == [registry.ADMISSION, registry.REGISTRATION]
    assert len(table[0]) == 7
    assert table[1][-2] == table[0][-1] and table[2][-2] == table[1][-1]
    assert table[2][4] == table[1][-1]  # registration is bound to the admission row
    assert (tmp_path / "orig-q2" / "QUALIFICATION-STATUS.txt").read_text().startswith("UNQUALIFIED")
    assert os.stat(ledger_path(tmp_path)).st_mode & 0o777 == 0o600


def test_ledger_holds_only_public_identities(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    monkeypatch.setattr(candidate.secrets, "token_hex", lambda n: "ab" * 32)
    revise(tmp_path, public)
    assert "ab" * 32 not in ledger_path(tmp_path).read_text()
    for line in ledger_path(tmp_path).read_text().splitlines():
        fields = line.split("\t")
        assert fields[0] in (GENERATOR, registry.ADMISSION, registry.REGISTRATION)
        assert all(registry.LABEL.fullmatch(f) or registry.HEX.fullmatch(f) for f in fields[1:])
        assert all(f != "ab" * 32 for f in fields)


def test_second_revision_and_normal_candidates_stay_refused(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    revise(tmp_path, public, auth)
    before = ledger_path(tmp_path).read_bytes()
    public.calls.update(generate=0, keys=0)
    with pytest.raises(FileExistsError):
        revise(tmp_path, public, auth, name="orig-q2")  # same name, stopped before the ledger
    with pytest.raises(RevisionRefused, match="already admitted"):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            pytest.fail("must not yield")
    for name in ("again", "orig-q2b"):
        other = authorization(tmp_path, revision_candidate=name)
        with pytest.raises(RevisionRefused, match="already admitted"):
            revise(tmp_path, public, other, name=name)
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="synthetic")
    untouched(tmp_path, public, before, "plain")


def test_normal_path_still_refuses_before_any_revision(tmp_path, public):
    original(tmp_path, public)
    before = ledger_path(tmp_path).read_bytes()
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "second", public_root=public, key_id="synthetic")
    untouched(tmp_path, public, before, "second")


def test_revision_without_receipt_cannot_be_forced(tmp_path, public):
    import inspect

    original(tmp_path, public)
    names = set(inspect.signature(candidate.prepare_candidate).parameters)
    names |= set(inspect.signature(registry.reserve_candidate).parameters)
    assert not any(word in n for n in names for word in ("force", "ignore", "reroll", "allow", "skip"))
    with pytest.raises(AttributeError):
        candidate.prepare_candidate(
            tmp_path / "orig-q2", public_root=public, key_id="s", revision={"revision": "0.4-q2"}
        )
    assert public.calls == {"generate": 0, "keys": 0}


GOOD = None


def mutate(key, value):
    return lambda fields: {**fields, key: value}


def drop(key):
    return lambda fields: {k: v for k, v in fields.items() if k != key}


@pytest.mark.parametrize(
    "edit",
    [
        drop("decision"),
        drop("public_validation_sha256"),
        drop("original_row_sha256"),
        mutate("extra", "x"),
        mutate("decision", True),
        mutate("decision", 13.0),
        mutate("decision", "13"),
        mutate("decision", 12),
        mutate("public_validation_verdict", "COMPLETE"),
        mutate("public_validation_verdict", "pass"),
        mutate("public_validation_verdict", True),
        drop("public_validation_verdict"),
        mutate("format", "fb-q2-revision-authorization/0.2"),
        mutate("revision", "0.4-q3"),
        mutate("generator", "conveyorbench.scenarios/0.5"),
        mutate("engine_source_sha256", "A" * 64),
        mutate("engine_source_sha256", "a" * 63),
        mutate("protocol_sha256", None),
        mutate("protocol_sha256", 7),
        mutate("owner_decision_sha256", ["x"]),
        mutate("revision_candidate", "bad name"),
        mutate("revision_candidate", "orig"),  # candidate rename of the original identity
        mutate("protocol_sha256", h("protocol-0.4")),  # unchanged protocol
        mutate("reference_manifest_sha256", h("refs-0.4")),  # references not revised
        mutate("public_validation_sha256", h("refs-q2")),
    ],
)
def test_malformed_receipts_reject_before_keys_or_draws(tmp_path, public, edit):
    original(tmp_path, public)
    before = ledger_path(tmp_path).read_bytes()
    raw = json.dumps(edit(receipt_fields(tmp_path)), sort_keys=True).encode()
    path, digest = write_receipt(tmp_path, raw=raw)
    with pytest.raises(RevisionRefused):
        candidate.prepare_candidate(
            tmp_path / "orig-q2",
            public_root=public,
            key_id="s",
            revision=registry.load_revision_authorization(path, digest),
        )
    untouched(tmp_path, public, before)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"null",
        b"{",
        b'{"format": "a", "format": "a"}',
        b'{"decision": NaN}',
        '{"format": "é"}'.encode(),
        b"x" * (registry.RECEIPT_LIMIT + 1),
    ],
)
def test_unparseable_receipts_reject(tmp_path, public, raw):
    original(tmp_path, public)
    path, digest = write_receipt(tmp_path, raw=raw)
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(path, digest)


def test_duplicate_key_in_otherwise_valid_receipt_rejects(tmp_path, public):
    original(tmp_path, public)
    raw = json.dumps(receipt_fields(tmp_path), sort_keys=True).encode()
    raw = raw[:-1] + b', "decision": 13}'
    path, digest = write_receipt(tmp_path, raw=raw)
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(path, digest)


def test_pinned_hash_symlink_and_non_file_receipts(tmp_path, public):
    original(tmp_path, public)
    path, digest = write_receipt(tmp_path)
    for bad in (h("other"), digest.upper(), digest[:-1], "", None):
        with pytest.raises(RevisionRefused):
            registry.load_revision_authorization(path, bad)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(link, digest)
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(tmp_path, digest)
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(tmp_path / "missing.json", digest)
    path.write_bytes(path.read_bytes() + b" ")  # edited after pinning
    with pytest.raises(RevisionRefused):
        registry.load_revision_authorization(path, digest)


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({"engine_source_sha256": h("other-engine")}, "engine source"),
        ({"original_candidate": "someone-else"}, "exactly the authorized original"),
        ({"original_row_sha256": h("other-row")}, "original ledger entry"),
        ({"parent_ledger_head_sha256": h("other-head")}, "ledger head"),
    ],
)
def test_receipt_that_disagrees_with_ledger_rejects_before_keys(tmp_path, public, overrides, match):
    original(tmp_path, public)
    before = ledger_path(tmp_path).read_bytes()
    with pytest.raises(RevisionRefused, match=match):
        revise(tmp_path, public, authorization(tmp_path, **overrides))
    untouched(tmp_path, public, before)


def test_wrong_generator_and_wrong_candidate_name_reject(tmp_path, public):
    original(tmp_path, public)
    before = ledger_path(tmp_path).read_bytes()
    auth = authorization(tmp_path)
    with pytest.raises(RevisionRefused, match="generator version"):
        with registry.reserve_candidate(
            tmp_path / "orig-q2", "conveyorbench.scenarios/0.5", revision=auth, source=SOURCE
        ):
            pytest.fail("must not yield")
    with pytest.raises(RevisionRefused, match="generator version"):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=None):
            pytest.fail("must not yield")
    with pytest.raises(RevisionRefused, match="fresh authorized name"):
        revise(tmp_path, public, auth, name="renamed")
    (tmp_path / "orig-q2").mkdir()
    with pytest.raises(RevisionRefused):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            pytest.fail("must not yield")
    assert ledger_path(tmp_path).read_bytes() == before


def test_empty_ledger_and_two_original_candidates_reject(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    ledger_path(tmp_path).unlink()
    (tmp_path / "orig").rename(tmp_path / "orig-moved")
    with pytest.raises(RevisionRefused, match="exactly the authorized original"):
        revise(tmp_path, public, auth)
    assert public.calls == {"generate": 0, "keys": 0}
    # A second pre-existing legacy candidate for the generator is ambiguous, never admitted.
    import shutil

    (tmp_path / "orig-moved").rename(tmp_path / "orig")
    ledger_path(tmp_path).unlink()
    shutil.copytree(tmp_path / "orig", tmp_path / "extra")
    with pytest.raises(RevisionRefused, match="exactly the authorized original"):
        revise(tmp_path, public, auth)


def test_legacy_folder_import_is_validated_before_any_write_and_matches_head(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    bad = authorization(tmp_path, parent_ledger_head_sha256=h("x"))
    ledger_path(tmp_path).unlink()  # ledger lost; the candidate folder still exists
    revise(tmp_path, public, auth)  # bootstrap import reproduces the head the receipt pins
    table = rows(tmp_path)
    assert [r[0] for r in table] == [GENERATOR, registry.ADMISSION, registry.REGISTRATION]
    # Import with a bad receipt appends no rows, but can create an empty ledger.
    ledger_path(tmp_path).unlink()
    __import__("shutil").rmtree(tmp_path / "orig-q2")
    with pytest.raises(RevisionRefused):
        revise(tmp_path, public, bad)
    assert ledger_path(tmp_path).read_bytes() == b""


def test_interruption_before_registration_consumes_revision(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            make_folder(tmp_path / "orig-q2")
            raise KeyboardInterrupt
    table = rows(tmp_path)
    assert [r[0] for r in table[1:]] == [registry.ADMISSION]
    before = ledger_path(tmp_path).read_bytes()
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, authorization(tmp_path, revision_candidate="orig-q2b"), name="orig-q2b")
    assert ledger_path(tmp_path).read_bytes() == before  # a refused revision imports nothing
    # The next ordinary invocation binds the interrupted-but-complete folder, never a new one.
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")
    assert [r[0] for r in rows(tmp_path)][-1] == registry.REGISTRATION
    assert ledger_path(tmp_path).read_bytes().startswith(before)
    assert public.calls == {"generate": 0, "keys": 0}


def test_interruption_before_anything_but_after_admission_cannot_reroll(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            raise KeyboardInterrupt  # no candidate folder at all
    before = ledger_path(tmp_path).read_bytes()
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, auth)
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")
    untouched(tmp_path, public, before)


def test_partial_candidate_after_admission_fails_closed(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with pytest.raises(RuntimeError):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            (tmp_path / "orig-q2").mkdir()
            (tmp_path / "orig-q2" / "QUALIFICATION-STATUS.txt").write_text("UNQUALIFIED\n")
            raise RuntimeError
    before = ledger_path(tmp_path).read_bytes()
    with pytest.raises((ValueError, OSError)):  # incomplete commitments: fail closed
        revise(tmp_path, public, authorization(tmp_path, revision_candidate="orig-q2b"), name="orig-q2b")
    with pytest.raises((ValueError, OSError)):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")
    untouched(tmp_path, public, before, "orig-q2b")


def test_interruption_after_registration_keeps_candidate_bound(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            make_folder(tmp_path / "orig-q2")
        raise KeyboardInterrupt
    assert [r[0] for r in rows(tmp_path)][-2:] == [registry.ADMISSION, registry.REGISTRATION]
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, authorization(tmp_path, revision_candidate="orig-q2b"), name="orig-q2b")
    assert public.calls == {"generate": 0, "keys": 0}


def test_adverse_preparation_failure_consumes_the_revision(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with monkeypatch.context() as local:
        local.setattr(
            candidate, "public_replay_overlaps", lambda *a, **kw: {"synthetic.cbr.jsonl": ["overlap"]}
        )
        with pytest.raises(ValueError, match="overlap check failed"):
            revise(tmp_path, public, auth)
    assert (tmp_path / "orig-q2" / "OVERLAP-FAILURES.txt").exists()
    assert [r[0] for r in rows(tmp_path)][-2:] == [registry.ADMISSION, registry.REGISTRATION]
    public.calls.update(generate=0, keys=0)
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, authorization(tmp_path, revision_candidate="orig-q2b"), name="orig-q2b")
    assert public.calls == {"generate": 0, "keys": 0}


def test_generator_crash_after_key_creation_consumes_revision(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    auth = authorization(tmp_path)

    def crash(*a, **kw):
        raise RuntimeError("private item 941 at tick 721")

    with monkeypatch.context() as local:
        local.setattr(candidate, "generate", crash)
        with pytest.raises(RuntimeError):
            revise(tmp_path, public, auth)
    assert [r[0] for r in rows(tmp_path)][-1] == registry.REGISTRATION  # keys existed, so bound
    public.calls.update(generate=0, keys=0)
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, authorization(tmp_path, revision_candidate="again"), name="again")
    assert public.calls == {"generate": 0, "keys": 0}


def test_failed_fsync_of_admission_never_reaches_key_mint(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    with monkeypatch.context() as local:
        local.setattr(registry.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError):
            revise(tmp_path, public, auth)
    assert public.calls == {"generate": 0, "keys": 0} and not (tmp_path / "orig-q2").exists()
    with pytest.raises(ValueError):  # whether or not the row landed, no second attempt succeeds
        revise(tmp_path, public, auth)
    assert public.calls == {"generate": 0, "keys": 0}


@pytest.mark.parametrize("bootstrap", [False, True])
def test_admission_parent_is_synced_before_any_key(tmp_path, public, monkeypatch, bootstrap):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    if bootstrap:
        ledger_path(tmp_path).unlink()
    events = []
    fsync, token = os.fsync, candidate.secrets.token_hex

    def sync(fd):
        events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        return fsync(fd)

    def mint(n):
        assert events[:2] == ["file", "directory"]
        assert registry.ADMISSION.encode() in ledger_path(tmp_path).read_bytes()
        events.append("key")
        return token(n)

    monkeypatch.setattr(registry.os, "fsync", sync)
    monkeypatch.setattr(candidate.secrets, "token_hex", mint)
    revise(tmp_path, public, auth)
    assert events.count("key") == 2


def test_failed_admission_parent_sync_never_creates_candidate_or_keys(tmp_path, public, monkeypatch):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    ledger_path(tmp_path).unlink()
    fsync = os.fsync

    def sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync unavailable")
        return fsync(fd)

    with monkeypatch.context() as local:
        local.setattr(registry.os, "fsync", sync)
        with pytest.raises(OSError, match="directory sync"):
            revise(tmp_path, public, auth)
    assert public.calls == {"generate": 0, "keys": 0}
    assert not (tmp_path / "orig-q2").exists()
    assert registry.ADMISSION.encode() in ledger_path(tmp_path).read_bytes()
    with pytest.raises(RevisionRefused, match="already admitted"):
        revise(tmp_path, public, auth)
    assert public.calls == {"generate": 0, "keys": 0}


def test_fifo_receipt_is_refused_without_a_writer(tmp_path):
    fifo = tmp_path / "receipt.fifo"
    os.mkfifo(fifo)
    script = """
import sys
from cb_eval.candidate_registry import RevisionRefused, load_revision_authorization
try:
    load_revision_authorization(sys.argv[1], '0' * 64)
except RevisionRefused:
    raise SystemExit(0)
raise SystemExit(3)
"""
    done = subprocess.run(
        [sys.executable, "-B", "-P", "-c", script, str(fifo)],
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert done.returncode == 0 and done.stdout == done.stderr == b""


def test_plain_row_cannot_replace_reserved_revision_registration(tmp_path, public):
    data = finished(tmp_path, public)
    prefix = data.splitlines(keepends=True)[:2]
    previous = prefix[-1].decode().rstrip("\n").split("\t")[-1]
    ordinary = registry.metadata(tmp_path / "orig-q2")
    body = "\t".join([*ordinary, previous]).encode("ascii")
    forged = b"".join(prefix) + body + b"\t" + hashlib.sha256(body).hexdigest().encode() + b"\n"
    with pytest.raises(ValueError, match="candidate ledger integrity"):
        registry._parse(forged)


def test_concurrent_admissions_serialise_and_only_one_wins(tmp_path, public):
    original(tmp_path, public)
    auth = authorization(tmp_path)
    auth2 = authorization(tmp_path, revision_candidate="orig-q2b")
    inside, release, outcome = threading.Event(), threading.Event(), {}

    def first():
        with registry.reserve_candidate(tmp_path / "orig-q2", GENERATOR, revision=auth, source=SOURCE):
            inside.set()
            assert release.wait(10)
            make_folder(tmp_path / "orig-q2")

    def second():
        try:
            with registry.reserve_candidate(tmp_path / "orig-q2b", GENERATOR, revision=auth2, source=SOURCE):
                outcome["second"] = "entered"
        except RevisionRefused as refusal:
            outcome["second"] = str(refusal)

    a = threading.Thread(target=first)
    a.start()
    assert inside.wait(10)
    b = threading.Thread(target=second)
    b.start()
    b.join(0.5)
    assert b.is_alive() and "second" not in outcome  # blocked on the ledger lock
    release.set()
    a.join(10)
    b.join(10)
    assert "already admitted" in outcome["second"]
    assert [r[0] for r in rows(tmp_path)][1:] == [registry.ADMISSION, registry.REGISTRATION]


def make_folder(folder, generator=GENERATOR, source=SOURCE, tag="q2"):
    folder.mkdir()
    (folder / "QUALIFICATION-STATUS.txt").write_text("UNQUALIFIED\n")
    (folder / "GENERATOR.txt").write_text(f"{generator}\nengine_source_sha256={source}\n")
    (folder / "KEY-COMMITMENTS.sha256").write_text(
        f"{h(tag + 'g')}  generation.key\n{h(tag + 'c')}  controller-seed.key\n"
    )


def finished(tmp_path, public):
    original(tmp_path, public)
    revise(tmp_path, public)
    return ledger_path(tmp_path).read_bytes()


def tamper(tmp_path, public, change):
    data = finished(tmp_path, public)
    lines = data.decode().splitlines()
    ledger_path(tmp_path).write_bytes(change(lines, data))
    public.calls.update(generate=0, keys=0)
    for attempt in (
        lambda: candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s"),
        lambda: revise(tmp_path, public, authorization_stub(tmp_path), name="orig-q2b"),
    ):
        with pytest.raises((ValueError, UnicodeDecodeError), match=CORRUPT):
            attempt()
    assert public.calls == {"generate": 0, "keys": 0}


CORRUPT = r"invalid candidate (ledger|registration)|ledger integrity|codec"  # never "binding"


def authorization_stub(tmp_path):
    return registry.RevisionAuthorization(
        GENERATOR, SOURCE, "orig", h("a"), h("b"), h("c"), h("d"), h("e"), h("f"), h("g"), h("i"), "orig-q2b"
    )


def join(lines):
    return ("\n".join(lines) + "\n").encode()


@pytest.mark.parametrize(
    "name, change",
    [
        ("edit admission field", lambda L, d: join([L[0], L[1].replace("orig-q2", "orig-q9", 1), *L[2:]])),
        ("edit legacy row", lambda L, d: join([L[0].replace("orig", "other", 1), *L[1:]])),
        ("drop middle row", lambda L, d: join([L[0], L[2]])),
        ("drop admission, keep registration", lambda L, d: join([L[0], L[2]])),
        ("reorder", lambda L, d: join([L[0], L[2], L[1]])),
        ("duplicate admission", lambda L, d: join([*L, L[1]])),
        ("duplicate registration", lambda L, d: join([*L, L[2]])),
        ("torn final line", lambda L, d: d[:-40]),
        ("missing final newline", lambda L, d: d[:-1]),
        ("blank line", lambda L, d: join([L[0], "", *L[1:]])),
        ("unknown typed row", lambda L, d: join([*L, L[1].replace("admission", "unknown")])),
        ("non ascii", lambda L, d: d + "é\n".encode()),
        ("oversize", lambda L, d: d + b"x" * (registry.LIMIT + 1)),
    ],
)
def test_corrupt_or_forged_ledgers_fail_closed(tmp_path, public, name, change):
    tamper(tmp_path, public, change)


def test_forged_rows_with_valid_hashes_still_fail_semantic_checks(tmp_path, public):
    data = finished(tmp_path, public)
    lines = [line.split("\t") for line in data.decode().splitlines()]

    def rechain(table):
        out, previous = [], "0" * 64
        for fields in table:
            body = "\t".join([*fields[:-2], previous])
            previous = hashlib.sha256(body.encode()).hexdigest()
            out.append(body + "\t" + previous)
        return ("\n".join(out) + "\n").encode()

    admission, registration = lines[1], lines[2]

    def attempt(table):
        ledger_path(tmp_path).write_bytes(rechain(table))
        with pytest.raises(ValueError, match=CORRUPT):
            candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")

    attempt([lines[0], admission, [*registration[:5], h("not-the-admission"), *registration[6:]]])
    attempt([lines[0], admission, [*registration[:3], "other-name", *registration[4:]]])
    attempt([lines[0], admission, [*registration[:4], h("zz"), *registration[5:]]])
    attempt([lines[0], [*admission[:4], h("fake-original-row"), *admission[5:]]])
    attempt([lines[0], [*admission[:2], "conveyorbench.scenarios/0.5", *admission[3:]]])
    attempt([lines[0], [*admission[:11], "14", *admission[12:]]])  # wrong decision
    attempt([lines[0], [*admission[:7], admission[8], admission[8], *admission[9:]]])  # protocol unchanged
    attempt(
        [lines[0], [*admission[:9], admission[10], admission[10], *admission[11:]]]
    )  # references unchanged
    attempt([lines[0], admission, registration, admission])  # second admission
    attempt([lines[0], [*admission[:6], h("other-engine"), *admission[7:]]])  # source != original row
    attempt([registration, lines[0]])  # registration before any admission
    attempt([lines[0], [*admission[:5], h("stale-head"), *admission[6:]]])


def test_rollback_of_the_ledger_cannot_readmit_while_the_q2_folder_exists(tmp_path, public):
    data = finished(tmp_path, public)
    first_row_end = data.index(b"\n") + 1
    ledger_path(tmp_path).write_bytes(data[:first_row_end])  # restore the pre-admission ledger
    public.calls.update(generate=0, keys=0)
    auth = authorization(tmp_path, revision_candidate="orig-q2b")
    with pytest.raises(RevisionRefused):
        revise(tmp_path, public, auth, name="orig-q2b")
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")
    # The q2 folder was imported as a plain row, so the rollback stays visible, not silent.
    assert len(rows(tmp_path)) == 2 and len(rows(tmp_path)[1]) == 7
    assert public.calls == {"generate": 0, "keys": 0}


def test_ledger_replacing_folder_commitments_is_detected(tmp_path, public):
    finished(tmp_path, public)
    (tmp_path / "orig-q2" / "KEY-COMMITMENTS.sha256").write_text(
        f"{h('x')}  generation.key\n{h('y')}  controller-seed.key\n"
    )
    with pytest.raises(ValueError, match="differ from ledger"):
        candidate.prepare_candidate(tmp_path / "plain", public_root=public, key_id="s")


def test_cli_requires_both_receipt_arguments(tmp_path, public, capsys):
    base = ["--out", str(tmp_path / "orig-q2"), "--public-root", str(public), "--key-id", "s"]
    for extra in (["--revision-receipt", str(tmp_path / "r.json")], ["--revision-receipt-sha256", h("x")]):
        with pytest.raises(SystemExit) as exit_info:
            candidate.main([*base, *extra])
        assert exit_info.value.code == 2
    assert public.calls == {"generate": 0, "keys": 0} and not (tmp_path / "orig-q2").exists()


def test_cli_revision_output_is_fixed_text_and_never_leaks(tmp_path, public, capsys, monkeypatch):
    original(tmp_path, public)
    path, digest = write_receipt(tmp_path)
    args = [
        "--out",
        str(tmp_path / "orig-q2"),
        "--public-root",
        str(public),
        "--key-id",
        "s",
        "--revision-receipt",
        str(path),
        "--revision-receipt-sha256",
        digest,
    ]
    wrong = [*args[:-1], h("wrong")]
    with pytest.raises(SystemExit):
        candidate.main(wrong)
    refused = capsys.readouterr()
    assert "no candidate, keys, draws or ledger rows created" in refused.err
    assert path.read_text()[:20] not in refused.err
    assert "Traceback" not in refused.err and public.calls == {"generate": 0, "keys": 0}

    def failing(*a, **kw):
        raise RuntimeError("private item 941 at tick 721")

    with monkeypatch.context() as local:
        local.setattr(candidate, "generate", failing)
        with pytest.raises(SystemExit):
            candidate.main(args)
    failed = capsys.readouterr()
    assert "941" not in failed.out + failed.err and "721" not in failed.out + failed.err
    assert "may be consumed" in failed.err and "Traceback" not in failed.err
    retry, retry_digest = write_receipt(tmp_path, revision_candidate="orig-q2b")
    with pytest.raises(SystemExit):
        candidate.main(
            [
                "--out",
                str(tmp_path / "orig-q2b"),
                "--public-root",
                str(public),
                "--key-id",
                "s",
                "--revision-receipt",
                str(retry),
                "--revision-receipt-sha256",
                retry_digest,
            ]
        )
    again = capsys.readouterr()
    assert "already admitted" in again.err and "no candidate, keys, draws or ledger rows created" in again.err
    assert not (tmp_path / "orig-q2b").exists()


def test_cli_success_prints_aggregate_only(tmp_path, public, capsys):
    original(tmp_path, public)
    path, digest = write_receipt(tmp_path)
    assert (
        candidate.main(
            [
                "--out",
                str(tmp_path / "orig-q2"),
                "--public-root",
                str(public),
                "--key-id",
                "s",
                "--revision-receipt",
                str(path),
                "--revision-receipt-sha256",
                digest,
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert "UNQUALIFIED" in captured.out and captured.err == ""
    assert h("protocol-q2") not in captured.out
