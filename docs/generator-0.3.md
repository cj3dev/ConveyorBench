# Generator 0.3 candidate and public holdout commitment

**Status, 2026-10-29:** the committed holdout failed. CJ subsequently retained
the strict generator-stage 20% gate and directed another correction with a
difficulty recheck. The original protocol and failed result below are retained
as historical evidence. The holdout is consumed, not development data for the
next correction. Reference filtering remains a separate gate; combined
pipeline rejection is reported without a new combined 20% threshold.

Generator `factorybench.scenarios/0.3` corrects SURGE destination assignment.
Draw and normalize the destination shares exactly as in 0.2, then assign the
sorted shares to destinations sorted by increasing `C_d / p_d`: summed chute
capacity divided by the initial truck period. Compare ratios by integer
cross-products; equal ratios take increasing shares in destination list order.
Keep destination list order for subsequent weighted sampling. This uses no new
random draws, fitted constants, rejection loop, or changes to objectives,
design guards, surge budget `U`, windows, or hot-dock allocation.

This pairing minimizes the largest mean destination load relative to service
capacity for the drawn share multiset. For shares `x <= y` and service capacities
`a <= b`, assigning `(x,y)` to `(a,b)` has maximum relative load no greater than
the crossed assignment: both `x/a` and `y/b` are at most `y/a`. Repeatedly
uncrossing inverted pairs gives the sorted assignment. It reduces avoidable
bin pressure; it does not prove realized storage or deadline feasibility.
The public forecast discloses the resulting correlation with service capacity.

The RNG namespace remains `factorybench/0.1`. For the **same candidate attempt**,
the share multiset, random draws, layout, truck schedule, arrival times/docks,
item IDs, hazmat/weight attributes and pre-top-up priority draws are preserved.
This is **not** merely relabelling destinations: weighted-sampling interval
boundaries move, and destination-specific transit and truck schedules change
bookings and horizon eligibility. Priority top-ups can consequently differ.
Guard outcomes and the accepted attempt can also differ; invariants for a
single attempt do not imply equal accepted-day arrivals across versions.
NOMINAL and DISRUPT operating inputs stay unchanged; their provenance and
canonical hashes change. The retired generator 0.1 gallery is preserved.

## Frozen public validation protocol

This protocol is committed **before the public holdout is run**. Generator 0.3
is unqualified; this document records a plan, not results. The coordinator runs
calibration, holdout and engine checks; implementation tests do not consume the
holdout. No private keys, scenarios or reference-controller source inform this
change.

1. **Calibration, before holdout:** SURGE, indices **1 through 30 inclusive**
   for both `dev` and `hidden-shift`, using the existing public keys
   `factorybench-public-dev-key-2026.1` and
   `factorybench-rejection-audit-public-v1`. Compare 0.2 and 0.3 rejection
   counts and categories. These samples are calibration data, not holdout.
   Public safe-static and naive challenge checks remain separate from generator
   rejection and from reference qualification.
2. **Freeze:** record the exact generator source commit and protocol commit
   before starting holdout. There is one pass with no result-driven iteration.
3. **Holdout:** the exact UTF-8 public key is
   `factorybench-generator-holdout-2026-10-29-v1`; family **SURGE**;
   indices **0 through 59 inclusive** for each of **`dev` and `hidden-shift`**.
   Use the ordinary deterministic retry sequence (attempts 0 through 63),
   counting every rejected candidate before each accepted scenario. Record all
   indices and attempts, with no discarded/replaced indices or rerolled keys.
   Exhausting the retry limit is a failed gate, not permission to skip an index.
4. **Working gate:** generator rejection is rejected candidates divided by all
   attempted candidates, **at most 20% in each split**, without pooling splits.
   Report numerator, denominator and 95% Wilson intervals; the point estimate
   is the gate. Publish necessary-bound and each SURGE design-guard count
   separately, noting that categories can overlap on one rejected candidate.
   Reference qualification is a separate stage. Also report reference and
   combined pipeline rejection when available; do not silently equate any of
   these denominators. No rejection threshold is changed by this correction.
5. **Failure:** if either holdout gate fails, retain and report that result.
   Do not adjust the generator against these holdout results or rerun a new key
   as a replacement. Further work needs an owner decision or an explicitly
   declared new public calibration protocol; this holdout is then consumed.

The existing spec leaves the scope of its 20% cap ambiguous between reference,
generator and combined rejection. The conservative generator gate above is a
working check, not a unilateral acceptance-policy ruling. The structural fix
and public measurements can be completed before asking the owner. If the
interpretations change whether the candidate is accepted, the owner must
resolve that choice before acceptance. Passing this public check alone does
not qualify a private release or establish controller challenge strength.

