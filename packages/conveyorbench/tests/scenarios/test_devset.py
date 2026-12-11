import hashlib
import json
import os
from pathlib import Path

import jsonschema
import pytest
from conveyorbench.canon import canonical_json
from conveyorbench.scenarios import generate, lint, write_dev_set
from conveyorbench.scenarios.devset import DEV_KEY, DEV_KEY_ID
from conveyorbench.scenarios.generate import GENERATOR_VERSION

ROOT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((ROOT / "schemas" / "conveyorbench-0.1.schema.json").read_text())


def test_write_dev_set_creates_24_canonical_reproducible_files(tmp_path, unchecked_contract_generation):
    paths = write_dev_set(tmp_path)
    assert len(paths) == 24
    assert [path.name for path in paths] == [
        f"dev-{family}-{index:03d}.json"
        for family in ("nominal", "surge", "disrupt")
        for index in range(1, 9)
    ]
    for path in paths:
        raw = path.read_bytes()
        assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
        scenario = json.loads(raw)
        assert scenario["provenance"]["generator"] == GENERATOR_VERSION == "conveyorbench.scenarios/0.6"
        jsonschema.Draft202012Validator(SCHEMA).validate(scenario)
        assert lint(scenario) == []
        expected = generate(
            scenario["provenance"]["family"],
            key=DEV_KEY,
            key_id=DEV_KEY_ID,
            index=scenario["provenance"]["index"],
        )
        assert raw == canonical_json(expected) + b"\n"


def test_checked_in_dev_set_is_current(tmp_path):
    expected_dir = ROOT / "scenarios" / "dev"
    paths = write_dev_set(tmp_path)
    assert {p.name for p in expected_dir.glob("*.json")} == {p.name for p in paths}
    for path in paths:
        assert path.read_bytes() == (expected_dir / path.name).read_bytes(), path.name
    manifest = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(paths))
    assert (expected_dir / "MANIFEST.sha256").read_text() == manifest
    canonical = "".join(
        f"{s['id']}  {hashlib.sha256(canonical_json(s)).hexdigest()}\n"
        for s in (json.loads(p.read_bytes()) for p in sorted(paths))
    )
    assert (tmp_path / "SCENARIO-HASHES.sha256").read_text() == canonical
    assert (expected_dir / "SCENARIO-HASHES.sha256").read_text() == canonical


def _shift_extreme():
    scenario = generate(
        "DISRUPT",
        key=DEV_KEY,
        key_id=DEV_KEY_ID,
        index=99,
        split="hidden-shift",
        public_practice=True,  # a public shift-column practice day
        params={
            "docks": 4,
            "diverters": 16,
            "destinations": 20,
            "loop_length": 40,
            "express_lanes": 3,
            "light_duty": 4,
            "faults": 5,
            "maintenance": 2,
        },
    )
    return scenario


def test_shift_extremes_lint(unchecked_contract_generation):
    scenario = _shift_extreme()
    assert scenario["provenance"]["tier"] == "T3"
    assert sum(e["kind"].endswith("_START") and e["kind"] != "LOCKOUT_START" for e in scenario["events"]) == 5
    assert lint(scenario) == []


@pytest.mark.perf
@pytest.mark.skipif(
    os.environ.get("CB_RUN_PERF") != "1",
    reason="set CB_RUN_PERF=1 to run the 1000 ticks/s performance assertion",
)
def test_shift_extremes_speed():
    scenario = _shift_extreme()
    engine = pytest.importorskip("conveyorbench.engine", reason="needs the engine (plan Lane E)")
    import time

    eng = engine.Engine(engine.load_scenario(scenario), controller_seed=0)
    obs = eng.reset()
    started = time.perf_counter()
    while obs is not None:
        obs = eng.step([])
    elapsed = time.perf_counter() - started
    rate = scenario["horizon"] / elapsed
    assert rate >= 1000, f"no-op engine speed on shift extremes: {rate:.0f} ticks/s (target >= 1000)"


def test_dev_writer_keeps_file_and_canonical_hashes_distinct(tmp_path, monkeypatch):
    import conveyorbench.scenarios.devset as module

    monkeypatch.setattr(module, "generate", lambda family, **kw: {"id": f"S-{family}-{kw['index']}"})
    paths = module.write_dev_set(tmp_path)
    expected = []
    for path in sorted(paths):
        scenario = json.loads(path.read_bytes())
        canonical_digest = hashlib.sha256(canonical_json(scenario)).hexdigest()
        assert canonical_digest != hashlib.sha256(path.read_bytes()).hexdigest()
        expected.append(f"{scenario['id']}  {canonical_digest}\n")
    assert (tmp_path / "SCENARIO-HASHES.sha256").read_text() == "".join(expected)
