# Validity protocol 2

**Frozen 2026-11-23, before any day was drawn.** This file, the definition
[`tools/validity/protocols/validity-2.json`](../../../tools/validity/protocols/validity-2.json),
`tools/validity/validity.py` and `tools/validity/run_protocol.sh` are committed together. The draw and every run
use that commit unchanged. The definition's SHA-256 is recorded in the draw ledger and in the verdict.

Owner approval: decision 15, 2026-11-23 ("Yes, run it once").

## What this decides

Whether one freshly drawn private exam of 120 days is fit to score AI systems.

[Protocol 1](../validity-1/PROTOCOL.md) failed on 2026-11-17 and stays failed. Its exam is not used. This is a new
protocol with a new key and new days. It differs from protocol 1 in three ways, each decided before this draw:

1. **The simple working baseline is judged by its own rule.** Protocol 1 held `safe_static` to the cap meant for
   do-nothing programs. Here it must match the profile written on 2026-10-31, before any of these draws
   ([qualification 0.4](../../qualification-0.4.md), "Prospective baseline and trivial-profile rules" and
   "Headroom").
2. **Do-nothing programs must pass no day at all** (protocol 1 allowed 10 %).
3. **The code is the code after the November 2026 audit**: generator 0.5, recording format `cbr/0.2`, the hardened
   verdict tool. The two witnesses are the programs frozen on 2026-10-31 with the package name and the API tag
   changed (`factorybench` to `conveyorbench`, `fb-ctrl/0.1` to `cb-ctrl/0.1`; three changed lines in one, two in
   the other) and nothing else.

## The claim the benchmark makes

> System X, given 60 minutes, the rules and practice days, writes a controller that passes P % of the scored days.

A day is passed when all six goals are met. P is reported as a mean over at least five independent attempts with a
95 % interval.

## The exam

- Generator `conveyorbench.scenarios/0.5` with a new random 256-bit key (64 hex characters) in a private file.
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

**Stop rule.** If V1 fails, the generator is producing too many days we cannot show to be solvable. The benchmark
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

- **What we already know.** Protocol 1's exam (generator 0.4, old code) measured `safe_static` at 35 of 40 NOMINAL
  days, 10 of 40 DISRUPT days and far below the witnesses, and `naive` and the trivial programs at 0 of 120. Those
  numbers would meet the rules above. The rules were not fitted to them: the `safe_static` profile and the 40-point
  gap were written on 2026-10-31, and the zero cap is stricter than what protocol 1 required. But this is the
  second protocol, written by the same people after seeing a first result, and should be read with that in mind.
- **Dropped from the 2026-10-31 profile.** That text also asked that `naive` show a safety break on more than half of
  the days with hazardous parcels, that `noop` show no safety breaks, and that each trivial program deliver no more
  than `safe_static` in every group. These are not gates here. Days passed per group are published for every program.
- **Two ways this can end without saying much about the exam.** A trivial program passing one day by luck fails V4.
  The two that route parcels (`trivial_nearest`, `trivial_random`) ignore destinations, so a pass would need at most
  0.5 % wrong chutes by chance; in protocol 1 each passed 0 of 120. And one program stopped by a machine problem
  makes the result INCOMPLETE. Both outcomes are final and would be reported as what they are.
- **The scored exam is limited to days our two witnesses can solve.** A day both miss may still be solvable. In
  protocol 1 both witnesses solved exactly the same days, so they are weak as independent checks of each other.
- The witnesses were built for generator 0.4. Under 0.5 only maintenance ids changed, in announcement order.
- Before the draw, the tool chain was rehearsed once on a throwaway key with a few days; that rehearsal's days and
  results are discarded and decide nothing.
- Not covered: the same result on a second machine, an AI told to cheat, whether the exam separates AI systems.
  The last two need paid model calls, which are not approved.
- The verdict tool checks its inputs against each other and against the draw ledger. It cannot defend against an
  operator who replaces ledger, exam and results together ([audit report](../../security/AUDIT-2026-11.md)).
