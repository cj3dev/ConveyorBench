# Validity protocol 2: result

**Not passed.** Formal verdict **INCOMPLETE**; the solvability gate (V1) had already failed and could not have
passed. The exam is not used. Run 2026-11-23, 15:07 to 18:34 UTC, frozen protocol commit `3fe4dd2`.

## What happened

1. The draw completed: 120 days, 1 rejected attempt (in hidden-id SURGE), no overlap with public days.
2. Both witnesses ran every day twice. Each passed 116 of 120 days, the same 116, identically on both runs.
3. They both missed the same four ordinary normal days. That group therefore had 26 scored days where the
   protocol requires 27 of 30. V1 fails whatever the remaining programs do.
4. `noop` then ran to completion (0 of 120, as required). The operator stopped the run at 18:34 UTC, because the
   outcome was decided and CJ had asked to finish soon. `trivial_all_stop` was stopped mid-run (exit 143); the
   wrapper had already started `trivial_nearest`, which was stopped seconds later. `trivial_random`,
   `trivial_recirculate`, `safe_static` and `naive` never started. None of these six has results.
5. The verdict tool, run on the evidence present, returns INCOMPLETE (exit 2) and names the six missing runs.
   Its gate computation is withheld when evidence is missing, so the V1 figures below were computed with the
   tool's own functions (`load_run`, `run_problems`, `solved_twice`) on the three complete runs.

A protocol FAIL and an INCOMPLETE are both final. Stopping early changed no outcome; it only shortened the run by
about five hours and left V4 and V5 unmeasured.

## Gates

| Gate | Result |
| --- | --- |
| Generation | pass: 1 rejected attempt in 121, none above 20 % in any group; no overlap |
| V1 solvable | **fail**: 116 of 120 scored (≥ 114 needed: met); hidden-id NOMINAL 26 of 30 (≥ 27 needed: missed); every other group complete |
| V2 grading | no disagreement on any of the 624 graded episodes of the three complete runs; not measured for the rest |
| V4 trivial programs | `noop` 0 of 120; the other four not run |
| V5 baselines | not run |

| Group | Drawn | Scored |
| --- | --- | --- |
| hidden-id NOMINAL | 30 | **26** |
| hidden-id SURGE | 30 | 30 |
| hidden-id DISRUPT | 30 | 30 |
| hidden-shift NOMINAL | 10 | 10 |
| hidden-shift SURGE | 10 | 10 |
| hidden-shift DISRUPT | 10 | 10 |

Dropped days: `S-hidden-id-nominal-012`, `-017`, `-021`, `-023`. Both witnesses missed on-time delivery on all
four (express on time 89-95 %, standard 85-96 %), and on two of them also refused too many parcels (4-7 %).

## Why the normal days failed

Looked at after this run had failed, together with protocol 1's spent exam:

- In both exams the witnesses failed 7 of 80 normal days. Those 7 are exactly the 7 normal days whose busiest
  truck was booked most heavily: 137 to 152 parcels per 100 bin places. Every normal day the witnesses passed was
  at 134 or below.
- No SURGE day failed in either exam. Breakdown days are capped by a rule that no truck is booked beyond its bins;
  SURGE days have their own inventory guards. Normal days had neither.

This led to generator 0.6 and to [protocol 3](../validity-3/PROTOCOL.md), approved by CJ as the last attempt
(decision 19).

## Evidence

Public: [`evidence/`](evidence/) holds the draw receipt, the step log and the verdict file. They show the draw, the
order and exit codes of the runs and the formal verdict. The per-day results, the dropped days, the group counts,
the failure reasons and the episode and grading counts above come from the private run outputs
(`eval-ref_a`, `eval-ref_b`, `eval-noop`); their manifest and results hashes are recorded in `VERDICT.json`
under `inputs.runs`. The exam days, keys and run outputs stay private (`ConveyorBench-private/validity-2/`).
