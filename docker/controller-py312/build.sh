#!/usr/bin/env bash
# Build the controller image from a small staged context (the repository root holds a
# multi-hundred-MB .venv that must never be sent to the Docker daemon).
#
# Usage: docker/controller-py312/build.sh [tag]   (default tag: conveyorbench/controller-py312:0.1)
# It is heavy: on a shared host, run it at low priority with a memory limit.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
tag="${1:-conveyorbench/controller-py312:0.1}"
src="$repo/packages/conveyorbench/src/conveyorbench"

ctx="$(mktemp -d "${TMPDIR:-/tmp}/cb-controller-ctx.XXXXXX")"
trap 'rm -rf "$ctx"' EXIT

cp "$here/Dockerfile" "$here/requirements.txt" "$ctx/"
mkdir -p "$ctx/conveyorbench"
cp "$src/__init__.py" "$src/canon.py" "$src/rng.py" "$ctx/conveyorbench/"
for pkg in engine scenarios sdk; do
  mkdir -p "$ctx/conveyorbench/$pkg"
  find "$src/$pkg" -maxdepth 1 -name '*.py' -exec cp {} "$ctx/conveyorbench/$pkg/" \;
done
find "$ctx" -name '__pycache__' -type d -prune -exec rm -rf {} +

DOCKER_BUILDKIT=1 docker build --pull=false --tag "$tag" "$ctx"
docker image inspect --format 'built {{.Id}} size={{.Size}} bytes' "$tag"
