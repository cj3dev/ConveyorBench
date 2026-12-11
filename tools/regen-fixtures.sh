#!/usr/bin/env bash
# Regenerate every committed artefact that is DERIVED from the scenario generator, the engine or the
# replay format, deterministically from the sources in this checkout. Run it after a change to any of
# them (a generator version, the replay format id, a rule, a repository-wide rename), then commit.
#
#   tools/regen-fixtures.sh            # every step, in order
#   tools/regen-fixtures.sh STEP...    # only the named steps (names below)
#
# Steps, and what each one writes:
#   schema        packages/conveyorbench/src/conveyorbench/cli/replay-schema.json and
#                 scenarios/_schema.py (packaged subsets of the contract), viewer/src/replay/types.ts
#                 (npm run gen:types)
#   dev           scenarios/dev/*.json, MANIFEST.sha256, SCENARIO-HASHES.sha256 (public generator + key)
#   fingerprints  packages/conveyorbench/tests/engine/fingerprints.json (the frozen fixture scenarios
#                 under tests/engine/fixtures are inputs and are NOT regenerated)
#   synth         viewer/public/demo/synth-*.cbr.jsonl.gz, viewer/test-fixtures/synth-small-001.*
#   engine        viewer/public/demo/engine-*.cbr.jsonl.gz (each replay is recorded again: the scenario
#                 its current header names by canonical hash, the baseline its file name names) and the
#                 copies of them in viewer/test-fixtures/
#   aborted       viewer/test-fixtures/engine-aborted-*.cbr.jsonl.gz (tools/gen-aborted-fixtures.py)
#   gallery       viewer/public/demo/index.json: scenario, controller, thumb.replay_sha256 and record of
#                 every entry, read from the replay bytes. Pictures are NOT rendered here (that needs a
#                 browser: viewer/tools/gallery-cards.mjs); thumb.file, thumb.t and thumb.sha256 stay.
#   pins          viewer/test-fixtures/scorer-results.json (viewer/tools/score-engine-replays.py). It pins
#                 the validator's git tree, so packages/cb-validator/src must be committed and clean:
#                 on a dirty tree this step stops with a message; commit, then run `regen-fixtures.sh pins`.
#
# Not touched, on purpose: scenarios/retired/, scenarios/golden/ (hand-written), docs/validation/,
# docs/qualification-0.4*, viewer/public/demo/thumbs/ and
# viewer/docs/ (browser output: pictures and e2e verification records).
#
# Nothing here hard-codes a hash, a format id or a package name: scenarios are found by the hash in the
# replay being replaced, ids and versions come from the code, and the schema file, the engine package and
# the validator package are found by what they contain (so the script survives a rename of any of them;
# the names in this header are those at the time of writing). Environment: CB_PYTHON (a Python 3.12+ with pytest;
# default: .venv/bin/python3 of this checkout or of the main checkout of this worktree), node and
# viewer/node_modules (cd viewer && npm ci --no-audit --no-fund). It is heavy: on a shared host, run it
# at low priority with a memory limit.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${CB_PYTHON:-}"
if [ -z "$PYTHON" ]; then
  # In a linked worktree the virtualenv lives beside the main checkout's .git directory.
  common="$(git rev-parse --git-common-dir 2>/dev/null || true)"
  common="${common:+$(cd "$common" 2>/dev/null && pwd || true)}"
  for candidate in "$ROOT/.venv/bin/python3" "${common:+$(dirname -- "$common")/.venv/bin/python3}"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then PYTHON="$candidate"; break; fi
  done
fi
if [ -z "$PYTHON" ]; then
  echo "regen-fixtures: no Python found; set CB_PYTHON to a Python 3.12+ that has pytest" >&2
  exit 2
fi

