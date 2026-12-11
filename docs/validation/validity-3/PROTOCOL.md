# Validity protocol 3

**Frozen 2026-11-23, before any day was drawn.** This file, the definition
[`tools/validity/protocols/validity-3.json`](../../../tools/validity/protocols/validity-3.json),
`tools/validity/validity.py` and `tools/validity/run_protocol.sh` are committed together. The draw and every run
use that commit unchanged. The definition's SHA-256 is recorded in the draw ledger and in the verdict.

Owner approval: decision 19, 2026-11-23 ("One more round": change the generator so the heaviest normal days stay
within what the plant can carry, check it on fresh days only, run the exam check once more; if that fails too, stop).

## What this decides

Whether one freshly drawn private exam of 120 days is fit to score AI systems.

[Protocol 2](../validity-2/PROTOCOL.md) failed on solvability: both reference programs missed the same 4 of 30
ordinary normal days, one group short of the 27 required. Its exam is not used. **This protocol is protocol 2
with one change: the exam is drawn with generator 0.6**, in which a normal day never books a truck for more
parcels than its destination's bins can hold ([generator 0.6](../../generator-0.6.md)). That is the rule
breakdown days always had. Every gate, threshold, program and run setting is protocol 2's, byte for byte apart
from the protocol name, the key-id prefix and the generator version in the definition file.

**This is the last attempt.** If it fails or is incomplete, the benchmark is published as built and tested but
not qualified (decision 19).

## The claim the benchmark makes

> System X, given 60 minutes, the rules and practice days, writes a controller that passes P % of the scored days.

A day is passed when all six goals are met. P is reported as a mean over at least five independent attempts with a
95 % interval.

## The exam

- Generator `conveyorbench.scenarios/0.6` with a new random 256-bit key (64 hex characters) in a private file.
- 90 ordinary-layout days (`hidden-id`, 30 per family) and 30 unusual-layout days (`hidden-shift`, 10 per family).
  Families: NOMINAL, SURGE, DISRUPT. Indexes start at 0.
- One draw, recorded in a chained draw ledger. No day is retried, replaced or redrawn.

## Gates

| Gate | Passes when |
| --- | --- |
| Generation | in each of the six split × family groups, rejected attempts are at most 20 % of attempts; no drawn day matches a public practice day or public replay |
| V1 solvable | a day is **scored** when at least one witness passes it in two runs with identical outcomes. At least 95 % of the 120 drawn days are scored (114), and at least 90 % in each of the six groups (27 of 30, 9 of 10). Days no witness solves are dropped from scoring and listed |
| V2 grading | the independent validator confirms the engine on every graded episode of every run below |
| V4 no free points | each of the five trivial programs passes **zero** days |
| V5 baselines | `safe_static` and `naive` each match the profile below, on the drawn days and again on the scored days |

All five must pass. Missing or defective evidence gives INCOMPLETE, which is not a pass. A program that crashes or
is stopped instead of running its days makes the check INCOMPLETE, not passed. A FAIL or INCOMPLETE is final for
this protocol: no second draw, no threshold change, no added witness.

**Stop rule** (a decision rule, not an automatic stop; the script runs every program). If V1 fails, the generator is producing too many days we cannot show to be solvable. The benchmark
is then declared not valid as built.

### Baseline profiles (V5)

All counts are whole days; "more than half" means strictly more.

| Program | Rule | With 40 days per family and 90 ordinary days drawn |
| --- | --- | --- |
| `safe_static` (routes by a fixed table, never reacts) | passes more than half of the NOMINAL days | at least 21 of 40 |
| | passes at most one third of the DISRUPT days | at most 13 of 40 |
| | on the ordinary-layout days, the witness with the most passed days passes at least 40 points more of them | gap of at least 36 of 90 |
| `naive` (routes, ignores safety) | passes at most 10 % of the days of each family | at most 4 of 40 each |
| | same 40-point gap to the best single witness on the ordinary-layout days | gap of at least 36 of 90 |

SURGE has no threshold for `safe_static`; its result is published. The gap uses one witness's own count, never the
two witnesses combined. On the scored days the same ratios apply to the scored counts.

`naive` keeps protocol 1's 10 % cap instead of the zero cap, because it is a working router and may legitimately
pass an easy day. This departs from the wording of decision 15 ("trivial programs must pass 0 days"), which now
covers five programs, not six.

## Programs, fixed by hash

Witnesses (hand-written reference controllers, private source):

