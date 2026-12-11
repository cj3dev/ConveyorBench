#!/usr/bin/env bash
# Build the agent image from a small staged context (never the repository root: its .venv is
# hundreds of MB and must not reach the Docker daemon).
#
# Usage: docker/agent/build.sh [tag]        (default tag: conveyorbench/agent:0.1)
# It is heavy: on a shared host, run it at low priority with a memory limit.
# Needs network at build time (Node tarball, npm registry); the image itself needs none.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
tag="${1:-conveyorbench/agent:0.1}"
python="${PYTHON:-$repo/.venv/bin/python}"
if [[ ! -x "$python" ]]; then python="python3"; fi

ctx="$(mktemp -d "${TMPDIR:-/tmp}/cb-agent-ctx.XXXXXX")"
trap 'rm -rf "$ctx"' EXIT

cp "$here/Dockerfile" "$ctx/"
cp "$repo/docker/controller-py312/requirements.txt" "$ctx/requirements.txt"
mkdir -p "$ctx/cli" "$ctx/lib" "$ctx/bin"
cp "$here/cli/package.json" "$here/cli/package-lock.json" "$ctx/cli/"

# Public dev kit sources only (no tests, no evaluator, no gateway).
cp -R "$repo/packages/conveyorbench/src/conveyorbench" "$ctx/lib/conveyorbench"
cp -R "$repo/packages/cb-validator/src/cb_validator" "$ctx/lib/cb_validator"
find "$ctx/lib" -name '__pycache__' -type d -prune -exec rm -rf {} +

# Container-side scripts. cb_taskpack.py is the host's hashing/assembly module, byte-identical.
cp "$here/bin/cb-attempt-init.py" "$here/bin/cb-fake-agent.py" "$ctx/bin/"
cp "$repo/packages/cb-harness/src/cb_harness/attempt/taskpack.py" "$ctx/bin/cb_taskpack.py"
cat > "$ctx/bin/cb" <<'EOF'
#!/bin/sh
exec python3 -P -s -c 'import sys; from conveyorbench.cli.main import main; sys.exit(main())' "$@"
EOF

# The /work template (task/README.md assembly table) and its hash, bound into the image label.
PYTHONPATH="$repo/packages/cb-harness/src" "$python" -m cb_harness.attempt.taskpack assemble \
  --repo "$repo" --out "$ctx/work-template" > "$ctx/pack.txt"
pack_sha="$(cut -d' ' -f1 "$ctx/pack.txt")"
commit="$(git -C "$repo" rev-parse HEAD 2>/dev/null || echo unknown)"
dirty="false"
if [[ -n "$(git -C "$repo" status --porcelain --untracked-files=no 2>/dev/null)" ]]; then dirty="true"; fi

DOCKER_BUILDKIT=1 docker build --pull=false --tag "$tag" \
  --build-arg "TASK_PACK_SHA256=$pack_sha" \
  --build-arg "REPO_COMMIT=$commit" \
  --build-arg "WORKTREE_DIRTY=$dirty" \
  "$ctx"
docker image inspect --format 'built {{.Id}} size={{.Size}} bytes task_pack={{index .Config.Labels "org.conveyorbench.task_pack_sha256"}}' "$tag"