# Found by content, not by name. Each pattern must match exactly one path.
only() {  # only LABEL PATH...: print the single existing path, or stop
  local label="$1"; shift
  local found=()
  local candidate
  for candidate in "$@"; do [ -e "$candidate" ] && found+=("$candidate"); done
  if [ "${#found[@]}" -ne 1 ]; then
    echo "regen-fixtures: expected exactly one $label, found ${#found[@]}: ${found[*]:-none}" >&2
    exit 2
  fi
  printf '%s\n' "${found[0]}"
}
SCHEMA="$(only "schema bundle (schemas/*.schema.json)" schemas/*.schema.json)"
ENGINE_PKG="$(dirname "$(dirname "$(only "engine package (packages/*/src/*/engine/replay.py)" packages/*/src/*/engine/replay.py)")")"
VALIDATOR_PKG="$(dirname "$(only "validator package (packages/*/src/*/resim.py)" packages/*/src/*/resim.py)")"
ENGINE_MOD="$(basename "$ENGINE_PKG")"
VALIDATOR_MOD="$(basename "$VALIDATOR_PKG")"
ENGINE_TESTS="$(dirname "$(dirname "$ENGINE_PKG")")/tests"
export CB_REGEN_SCHEMA="$SCHEMA" CB_REGEN_ENGINE_PKG="$ENGINE_PKG" CB_REGEN_ENGINE_MOD="$ENGINE_MOD"

export PYTHONPATH="$ROOT/$(dirname "$ENGINE_PKG"):$ROOT/$(dirname "$VALIDATOR_PKG")"
export PYTHONDONTWRITEBYTECODE=1
py() { "$PYTHON" -B "$@"; }

resolved="$(py -c "import $ENGINE_MOD, $VALIDATOR_MOD; print($ENGINE_MOD.__file__); print($VALIDATOR_MOD.__file__)")"
case "$resolved" in
  *"$ROOT/$ENGINE_PKG/"*"$ROOT/$VALIDATOR_PKG/"*) ;;
  *) echo "regen-fixtures: Python does not import this checkout's packages:" >&2; echo "$resolved" >&2; exit 2 ;;
esac

ALL_STEPS="schema dev fingerprints synth engine aborted gallery pins"
STEPS="${*:-$ALL_STEPS}"
for name in $STEPS; do
  case " $ALL_STEPS " in *" $name "*) ;; *) echo "regen-fixtures: unknown step '$name' (steps: $ALL_STEPS)" >&2; exit 2 ;; esac
done
wanted() { case " $STEPS " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
say() { printf '\n== %s ==\n' "$1"; }
need_node_modules() {
  if [ ! -d "$ROOT/viewer/node_modules" ]; then
    echo "regen-fixtures: viewer/node_modules is missing: cd viewer && npm ci --no-audit --no-fund" >&2
    exit 2
  fi
}

# ---------------------------------------------------------------------------------------------- schema
if wanted schema; then
  say "schema: packaged schema subsets and generated TypeScript types"
  py - <<'PY'
import json
import os
import re
from pathlib import Path

authoritative = json.loads(Path(os.environ["CB_REGEN_SCHEMA"]).read_text(encoding="utf-8"))["$defs"]
package = Path(os.environ["CB_REGEN_ENGINE_PKG"])


def reachable_from(entry: str) -> dict:
    """Every definition reachable from `entry`, recomputed so a new definition is picked up."""
    found, todo = set(), [entry]
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found.add(name)
        stack = [authoritative[name]]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                ref = node.get("$ref")
                if isinstance(ref, str):
                    todo.append(ref.rsplit("/", 1)[-1])
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    return {name: authoritative[name] for name in sorted(found)}


def compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


# 1. The CLI reader's subset: everything a replay record can contain.
replay_subset = reachable_from("ReplayRecord")
packaged = package / "cli" / "replay-schema.json"
packaged.write_text(compact({"$defs": replay_subset}) + "\n", encoding="utf-8")
print(f"wrote {packaged} ({len(replay_subset)} definitions)")

# 2. The scenario checker's snapshot: the JSON literal between r\"\"\" and \"\"\" in scenarios/_schema.py.
snapshot = package / "scenarios" / "_schema.py"
source = snapshot.read_text(encoding="utf-8")
scenario_subset = reachable_from("Scenario")
body = compact(scenario_subset)
if '\"\"\"' in body:
    raise SystemExit("the scenario schema contains a triple quote; _schema.py cannot hold it as a raw literal")
updated, count = re.subn(r'(?s)(DEFS = json\.loads\(\n    r\"\"\").*?(\"\"\"\n\))', lambda m: m.group(1) + body + m.group(2), source)
if count != 1:
    raise SystemExit(f"{snapshot}: the DEFS literal was not found exactly once")
snapshot.write_text(updated, encoding="utf-8")
print(f"wrote {snapshot} ({len(scenario_subset)} definitions, {'changed' if updated != source else 'unchanged'})")
PY
  need_node_modules
  (cd viewer && npm run -s gen:types)
fi

# ------------------------------------------------------------------------------------------------- dev
if wanted dev; then
  say "dev: the 24 public practice days"
  py - <<'PY'
import importlib
import os

engine = os.environ["CB_REGEN_ENGINE_MOD"]
paths = importlib.import_module(f"{engine}.scenarios.devset").write_dev_set("scenarios/dev")
version = importlib.import_module(f"{engine}.scenarios.generate").GENERATOR_VERSION
print(f"wrote {len(paths)} scenarios with {version}, MANIFEST.sha256 and SCENARIO-HASHES.sha256")
PY
fi

# ---------------------------------------------------------------------------------------- fingerprints
if wanted fingerprints; then
  say "fingerprints: engine replay and observation baseline"
  baseline="$ENGINE_TESTS/engine/fingerprints.json"
  # The tool refuses to overwrite a baseline; removing it is the explicit step.
  mv "$baseline" "$baseline.previous"
  if (cd "$ENGINE_TESTS/engine" && py test_fingerprints.py write-baseline); then
    py - "$baseline" <<'PY'
import json
import sys

new = json.load(open(sys.argv[1]))
old = json.load(open(sys.argv[1] + ".previous"))
changed = [f"{name}/{mode}/{key}" for name in new for mode in new[name] for key in new[name][mode]
           if old.get(name, {}).get(mode, {}).get(key) != new[name][mode][key]]
kinds = sorted({c.rsplit("/", 1)[1] for c in changed})
print(f"{len(changed)} of {sum(len(m) for s in new.values() for m in s.values())} values changed; kinds: {kinds}")
if "observations_sha256" in kinds or "ticks" in kinds:
    print("NOTE: observations or tick counts changed: this is a change of engine behaviour, not only of the "
          "replay format. Review it before committing.")
PY
    rm -f "$baseline.previous"
  else
    mv "$baseline.previous" "$baseline"
    echo "regen-fixtures: the fingerprint baseline could not be written; the previous one was restored" >&2
    exit 1
  fi
fi

# ----------------------------------------------------------------------------------------------- synth
if wanted synth; then
  say "synth: the viewer's synthetic replays"
  (cd viewer && node tools/synth-replay.mjs --all)
fi

# ---------------------------------------------------------------------------------------------- engine
if wanted engine; then
  say "engine: gallery replays recorded again by the engine"
  py - "$PYTHON" <<'PY'
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

python = sys.argv[1]
demo = Path("viewer/public/demo")
fixtures = Path("viewer/test-fixtures")
baselines = Path(os.environ["CB_REGEN_ENGINE_PKG"]) / "baselines"
names = sorted((p.name for p in baselines.iterdir() if (p / "SUBMISSION.toml").is_file()), key=len, reverse=True)


def canonical_sha256(value) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def header_of(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.loads(stream.readline())


def scenario_for(header: dict) -> Path:
    """The exact input of the replay being replaced: matched by canonical hash, never by id alone."""
    candidates = sorted(Path("scenarios/retired").rglob("*.json")) + sorted(Path("scenarios/dev").glob("*.json"))
    for candidate in candidates:
        raw = json.loads(candidate.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and canonical_sha256(raw) == header["scenario_sha256"]:
            return candidate
    raise SystemExit(f"no scenario file has the canonical hash named by the replay of {header['scenario_id']}")


index = json.loads((demo / "index.json").read_text(encoding="utf-8"))
for entry in index["replays"]:
    name = entry["file"]
    if not name.startswith("engine-"):
        continue
    stem = name.removesuffix(".cbr.jsonl.gz")
    baseline = next((b for b in names if stem.endswith("-" + b)), None)
    if baseline is None:
        raise SystemExit(f"{name}: the file name does not end in a baseline name ({', '.join(names)})")
    scenario = scenario_for(header_of(demo / name))
    with tempfile.TemporaryDirectory(prefix="cb-regen-") as scratch:
        out = Path(scratch) / name
        done = subprocess.run(
            [python, "-B", "-m", os.environ["CB_REGEN_ENGINE_MOD"] + ".cli", "run", str(scenario.resolve()),
             "--controller", str((baselines / baseline).resolve()), "--replay", str(out), "--json"],
            capture_output=True, text=True, check=False, cwd=scratch,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            result = json.loads(done.stdout)
        except ValueError:
            raise SystemExit(f"{name}: cb run failed (exit {done.returncode}):\n{done.stderr[-2000:]}") from None
        # Exit 1 only means the day was not a success; the gallery shows failing runs on purpose.
        if result.get("status") != "OK" or result.get("validator_errors") or not out.is_file():
            raise SystemExit(f"{name}: status {result.get('status')}, validator errors {result.get('validator_errors')}")
        shutil.copyfile(out, demo / name)
    verdict = "success" if result.get("success") else "FAIL " + ",".join(result.get("failed_objectives", []))
    print(f"{name}: {scenario} + {baseline}: {verdict}, fingerprint {result['fingerprint'][:16]}")
    if (fixtures / name).is_file():
        shutil.copyfile(demo / name, fixtures / name)
        print(f"  copied to {fixtures / name}")
PY
fi

# --------------------------------------------------------------------------------------------- aborted
if wanted aborted; then
  say "aborted: genuine engine aborts for the viewer's tests"
  scenario="$(py - <<'PY'
import gzip
import hashlib
import json
from pathlib import Path

found = sorted(Path("viewer/test-fixtures").glob("engine-aborted-*.cbr.jsonl.gz"))
if not found:
    raise SystemExit("no engine-aborted-*.cbr.jsonl.gz fixture to regenerate")
headers = []
for path in found:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        headers.append(json.loads(stream.readline()))
wanted = {h["scenario_sha256"] for h in headers}
if len(wanted) != 1:
    raise SystemExit("the aborted fixtures name different scenarios; regenerate them one scenario at a time")
for candidate in sorted(Path("scenarios/retired").rglob("*.json")) + sorted(Path("scenarios/dev").glob("*.json")):
    raw = json.loads(candidate.read_text(encoding="utf-8"))
    text = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    if hashlib.sha256(text.encode("utf-8")).hexdigest() in wanted:
        print(candidate.resolve())
        break
else:
    raise SystemExit("no scenario file has the canonical hash named by the aborted fixtures")
PY
)"
  py viewer/tools/gen-aborted-fixtures.py "$scenario" viewer/test-fixtures
fi

# --------------------------------------------------------------------------------------------- gallery
if wanted gallery; then
  say "gallery: index data read from the replay bytes (pictures are kept)"
  py - <<'PY'
import gzip
import hashlib
import json
from pathlib import Path

demo = Path("viewer/public/demo")
path = demo / "index.json"
index = json.loads(path.read_text(encoding="utf-8"))
for entry in index["replays"]:
    data = (demo / entry["file"]).read_bytes()
    header = json.loads(gzip.decompress(data).split(b"\n", 1)[0])
    before = (entry.get("scenario"), entry.get("controller"), entry.get("thumb", {}).get("replay_sha256"))
    entry["scenario"] = header["scenario_id"]
    entry["controller"] = header["controller"]["name"]
    if "thumb" in entry:
        # The picture shows tick thumb.t of this run. It is not rendered again here; re-render with
        # viewer/tools/gallery-cards.mjs (needs a browser) whenever the recorded ticks themselves change.
        entry["thumb"]["replay_sha256"] = hashlib.sha256(data).hexdigest()
    # What the viewer compares a loaded replay with before it says "Matches the gallery record": the
    # file's bytes and its text (a server may hand the page the decompressed text only).
    before += (entry.get("record"),)
    entry["record"] = {"sha256": hashlib.sha256(data).hexdigest(), "content_sha256": hashlib.sha256(gzip.decompress(data)).hexdigest()}
    after = (entry["scenario"], entry["controller"], entry.get("thumb", {}).get("replay_sha256"), entry["record"])
    print(f"{entry['file']}: {'updated' if after != before else 'unchanged'}")
path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
PY
fi

# ------------------------------------------------------------------------------------------------ pins
if wanted pins; then
  say "pins: the independent validator's Result for every engine replay"
  if [ -n "$(git -c core.filemode=true status --porcelain --ignored=matching -- "$VALIDATOR_PKG" | grep -v __pycache__ || true)" ]; then
    echo "regen-fixtures: $VALIDATOR_PKG has uncommitted changes. The pins name the validator's" >&2
    echo "git tree, so commit first, then run: tools/regen-fixtures.sh pins" >&2
    exit 3
  fi
  py viewer/tools/score-engine-replays.py "$PYTHON" scenarios/dev
fi

say "done: $STEPS"
git status --short -- scenarios "$ENGINE_PKG" "$ENGINE_TESTS/engine/fingerprints.json" viewer/src/replay/types.ts \
  viewer/public/demo viewer/test-fixtures | sed 's/^/  /' || true
