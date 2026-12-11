"""Public development scenario set writer."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from conveyorbench.canon import canonical_json

from .generate import PUBLIC_PRACTICE_KEY, generate

DEV_KEY = PUBLIC_PRACTICE_KEY  # b"factorybench-public-dev-key-2026.1"; defined beside the key policy
DEV_KEY_ID = "dev-2026-1"


def write_dev_set(out_dir: str | Path) -> list[Path]:
    """Write the 24 reproducible public scenarios in canonical form."""

    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for family in ("NOMINAL", "SURGE", "DISRUPT"):
        for index in range(1, 9):
            scenario = generate(family, key=DEV_KEY, key_id=DEV_KEY_ID, index=index)
            path = destination / f"dev-{family.lower()}-{index:03d}.json"
            path.write_bytes(canonical_json(scenario) + b"\n")
            paths.append(path)
    manifest = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(paths))
    (destination / "MANIFEST.sha256").write_text(manifest, encoding="ascii")
    scenario_hashes = "".join(
        f"{scenario['id']}  {hashlib.sha256(canonical_json(scenario)).hexdigest()}\n"
        for scenario in (json.loads(p.read_bytes()) for p in sorted(paths))
    )
    (destination / "SCENARIO-HASHES.sha256").write_text(scenario_hashes, encoding="ascii")
    return paths
