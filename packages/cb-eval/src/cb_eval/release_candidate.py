"""Prepare a private, unqualified exam once; never overwrite or print its contents.

Operator utility, not a publication command. Reference and baseline evaluation
must qualify the candidate separately. Only public generator checks filter draws.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import subprocess
from collections.abc import Sequence
from pathlib import Path

from conveyorbench.canon import canonical_hash, canonical_json
from conveyorbench.scenarios.generate import GENERATOR_VERSION, generate

from .candidate_registry import (
    REVISION,
    RevisionAuthorization,
    RevisionRefused,
    load_revision_authorization,
    reserve_candidate,
)
from .evidence import code_identities
from .release import (
    exam_identity,
    public_replay_overlaps,
    public_scenario_overlaps,
    retired_replay_hashes,
    set_text,
)


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def prepare_candidate(
    out: Path,
    *,
    public_root: Path,
    key_id: str,
    public_replays: Sequence[Path] = (),
    revision: RevisionAuthorization | None = None,
) -> dict:
    """Write 90 ID + 30 shift days privately. Return aggregate preparation facts only.

    ``revision`` admits the one owner-approved 0.4-q2 candidate; it is consumed once the
    ledger accepts it, whatever happens afterwards.
    """
    out, public_root = out.resolve(), public_root.resolve()
    listed = subprocess.run(
        ["git", "-C", str(public_root), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    roots = [
        Path(line.removeprefix("worktree ")).resolve()
        for line in listed.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    if not roots or not (public_root / "scenarios/dev").is_dir():
        raise ValueError("public root must be the benchmark checkout with its practice scenarios")
    if any(out.is_relative_to(root) or root.is_relative_to(out) for root in roots):
        raise ValueError("private candidate must be outside the public repository")
    if not out.parent.is_dir():
        raise ValueError("private parent directory must already exist")
    if out.exists():
        raise FileExistsError("candidate already exists")
    source = code_identities()["engine"]["source_sha256"]
    with reserve_candidate(out, GENERATOR_VERSION, revision=revision, source=source):
        # Exclusive creation prevents accidental regeneration after seeing scores.
        out.mkdir(mode=0o700)
        _write(out / "QUALIFICATION-STATUS.txt", b"UNQUALIFIED: reference and baseline gates not run.\n")
        keys = out / "keys"
        keys.mkdir(mode=0o700)
        generation_key = secrets.token_hex(32).encode("ascii")
        controller_key = secrets.token_hex(32).encode("ascii")
        _write(keys / "generation.key", generation_key)
        _write(keys / "controller-seed.key", controller_key)
        commits = (
            f"{hashlib.sha256(generation_key).hexdigest()}  generation.key\n"
            f"{hashlib.sha256(controller_key).hexdigest()}  controller-seed.key\n"
        )
        _write(out / "KEY-COMMITMENTS.sha256", commits.encode("ascii"))
        _write(out / "GENERATOR.txt", f"{GENERATOR_VERSION}\nengine_source_sha256={source}\n".encode("ascii"))
    scenarios, hashes, files, counts = [], {}, [], {}
    for split, size in (("hidden-id", 30), ("hidden-shift", 10)):
        folder = out / split
        folder.mkdir(mode=0o700)
        for family in ("NOMINAL", "SURGE", "DISRUPT"):
            rejected = 0
            for index in range(1, size + 1):
                raw = generate(family, key=generation_key, key_id=key_id, index=index, split=split)
                rejected += raw["provenance"]["params"]["generation_attempt"]
                path = folder / f"{raw['id']}.json"
                _write(path, canonical_json(raw) + b"\n")
                hashes[raw["id"]] = canonical_hash(raw)
                files.append(path)
                scenarios.append(raw)
            counts[f"{split}:{family}"] = {"accepted": size, "rejected": rejected}
    frozen = set_text(hashes).encode("ascii")
    _write(out / "SCENARIO-HASHES.sha256", frozen)
    _write(
        out / "MANIFEST.sha256",
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(out).as_posix()}\n"
            for path in sorted(files)
        ).encode("ascii"),
    )
    _write(
        out / "REJECTIONS.tsv",
        (
            "split_family\taccepted\trejected\n"
            + "".join(
                f"{group}\t{row['accepted']}\t{row['rejected']}\n" for group, row in sorted(counts.items())
            )
        ).encode("ascii"),
    )
    replay_paths = list(public_root.rglob("*.cbr.jsonl.gz")) + list(public_root.rglob("*.cbr.jsonl"))
    replay_paths += list(public_replays)
    retired = retired_replay_hashes(public_root / "scenarios/retired/REPLAYS.sha256")
    exam = exam_identity(scenarios=scenarios)
    overlaps = public_replay_overlaps(replay_paths, exam, retired_replay_hashes=retired)
    public_scenarios = [
        path for area in ("dev", "retired") for path in (public_root / "scenarios" / area).rglob("*.json")
    ]
    overlaps.update(public_scenario_overlaps(public_scenarios, exam))
    if overlaps:
        # Paths/reasons stay in the private candidate; never print exam contents.
        _write(out / "OVERLAP-FAILURES.txt", "\n".join(sorted(overlaps)).encode("utf-8"))
        raise ValueError("public replay overlap check failed; candidate remains unqualified")
    if any(row["rejected"] * 5 > row["accepted"] + row["rejected"] for row in counts.values()):
        raise ValueError("generator rejection rate exceeds 20 percent; revise generator before qualification")
    return {
        "scenarios": len(scenarios),
        "scenario_set_sha256": hashlib.sha256(frozen).hexdigest(),
        "rejections": counts,
        "qualified": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--public-root", required=True, type=Path)
    parser.add_argument("--key-id", required=True)
    parser.add_argument("--public-replay", action="append", default=[], type=Path)
    parser.add_argument(
        "--revision-receipt",
        type=Path,
        help=f"authorization receipt for the one {REVISION} revision (requires its hash)",
    )
    parser.add_argument("--revision-receipt-sha256", help="pinned SHA-256 of the receipt file")
    args = parser.parse_args(argv)
    if (args.revision_receipt is None) != (args.revision_receipt_sha256 is None):
        parser.error("--revision-receipt and --revision-receipt-sha256 must be given together")
    revising = args.revision_receipt is not None
    try:
        revision = (
            load_revision_authorization(args.revision_receipt, args.revision_receipt_sha256)
            if revising
            else None
        )
        result = prepare_candidate(
            args.out,
            public_root=args.public_root,
            key_id=args.key_id,
            public_replays=args.public_replay,
            revision=revision,
        )
    except RevisionRefused as refusal:
        # Ledger opening can create an empty file or normalize its permissions.
        # No candidate, keys, draws or ledger rows are created by a refusal.
        parser.exit(2, f"Revision refused; no candidate, keys, draws or ledger rows created: {refusal}\n")
    except Exception:  # noqa: BLE001 -- public CLI boundary must redact all private failure details
        # Unexpected generator failures can contain hidden IDs or event details too.
        # The public CLI must not expose their message or traceback.
        parser.exit(
            2,
            "Candidate not prepared; any created candidate remains unqualified. "
            "Check operator inputs and, if created, the private candidate directory."
            + (f" The {REVISION} revision may be consumed; do not retry it.\n" if revising else "\n"),
        )
    print(f"Prepared {result['scenarios']} private scenarios; UNQUALIFIED. No scores or secrets printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