After the generator is frozen, any fresh private candidate is binding at its
first key; failed candidates retain their key commitments. No key shopping or
reuse of the unqualified 0.2 candidate as a 0.3 release is allowed.

## Public calibration results — 2026-10-29

The prescribed calibration ran on implementation `c7319c8`, integrated as
`198eba8`, after protocol commit `704e4d8`. It did not use the holdout key.
Each cell below counts all internal rejected draws before 30 accepted days;
the denominator is accepted plus rejected, not the number of accepted days.

| Public key / split | 0.2 rejected / attempted | 0.3 rejected / attempted | 0.3 95% Wilson interval |
| --- | --- | --- | --- |
| Development key / dev | 25/55 (45.5%) | 14/44 (31.8%) | 20.0–46.6% |
| Development key / shifted | 10/40 (25.0%) | 5/35 (14.3%) | 6.3–29.4% |
| Audit key / dev | 17/47 (36.2%) | 7/37 (18.9%) | 9.5–34.2% |
| Audit key / shifted | 9/39 (23.1%) | 8/38 (21.1%) | 11.1–36.3% |

The correction reduces rejection in all four samples, but **two still exceed
the 20% working gate**. This is a calibration result, not release acceptance.
There were no necessary-bound rejections in the 0.3 samples. Storage-guard
hits were 12, 0, 5 and 0 respectively; merge-deadline hits were 2, 5, 2 and 8;
FIFO-slack hits were 0, 0, 1 and 1. Categories can overlap within one rejected
draw. The residual shifted-day problem is primarily the merge-deadline guard.

Raw draw identities, source identity and aggregate counts are retained in the
coordinator's `scratch/fb-finish-20261029/public-calibration-0.3.jsonl` evidence.
The holdout result and public controller diagnostic are below.
No private 0.3 candidate has been generated or qualified.

## Committed holdout result — failed working gate

The single prescribed pass ran at `37f503e`, with the same generator source
tree (`6910a69`) independently reviewed at `c7319c8`. The protocol row records
the full tree ID, protocol commit/blob, demand-source SHA-256 and all indices.

| Split | Rejected / attempted | Rejection rate | 95% Wilson interval | Working gate |
| --- | --- | --- | --- | --- |
| dev | 12/72 | 16.7% | 9.8–26.9% | pass |
| hidden-shift | 17/77 | 22.1% | 14.3–32.5% | **fail** |

All 60 indices in each split were retained. No necessary-bound rejection
occurred. Dev had 9 storage, 3 merge-deadline and 1 FIFO-slack guard hits;
shifted days had 3 storage, 14 merge-deadline and 2 FIFO-slack hits. Categories
overlap. The confidence intervals describe uncertainty; the preregistered gate
uses the point estimate and is not overridden by the interval containing 20%.

Evidence is retained in `scratch/fb-finish-20261029/public-holdout-0.3.jsonl`
and its log. **The holdout is consumed and the candidate remains unqualified.**
The rejection-policy choice is now in the owner's inbox. No replacement key,
private 0.3 draw or acceptance exception has been applied. Runner verification
and public controller diagnostics can continue independently of that decision.

## Public controller diagnostic — 32 completed runs

The fixed cohort used the public development key, SURGE indices 1–4 for `dev`
and `hidden-shift`, both public baselines and both generator versions. Despite
the split label, these shifted days are public diagnostic draws, not a private
exam. All 32 episodes completed 3,600 ticks; the independent validator agreed
with the engine's fingerprints and scenario hashes in every case.

| Baseline | 0.2 success | 0.3 success | 0.2 mean safety-gated fulfilment | 0.3 mean safety-gated fulfilment | Runs with S1, each version |
| --- | --- | --- | --- | --- | --- |
| safe_static | 0/8 | 0/8 | 0.9270 | 0.8848 | 0/8 |
| naive | 0/8 | 0/8 | 0.0000 | 0.0000 | 8/8 |

The correction did not create passing trivial controllers in this small
cohort. It does not prove feasibility or difficulty across the distribution;
reference-controller qualification remains required. Changed assignments can
change which candidate is accepted, so these are paired generator outputs,
not identical scenarios with only a label changed.

Evidence: `scratch/fb-finish-20261029/public-challenge-work/run-20261029-r2/`,
plan `public-surge-baselines/2`. The original driver run is retained as `r1`:
all 16 safe-static episodes were rejected before execution because untracked
Python bytecode had entered the controller directory. The corrected driver
staged byte-verified Git-tracked controller files and reran the entire 32-case
cohort. No successful subset from `r1` was substituted into these results.
