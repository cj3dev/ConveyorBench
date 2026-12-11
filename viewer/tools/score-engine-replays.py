#!/usr/bin/env python3
"""Score the viewer's engine replays with the independent validator and pin the outputs.

Writes test-fixtures/scorer-results.json: for every engine replay (public/demo/engine-*.cbr.jsonl.gz listed in
public/demo/index.json, plus test-fixtures/engine-aborted-*.cbr.jsonl.gz) the exact Result printed by
`python -m cb_validator SCENARIO.json REPLAY`. e2e/run.mjs compares the rendered summary card with these Results.
It trusts a pin only if it belongs to the replay bytes it compares with (replay hash, footer fingerprint, scenario
hash) and to the validator source tree in use: the pins carry the git tree id of the validator package, a digest of
its source tree (source_digest below) and the commit it was scored at (informational), and the browser harness
recomputes the digest and reads the tree id from CB_VALIDATOR_SRC (default packages/cb-validator/src/cb_validator).
The tree id is content-addressed: commits elsewhere in the repository, rebases and squash merges leave it unchanged,
so pins committed next to the validator stay valid, while any change to the package makes every pin stale until this
tool is re-run.

Nothing is written from a validator tree whose revision cannot be reproduced: the tree must be a git checkout with no
modified, untracked or ignored files (apart from __pycache__) and no symlinks, and it must not change while scoring.
The digest covers the source, so the scorer must run exactly that source: it runs from a copy of the digested files
without any bytecode cache (`python -B` still READS an existing __pycache__, which a stale or planted .pyc can use
under a digest that describes newer source), from an empty working directory, with PYTHONPYCACHEPREFIX pointing at an
empty temporary directory, and the tool checks that the interpreter really imported the copy.
The scenario is matched by the replay header's scenario_id and its canonical SHA-256 must equal the header's
scenario_sha256 (the scenarios are the public dev scenarios, read-only). Standard library only; the validator runs as
a subprocess of VALIDATOR_PYTHON, never imported here. To score with a particular checkout, put its
packages/cb-validator/src on PYTHONPATH. Usage:

    tools/score-engine-replays.py VALIDATOR_PYTHON SCENARIO_DIR [OUT.json]
"""

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def canonical_sha256(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def header_and_footer(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        lines = [line for line in stream.read().split("\n") if line]
    return json.loads(lines[0]), json.loads(lines[-1])


def git(directory, *args):
    try:
        done = subprocess.run(
            ["git", "-C", str(directory), *args], capture_output=True, text=True, check=True
        )
        return done.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


DIGEST_ALGORITHM = (
    "SHA-256 over the sorted lines 'relative/path NUL sha256(file bytes) LF' of every file under the cb_validator "
    "package directory (__pycache__ and *.pyc skipped, symlinks refused); source_digest() here and sourceDigest() in "
    "e2e/shell-gaps.mjs are the same algorithm"
)


def source_digest(directory):
    """(digest, file count) of a validator source tree, as described by DIGEST_ALGORITHM."""
    entries = []
    for current, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in [*dirs, *names]:  # a symlinked directory is listed in dirs and not followed
            if (Path(current) / name).is_symlink():
                raise SystemExit(f"refusing to pin: symlink in the validator source: {Path(current) / name}")
        for name in names:
            if not name.endswith(".pyc"):
                path = Path(current) / name
                entries.append(
                    (path.relative_to(directory).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
                )
    entries.sort(key=lambda entry: entry[0].encode("utf-8"))
    digest = hashlib.sha256()
    for relative, sha in entries:
        digest.update(f"{relative}\0{sha}\n".encode())
    return digest.hexdigest(), len(entries)


def isolated_env(scratch):
    """Environment for running the validator: the isolated copy first on PYTHONPATH, bytecode neither read nor written."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(part for part in (str(scratch), env.get("PYTHONPATH")) if part)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # An empty directory: Python looks for cached .pyc files here instead of in the source tree's __pycache__.
    env["PYTHONPYCACHEPREFIX"] = str(scratch / "pycache-prefix")
    return env


def run_isolated(python, scratch, args):
    """Run VALIDATOR_PYTHON with ARGS from the empty scratch directory against the isolated copy in it."""
    (scratch / "pycache-prefix").mkdir(exist_ok=True)
    return subprocess.run(
        [python, "-B", *args],
        cwd=scratch,
        env=isolated_env(scratch),
        capture_output=True,
        text=True,
        check=False,
    )


def isolated_copy(source_dir, scratch):
    """Copy a digested validator source tree to scratch/<package> without bytecode caches; the copy must have the same digest."""
    expected, _ = source_digest(source_dir)  # also refuses symlinks, which a copy would silently flatten
    copy = scratch / source_dir.name
    shutil.copytree(source_dir, copy, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if source_digest(copy)[0] != expected:
        raise SystemExit("refusing to score: the isolated copy differs from the digested validator source")
    return copy


def validator_provenance(python, scratch):
    """(source directory, provenance) of the validator VALIDATOR_PYTHON imports; refuses a tree that cannot be reproduced."""
    probe_env = dict(
        os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPYCACHEPREFIX=str(scratch / "pycache-probe")
    )
    shown = subprocess.run(
        [
            python,
            "-B",
            "-c",
            "import cb_validator, sys; print(cb_validator.__file__); print(sys.version.split()[0])",
        ],
        cwd=scratch,
        env=probe_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    module_dir = Path(shown[0]).resolve().parent
    commit = git(module_dir, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit(
            f"refusing to pin: {module_dir} is not in a git checkout (unknown validator revision)"
        )
    tree = git(module_dir, "rev-parse", "HEAD:./")
    if not re.fullmatch(r"[0-9a-f]{40}", tree):
        raise SystemExit(f"refusing to pin: {module_dir} is not committed at HEAD (unknown validator tree)")
    changed = [
        line
        # core.filemode forced on: a repository that ignores the executable bit must not hide a mode change.
        for line in git(
            module_dir, "-c", "core.filemode=true", "status", "--porcelain", "--ignored=matching", "--", "."
        ).splitlines()
        if "__pycache__" not in line
    ]
    if changed:
        raise SystemExit(
            "refusing to pin: modified, untracked or ignored files in the validator source:\n  "
            + "\n  ".join(changed)
        )
    digest, files = source_digest(module_dir)
    return module_dir, {
        "module": "cb_validator",
        "git_commit": commit,
        "git_tree": tree,
        "uncommitted_changes": False,
        "source_path": git(module_dir, "rev-parse", "--show-prefix").rstrip("/"),
        "source_digest": digest,
        "source_files": files,
        "source_digest_algorithm": DIGEST_ALGORITHM,
        "python": shown[1],
    }


def replay_paths():
    index = json.loads((ROOT / "public/demo/index.json").read_text(encoding="utf-8"))
    demo = [
        ROOT / "public/demo" / entry["file"]
        for entry in index["replays"]
        if entry["file"].startswith("engine-")
    ]
    return demo + sorted((ROOT / "test-fixtures").glob("engine-aborted-*.cbr.jsonl.gz"))


def find_scenario(scenario_dir, header):
    # A historical replay may share an ID with a corrected practice day. Only
    # the full canonical hash identifies its exact input; never fall back to ID.
    candidates = sorted(scenario_dir.glob("*.json"))
    candidates += sorted((scenario_dir.parent / "retired").rglob("*.json"))
    matched_id = False
    for candidate in candidates:
        raw = json.loads(candidate.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("id") == header["scenario_id"]:
            matched_id = True
            if canonical_sha256(raw) == header["scenario_sha256"]:
                return candidate, raw
    if matched_id:
        raise SystemExit(f"{header['scenario_id']}: no exact canonical SHA-256 match for replay header")
    raise SystemExit(f"no scenario with id {header['scenario_id']} in {scenario_dir}")


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__, file=sys.stderr)
        return 2
    python, scenario_dir = argv[1], Path(argv[2]).resolve()
    out = Path(argv[3]) if len(argv) == 4 else ROOT / "test-fixtures/scorer-results.json"
    with tempfile.TemporaryDirectory(prefix="cb-score-") as scratch_name:
        scratch = Path(scratch_name).resolve()
        module_dir, validator = validator_provenance(python, scratch)
        copy = isolated_copy(module_dir, scratch)
        located = run_isolated(python, scratch, ["-c", "import cb_validator; print(cb_validator.__file__)"])
        if Path(located.stdout.strip()).resolve().parent != copy:
            raise SystemExit(
                f"refusing to score: the interpreter did not import the isolated copy ({located.stdout.strip()})"
            )
        print(
            f"validator tree {validator['git_tree'][:9]} (commit {validator['git_commit'][:9]}), "
            f"source digest {validator['source_digest'][:12]} "
            f"({validator['source_files']} files), scored from an isolated copy"
        )
        results = {}
        for replay in replay_paths():
            header, footer = header_and_footer(replay)
            scenario_path, _ = find_scenario(scenario_dir, header)
            done = run_isolated(python, scratch, ["-m", "cb_validator", str(scenario_path), str(replay)])
            result = json.loads(done.stdout)  # a non-zero exit (validator errors) is recorded, not fatal
            if result["fingerprint"] != footer["fingerprint"]:
                raise SystemExit(f"{replay.name}: scorer fingerprint differs from the replay footer's")
            key = replay.name
            results[key] = {
                "path": str(replay.relative_to(ROOT)),
                "replay_sha256": hashlib.sha256(replay.read_bytes()).hexdigest(),
                "scenario_file": scenario_path.name,
                "scenario_file_sha256": hashlib.sha256(scenario_path.read_bytes()).hexdigest(),
                "scenario_sha256": header["scenario_sha256"],
                "command": f"python -m cb_validator {scenario_path.name} {replay.relative_to(ROOT)}",
                "exit_code": done.returncode,
                "result": result,
            }
            verdict = "success" if result["success"] else "FAIL " + ",".join(result["failed_objectives"])
            print(
                f"{key}: exit {done.returncode}, {verdict}, validator_errors={len(result['validator_errors'])}"
            )
        if (
            source_digest(module_dir)[0] != validator["source_digest"]
            or source_digest(copy)[0] != validator["source_digest"]
        ):
            raise SystemExit("the validator source changed while scoring; nothing written")
    document = {
        "note": "Pinned outputs of the independent validator for the viewer's engine replays; see tools/score-engine-replays.py.",
        "validator": validator,
        "replays": results,
    }
    out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
