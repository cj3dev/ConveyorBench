#!/usr/bin/env bash
# One validity protocol, start to finish, once: draw -> witnesses (every day run twice) -> controls -> verdict.
# Usage: run_protocol.sh PROTOCOL_FILE RUNTIME_CHECKOUT PRIVATE_NEW_DIR PUBLIC_NEW_DIR WITNESS_DIR CONTROL_DIR [DRAW_LEDGER]
# Every protocol value (hashes, image, limits, workers, repeat sample) is read from PROTOCOL_FILE; none is written here.
# Archives are WITNESS_DIR/NAME-SHA256.tar or NAME.tar, and the same under CONTROL_DIR.
# DRAW_LEDGER defaults to DRAW-LEDGER.jsonl next to PRIVATE_NEW_DIR. It must outlive the private directory.
# Nothing is retried. A failed step is recorded and the verdict tool reports INCOMPLETE for missing or defective evidence.
# Exit status is the verdict's: 0 PASS, 1 FAIL, 2 INCOMPLETE or refused.
set -uo pipefail
umask 077
[ $# -ge 6 ] || { echo "usage: $0 PROTOCOL_FILE RUNTIME_CHECKOUT PRIVATE_NEW_DIR PUBLIC_NEW_DIR WITNESS_DIR CONTROL_DIR [DRAW_LEDGER]" >&2; exit 2; }
PROTO=$1 REPO=$2 PRIV=$3 PUB=$4 WIT=$5 CTL=$6
LEDGER=${7:-$(dirname -- "$PRIV")/DRAW-LEDGER.jsonl}
PY=${CB_PYTHON:-"$REPO/.venv/bin/python3"}
TOOL="$REPO/tools/validity/validity.py"
export PYTHONPATH="$REPO/packages/conveyorbench/src:$REPO/packages/cb-eval/src:$REPO/packages/cb-harness/src:$REPO/packages/cb-validator/src"

PLAN=$("$PY" -I -B "$TOOL" plan --protocol-file "$PROTO") || { echo "protocol definition refused" >&2; exit 2; }
IMAGE= LIMITS= WORKERS= DRAWN= CONTROL_REPEAT= PROTO_SHA= SPLITS=()
WITNESSES=() CONTROLS=()
declare -A PIN
while read -r kind a b; do
  case $kind in
    protocol_sha256) PROTO_SHA=$a ;;
    image) IMAGE=$a ;;
    limits) LIMITS=$a ;;
    workers) WORKERS=$a ;;
    drawn) DRAWN=$a ;;
    control_repeat) CONTROL_REPEAT=$a ;;
    splits) read -r -a SPLITS <<< "$a $b" ;;
    witness) WITNESSES+=("$a"); PIN[$a]=$b ;;
    control) CONTROLS+=("$a"); PIN[$a]=$b ;;
  esac
done <<< "$PLAN"

mkdir "$PUB" || exit 2
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$PUB/STEPS.log"; }
log "start head=$(git -C "$REPO" rev-parse HEAD) protocol_sha256=$PROTO_SHA cgroup=$(cut -d: -f3 /proc/self/cgroup)"
declare -A ARCHIVE
locate() {  # name directory: sets ARCHIVE[name] to the archive whose SHA-256 is the protocol's pin, or stops
  local name=$1 dir=$2 file
  for file in "$dir/$name-${PIN[$name]}.tar" "$dir/$name.tar"; do
    if [ -f "$file" ] && [ "$(sha256sum "$file" | cut -d' ' -f1)" = "${PIN[$name]}" ]; then ARCHIVE[$name]=$file; return; fi
  done
  log "archive missing or mismatched $name"; exit 2
}
for w in "${WITNESSES[@]}"; do locate "$w" "$WIT"; done
for c in "${CONTROLS[@]}"; do locate "$c" "$CTL"; done

"$PY" -I -B "$TOOL" draw --protocol-file "$PROTO" --repo "$REPO" --private "$PRIV" --ledger "$LEDGER" > "$PUB/draw.stdout" 2> "$PUB/draw.stderr"
rc=$?; log "draw exit=$rc"
[ $rc -eq 0 ] || exit 2
cp "$PRIV/DRAW-RECEIPT.json" "$PUB/DRAW-RECEIPT.json"
# The verdict is pinned to the receipt as published here, not to whatever the private directory holds seven hours later.
RECEIPT_SHA=$(sha256sum "$PUB/DRAW-RECEIPT.json" | cut -d' ' -f1)
log "receipt sha256=$RECEIPT_SHA"

DAYS=()
for s in "${SPLITS[@]}"; do DAYS+=("$PRIV/days/$s"); done
evaluate() {  # name determinism-sample
  log "eval $1 begin"
  # The evaluator must refuse an --out that already holds results (audit finding B-03); this script never reuses one.
  "$PY" -B -P -m cb_eval.cli run --submission "${ARCHIVE[$1]}" --scenarios "${DAYS[@]}" \
    --frozen-set "$PRIV/days/SCENARIO-HASHES.sha256" --secret-file "$PRIV/controller-seed.key" --image "$IMAGE" \
    --limits "$LIMITS" --workers "$WORKERS" --determinism-sample "$2" --out "$PRIV/eval-$1" \
    > "$PRIV/eval-$1.stdout" 2> "$PRIV/eval-$1.stderr"
  local rc=$?
  log "eval $1 exit=$rc"
  [ $rc -eq 0 ] || EVAL_FAILED="$EVAL_FAILED $1"
}
EVAL_FAILED=
for w in "${WITNESSES[@]}"; do evaluate "$w" "$DRAWN"; done
for c in "${CONTROLS[@]}"; do evaluate "$c" "$CONTROL_REPEAT"; done

args=()
for w in "${WITNESSES[@]}"; do args+=(--witness "$w=$PRIV/eval-$w"); done
for c in "${CONTROLS[@]}"; do args+=(--control "$c=$PRIV/eval-$c"); done
"$PY" -I -B "$TOOL" verdict --protocol-file "$PROTO" --protocol-sha256 "$PROTO_SHA" --receipt "$PRIV/DRAW-RECEIPT.json" \
  --receipt-sha256 "$RECEIPT_SHA" --ledger "$LEDGER" "${args[@]}" --out "$PUB/VERDICT.json" \
  > "$PUB/verdict.stdout" 2> "$PUB/verdict.stderr"
rc=$?
log "verdict exit=$rc"
if [ $rc -eq 0 ] && [ -n "$EVAL_FAILED" ]; then
  # Every evaluation of a clean protocol run exits 0. A PASS computed beside a failed evaluator run is not one.
  log "PASS refused: evaluator exited non-zero for$EVAL_FAILED"
  exit 2
fi
exit $rc
