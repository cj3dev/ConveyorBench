"""L1 sample. See docs/validation/public-reproduction.md for scope and provenance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cb_eval.cli import DEV_SECRET
from cb_eval.evaluate import evaluate
from cb_eval.release import load_frozen_set

ROOT = Path(__file__).resolve().parents[3]
DEV = ROOT / "scenarios/dev"
DAYS = ("dev-nominal-001", "dev-surge-001", "dev-disrupt-001")
FIXTURE = Path(__file__).parent / "fixtures/public-reproduction.json"


def _canonical(value: object) -> str:
    # Plain Python equality would silently accept True in place of 1, for example.
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


@pytest.mark.docker
@pytest.mark.parametrize("baseline", ["safe_static", "naive"])
def test_public_reproduction(baseline: str, controller_image: str, tmp_path: Path) -> None:
    protocol = json.loads((ROOT / "tools/validity/protocols/validity-3.json").read_text())
    expected = json.loads(FIXTURE.read_text())[baseline]
    ids = sorted("S-" + day for day in DAYS)
    assert [row["scenario_id"] for row in expected] == ids
    entries = load_frozen_set(DEV / "SCENARIO-HASHES.sha256").entries
    out = tmp_path / baseline
    evaluate(
        ROOT / "packages/conveyorbench/src/conveyorbench/baselines" / baseline,
        [DEV / (day + ".json") for day in DAYS],
        out,
        controller_seed_secret=DEV_SECRET,
        image=controller_image,
        limits=protocol["evaluation"]["limits"],
        workers=1,
        determinism_sample=len(DAYS),
        hidden=False,
        frozen_set={key: entries[key] for key in ids},
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["image_digest"] == controller_image
    assert manifest["submission_sha256"] == protocol["baselines"][baseline]["sha256"]
    assert manifest["complete"] is True
    assert manifest["nondeterministic"] is False
    assert manifest["host_dependent"] is False
    assert manifest["infrastructure_halt"] is None
    for field in ("evaluator_disagreements", "publication_blockers", "infra_only", "determinism_unchecked"):
        assert not manifest[field], field
    assert manifest["scenarios"] == ids
    assert sorted(manifest["determinism_sample"]) == ids
    actual = json.loads((out / "results.json").read_text())
    assert [row["scenario_id"] for row in actual] == ids
    print(f"\n{baseline} on {controller_image}")
    for row, reference in zip(actual, expected, strict=True):
        sid = row["scenario_id"]
        # Timing diagnostics can differ. No other flag, extra field or change is allowed.
        flags = row.pop("flags")
        assert flags in ([], ["timing_sensitive"])
        assert row["status"] == "OK"
        assert not row["validator_errors"]
        assert _canonical(row) == _canonical(reference), sid
        runs = manifest["run_safety"][sid]["runs"]
        assert [run["run"] for run in runs] == [0, 1]
        for run in runs:
            assert run["status"] == "OK"
            assert run["fingerprint"] == reference["fingerprint"]
        print(f"{sid} success={row['success']} fingerprint={row['fingerprint']} runs=2 flags={flags}")
