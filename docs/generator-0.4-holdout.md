# Generator 0.4 public holdout protocol

Committed before any draw with this key. This is a fresh check of the publicly
calibrated 0.4 law, not a replacement result for the failed 0.3 holdout. The old
holdout remains consumed and was excluded from development.

## Frozen inputs

- Generator: `factorybench.scenarios/0.4`.
- Source commit: `0b0de8c1d207d3876a6952ef8bddd68e3da1b5e0`.
- Git tree for `packages/factorybench/src`:
  `0d0c2d409f1f8228c0b0e6b64031070881d34b8d`.
- Exact UTF-8 public key: `factorybench-generator-holdout-2026-10-29-v2`.
- Family: `SURGE`; splits: `dev` and `hidden-shift`, separately.
- Indices: **0 through 59 inclusive**, in order, for each split.
- Key label in scenario provenance: `public-holdout-04` (correction below).
- Ordinary deterministic acceptance: attempts 0 through 63. Every rejected
  candidate counts; no discarded index, substitute key, or selective rerun.

The coordinator records the actual checkout commit, source tree, protocol
commit/blob and audit-script SHA-256 before the first draw. Source must match
the frozen tree, and tracked files must be clean. Later documentation/test-only
commits may differ from the source commit above. Public controller diagnostic
results are already recorded in [the development record](generator-0.4.md).

## Gate and evidence

The gate is **rejected / all attempted candidates ≤20% in each split**,
without pooling. Use the exact integer comparison `5 * rejected <= attempted`.
Report counts, point rates and 95% Wilson intervals; the point estimate is the
gate. Category counts may overlap and must be labelled as such.

Retain a row for every candidate: split, index, attempt, rejection categories,
and for accepted days the canonical scenario hash and destination mix. Retain
all indices. Exhausted retries, unexpected construction errors, missing rows,
or changed source fail this run; they are not permission to skip a day.

The output is created exclusively and flushed after every row. Keep partial
outputs and diagnostics after interruption. A rerun to recover from a proven
infrastructure failure must preserve the first record and reproduce the same
frozen draws; it cannot change key, indices, source or acceptance criteria.

If either split fails, retain and report failure. Do not tune against these
holdout rows or select a replacement key. A new correction requires an explicit
new development protocol; this holdout then remains consumed.

## Scope of a pass

A pass permits preparation of the first binding private 0.4 candidate. It does
not qualify that exam, establish reference-controller success, prove a general
need for feedback, or demonstrate model discrimination. Private generation,
reference filtering and combined rejection rates remain separate, disclosed
quantities under spec 03. The generator-stage gate applies per family/split;
reference qualification retains its own rules. No paid model call is authorized
by this protocol.

## Input-label correction before the first draw

The initial execution at `b8eb803` stopped on the first input check: the label
`public-holdout-0.4` contains a dot, outside the generator's allowed key-ID
alphabet. No RNG was constructed and no day was drawn. The incomplete output
and traceback remain in `scratch/fb-finish-20261029/public-holdout-0.4.{jsonl,log}`.

The corrected label is `public-holdout-04`. Key IDs appear only in provenance;
the random stream depends on the unchanged key, split, family, index and retry.
This fixes the operator input, not the generator or the sampled distribution.
The original protocol is retained at `b8eb803`; this correction is committed
before the first actual draw. The resumed record uses a new output filename,
with the same key, indices, source and acceptance rule. The driver now validates
the label before opening its output.
