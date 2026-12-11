# Validity protocol 3: result

**PASS.** All five gates passed. The exam drawn on 2026-11-23 is qualified for scoring AI systems.
Run 2026-11-23 19:27 UTC to 2026-11-24 02:17 UTC, frozen protocol commit `ebee0e7`, one draw, every run completed
(exit 0), verdict exit 0.

## Gates

| Gate | Rule | Measured | Result |
| --- | --- | --- | --- |
| Generation | at most 20 % rejected attempts per group; no overlap with public days | 0 rejected, 0 overlaps | pass |
| V1 solvable | at least 114 of 120 days scored, at least 27 of 30 and 9 of 10 per group | **120 of 120 scored**, every group complete | pass |
| V2 grading | the independent scorer agrees with the simulator on every graded episode | 1,488 of 1,488 episodes graded, 0 disagreements | pass |
| V4 trivial programs | each of five passes zero days | 0 of 120 for each of the five | pass |
| V5 baselines | `safe_static` and `naive` within their profiles, on drawn and on scored days | both within (below) | pass |

| Group | Drawn | Scored |
| --- | --- | --- |
| hidden-id NOMINAL | 30 | 30 |
| hidden-id SURGE | 30 | 30 |
| hidden-id DISRUPT | 30 | 30 |
| hidden-shift NOMINAL | 10 | 10 |
| hidden-shift SURGE | 10 | 10 |
| hidden-shift DISRUPT | 10 | 10 |

## Every program, days passed per group

| Program | id NOMINAL | id SURGE | id DISRUPT | shift NOMINAL | shift SURGE | shift DISRUPT | Total |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `ref_a` (witness) | 30 | 30 | 29 | 10 | 10 | 10 | 119 |
| `ref_b` (witness) | 30 | 29 | 30 | 10 | 10 | 10 | 119 |
| `safe_static` (baseline) | 28 | 0 | 9 | 9 | 0 | 4 | 50 |
| `naive` (baseline) | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| `noop`, `trivial_all_stop`, `trivial_nearest`, `trivial_random`, `trivial_recirculate` | 0 | 0 | 0 | 0 | 0 | 0 | 0 each |

Every final row of every program has status OK: nothing crashed, timed out or was stopped. Each witness solved
exactly one day the other missed, so for the first time the two witnesses are not identical in what they solve.

## The baseline profiles

| Program | Rule | Measured | Margin |
| --- | --- | --- | --- |
| `safe_static` | more than half of NOMINAL days | 37 of 40 | 16 days |
| | at most a third of DISRUPT days | **13 of 40** | **none**: 13 is the most allowed |
| | best witness at least 40 points ahead on hidden-id | 89 against 37 of 90 (58 points) | 16 days |
| `naive` | at most 10 % of each family | 0 of 40 in each | 4 days each |
| | best witness at least 40 points ahead on hidden-id | 89 against 0 | 53 days |

All scored-day figures equal the drawn-day figures, because every day was scored.

**`safe_static` met its DISRUPT limit exactly.** One more passed breakdown day would have failed this protocol.
The rule was written on 2026-10-31 and was not changed; the result is reported as it came out.

## What it shows, and what it does not

- Every exam day is shown to be passable: a reference program passed each one twice with identical results.
- Grading is consistent: the independent scorer re-simulated all 1,488 episodes and agreed every time.
- Programs that do nothing useful score nothing. A fixed-route program does well on normal days, badly on
  breakdown days and not at all on rush days. Programs that react to the plant do much better.
- It does not show that the exam separates AI systems, that results repeat on a second machine, or that an AI told
  to cheat would fail. Those are later checks; the AI-facing ones need paid model calls.

## Evidence

Public: [`evidence/`](evidence/): draw receipt, step log, verdict file. The verdict records the SHA-256 of the
protocol definition, the receipt, the draw-ledger rows and every evaluation's manifest and results.

| File | SHA-256 |
| --- | --- |
| `DRAW-RECEIPT.json` | `5e7017b44816fb82d71b0c58507ae146e3fdbbf9094dc98bb7d7e3ce721196e7` |
| `STEPS.log` | `8a337070acd397b0c8d08f6742b438eb6110982dd0e16788e76832fe7eb69638` |
| `VERDICT.json` | `764e29e6f57cb3e558736d41fc887c35036bfa4e6d30056707df218ee87246b9` |

The exam days, the key and the run outputs are private (`ConveyorBench-private/validity-3/`). This is now the
active exam: its days are not published until it is retired.
