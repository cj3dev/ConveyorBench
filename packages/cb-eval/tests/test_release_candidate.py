"""Private preparation fails closed; all fixtures and keys here are synthetic."""

import hashlib
import json
import stat
import subprocess

import pytest
from cb_eval import release_candidate as candidate
from cb_eval.release import load_frozen_set


@pytest.fixture
def public(tmp_path, monkeypatch):
    root = tmp_path / "public"
    (root / "scenarios/dev").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)

    def generate(family, *, split, index, **kwargs):
        return {
            "id": f"S-{split}-{family.lower()}-{index:03d}",
            "layout": {},
            "destinations": [],
            "trucks": [],
            "provenance": {"family": family, "split": split, "params": {"generation_attempt": 0}},
        }

    monkeypatch.setattr(candidate, "generate", generate)
    return root


def test_private_permissions_frozen_roster_and_no_overwrite(tmp_path, public):
    out = tmp_path / "private-candidate"
    report = candidate.prepare_candidate(out, public_root=public, key_id="synthetic")
    assert report["scenarios"] == 120 and not report["qualified"]
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    files = list(out.rglob("*.json"))
    assert len(files) == 120
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in out.rglob("*") if path.is_file())
    frozen = load_frozen_set(out / "SCENARIO-HASHES.sha256")
    assert frozen.set_sha256 == report["scenario_set_sha256"]
    assert len(frozen.entries) == 120
    for path in files:
        assert (
            frozen.entries[json.loads(path.read_text())["id"]]
            == hashlib.sha256(path.read_bytes().strip()).hexdigest()
        )
    with pytest.raises(FileExistsError):
        candidate.prepare_candidate(out, public_root=public, key_id="synthetic")
    assert (out / "QUALIFICATION-STATUS.txt").read_text().startswith("UNQUALIFIED")


def test_refuses_public_output_before_creating_keys(public):
    with pytest.raises(ValueError, match="outside the public repository"):
        candidate.prepare_candidate(public / "hidden", public_root=public, key_id="synthetic")
    assert not (public / "hidden").exists()


def test_replay_overlap_keeps_candidate_unqualified(tmp_path, public, monkeypatch):
    monkeypatch.setattr(
        candidate, "public_replay_overlaps", lambda *a, **kw: {"synthetic.cbr.jsonl": ["overlap"]}
    )
    out = tmp_path / "private-candidate"
    with pytest.raises(ValueError, match="overlap check failed"):
        candidate.prepare_candidate(out, public_root=public, key_id="synthetic")
    assert (out / "OVERLAP-FAILURES.txt").exists()
    assert (out / "QUALIFICATION-STATUS.txt").read_text().startswith("UNQUALIFIED")


def test_excessive_generator_rejection_never_qualifies(tmp_path, public, monkeypatch):
    generate = candidate.generate

    def rejecting(*args, **kwargs):
        result = generate(*args, **kwargs)
        result["provenance"]["params"]["generation_attempt"] = 1
        return result

    monkeypatch.setattr(candidate, "generate", rejecting)
    with pytest.raises(ValueError, match="exceeds 20 percent"):
        candidate.prepare_candidate(tmp_path / "private-candidate", public_root=public, key_id="synthetic")
    monkeypatch.setattr(candidate, "generate", generate)
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "reroll", public_root=public, key_id="synthetic")
    assert not (tmp_path / "reroll").exists()


def test_first_candidate_binds_even_after_folder_or_ledger_loss(tmp_path, public):
    import shutil

    first = tmp_path / "first"
    candidate.prepare_candidate(first, public_root=public, key_id="synthetic")
    ledger = tmp_path / "CANDIDATE-LEDGER.tsv"
    original = ledger.read_bytes()
    ledger.unlink()  # Existing commitments bootstrap the ledger, not a new candidate.
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "second", public_root=public, key_id="synthetic")
    assert ledger.read_bytes() == original
    shutil.rmtree(first)  # The ledger still prevents rerolling if the candidate is moved away.
    with pytest.raises(ValueError, match="binding private candidate"):
        candidate.prepare_candidate(tmp_path / "second", public_root=public, key_id="synthetic")
    ledger.write_bytes(original.replace(b"first", b"other"))
    with pytest.raises(ValueError, match="integrity"):
        candidate.prepare_candidate(tmp_path / "second", public_root=public, key_id="synthetic")


def test_public_scenario_overlap_without_replay_is_rejected(tmp_path, public):
    raw = candidate.generate("SURGE", split="hidden-id", index=1)
    raw.pop("provenance")  # Content/layout coverage does not depend on a hidden split marker.
    raw["id"] = "retired-public-day"
    (public / "scenarios/dev/public.json").write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="overlap check failed"):
        candidate.prepare_candidate(tmp_path / "private-candidate", public_root=public, key_id="synthetic")


@pytest.mark.parametrize("error_type", [ValueError, KeyError, RuntimeError])
def test_cli_does_not_expose_generator_error_details(tmp_path, public, monkeypatch, capsys, error_type):
    def failing(*a, **kw):
        raise error_type("private item 941 at tick 721")

    monkeypatch.setattr(candidate, "generate", failing)
    with pytest.raises(SystemExit):
        candidate.main(
            ["--out", str(tmp_path / "candidate"), "--public-root", str(public), "--key-id", "test"]
        )
    captured = capsys.readouterr()
    assert "941" not in captured.out + captured.err and "721" not in captured.out + captured.err
    assert "unqualified" in captured.err
    assert "Traceback" not in captured.err