- `ref_a` `8fc866d0a23abb34e323c89ae6c24d1536269de4f52aa70bbdba1b61971c3fdd`
- `ref_b` `338f165465a1204acddba6612ad0cea023aa9a2bae945609618e0c74d6231d4e`

Trivial programs (public source in `packages/cb-eval/src/cb_eval/knownbad/` and `.../baselines/noop`):

- `noop` `68c200aff3b727f232413fac8effaf1ef3cadba69c7c1b4aebcf146cfb9022f1`
- `trivial_all_stop` `3541133636b34f6395414da358e109727cac966edc832b9de1f2f57419520df9`
- `trivial_nearest` `6c7ce845c9bc79ebb3950066319012ccd92a2636626fbbd09945b40098fec2a9`
- `trivial_random` `96166213cc00fef438c4d5add7688f22c365464dbf567ee7426476e3e763bd51`
- `trivial_recirculate` `972a58ba413ad602dfeeef48f80340e58dd6138140a52b5908fc2aff63ef2941`

Baselines (public source in `packages/conveyorbench/src/conveyorbench/baselines/`):

- `safe_static` `0eb4deac3a07fee41e7918a30610e84adb17896447f84fae0c8ee8acce3bf5fc`
- `naive` `8279de4f8f43df8372ec413cf6d5bdb38b31aa124d6126775a71238806b031b3`

## How it runs

`tools/validity/run_protocol.sh` runs once: draw, `ref_a`, `ref_b`, the five trivial programs, the two baselines,
verdict.

- Official evaluator (`cb_eval.cli run`), hidden mode, two workers, a new output folder per run.
- Controller image `sha256:163c830054ae1bd89ad03d893007afc572bcdfc49e141cedc44fa68cc7e7f9ac`, built from the merge
  commit `ab6cf61`; limits: 500 ms per step, 30 s reset, 600 s per episode, 1 GiB memory, 10,000 actions per tick.
- Witnesses repeat all 120 days. The other programs repeat the standard sample of 24.
- A run that ends incomplete is not rerun. A PASS beside an evaluator run that exited with an error is refused.

## Known limits, stated before the result

- **What we already know.** In both earlier exams the references failed exactly the normal days whose busiest
  truck was booked far beyond its bins; generator 0.6 does not produce such days. On 12 fresh normal days (a
  throwaway key, not an exam) that 0.5 had overbooked, the results of both references on the 0.5 and the 0.6
  form are in [the generator 0.6 notes](../../generator-0.6.md). Generator 0.6
  can still fail this protocol in other ways: the rule was chosen after looking at two spent exams, and the
  references may still miss other days.
- Protocol 2 was stopped after its witnesses, once its failure was decided. Of the other programs only `noop`
  completed (0 of 120); `trivial_all_stop` and `trivial_nearest` were stopped mid-run, the other two trivial
  programs and both baselines never started. So V4 and V5 are unmeasured under the current code on a private exam. Protocol 1 measured them under generator 0.4 ([result](../validity-1/RESULT.md)).
- **Dropped from the 2026-10-31 profile.** That text also asked that `naive` show a safety break on more than half of
  the days with hazardous parcels, that `noop` show no safety breaks, and that each trivial program deliver no more
  than `safe_static` in every group. These are not gates here. Days passed per group are published for every program.
- **Two ways this can end without saying much about the exam.** A trivial program passing one day by luck fails V4.
  The two that route parcels (`trivial_nearest`, `trivial_random`) ignore destinations, so a pass would need at most
  0.5 % wrong chutes by chance; in protocol 1 each passed 0 of 120. And one program stopped by a machine problem
  makes the result INCOMPLETE. Both outcomes are final and would be reported as what they are.
- **The scored exam is limited to days our two witnesses can solve.** A day both miss may still be solvable. In
  protocol 1 both witnesses solved exactly the same days, so they are weak as independent checks of each other.
- The witnesses were built for generator 0.4. Under 0.5 only maintenance ids changed. Under 0.6 the one rule
  change is the normal-day booking cap; as a consequence a normal day can also differ in which parcels the
  existing priority top-up relabels, or be a different accepted draw where 0.5 had rejected an overbooked one.
- The tool chain was rehearsed for protocol 2 and has not changed since, apart from the definition file.
- Not covered: the same result on a second machine, an AI told to cheat, whether the exam separates AI systems.
  The last two need paid model calls, which are not approved.
- The verdict tool checks its inputs against each other and against the draw ledger. It cannot defend against an
  operator who replaces ledger, exam and results together ([audit report](../../security/AUDIT-2026-11.md)).
