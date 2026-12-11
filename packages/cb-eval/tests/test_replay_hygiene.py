"""Every tracked replay header passes the public exam-id gate (integrity audit B5, public side).

Replays carry no provenance, so the JSON hygiene test cannot see them. The private hash and
layout overlap check remains the operator's release gate (``release.exam_identity`` with the
private set); this test needs no private data.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
from pathlib import Path

from cb_eval.release import ExamIdentity, public_replay_overlaps, retired_replay_hashes

ROOT = Path(__file__).resolve().parents[3]
PUBLIC_ONLY = ExamIdentity(frozenset(), frozenset(), frozenset())


def _tracked_replays() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    names = [name for name in out.stdout.decode("utf-8").split("\0") if ".cbr.jsonl" in Path(name).name]
    return [ROOT / name for name in names]


def test_no_tracked_replay_names_an_exam_split_scenario() -> None:
    replays = _tracked_replays()
    assert replays, "expected the public demo replays to be tracked"
    assert (
        public_replay_overlaps(
            replays,
            PUBLIC_ONLY,
            retired_replay_hashes=retired_replay_hashes(ROOT / "scenarios/retired/REPLAYS.sha256"),
        )
        == {}
    )


def test_the_gate_fails_on_a_hidden_split_replay_anywhere(tmp_path: Path) -> None:
    nested = tmp_path / "any" / "folder"
    nested.mkdir(parents=True)
    plain, packed = nested / "x.cbr.jsonl", nested / "y.cbr.jsonl.gz"
    for sid, path in (("S-hidden-id-nominal-001", plain), ("S-canary-surge-002", packed)):
        line = (
            json.dumps({"type": "header", "scenario_id": sid, "scenario_sha256": "0" * 64}).encode() + b"\n"
        )
        if path.suffix == ".gz":
            with gzip.open(path, "wb") as stream:
                stream.write(line)
        else:
            path.write_bytes(line)
    findings = public_replay_overlaps([plain, packed], PUBLIC_ONLY)
    assert findings == {str(plain): ["exam_split_id"], str(packed): ["exam_split_id"]}


def test_retirement_exempts_exact_bytes_but_never_an_active_exam_match(tmp_path):
    path = tmp_path / "retired.cbr.jsonl"
    sid, scenario_hash = "S-hidden-id-nominal-001", "1" * 64
    path.write_text(
        json.dumps({"type": "header", "scenario_id": sid, "scenario_sha256": scenario_hash}) + "\n"
    )
    retired = frozenset({hashlib.sha256(path.read_bytes()).hexdigest()})
    assert public_replay_overlaps([path], PUBLIC_ONLY, retired_replay_hashes=retired) == {}
    active = ExamIdentity(frozenset({sid}), frozenset({scenario_hash}), frozenset())
    assert public_replay_overlaps([path], active, retired_replay_hashes=retired) == {
        str(path): ["exam_scenario_id", "exam_scenario_sha256"]
    }
    path.write_bytes(path.read_bytes() + b"\n")
    assert public_replay_overlaps([path], PUBLIC_ONLY, retired_replay_hashes=retired) == {
        str(path): ["exam_split_id"]
    }
