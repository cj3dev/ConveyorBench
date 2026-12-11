> Superseded by [generator 0.5](generator-0.5.md): maintenance ids now follow announcement order; nothing else in a day changed.

# Generator 0.4 development record

**Unqualified candidate.** CJ retained the strict generator-stage rejection
gate on 2026-10-29: rejected/all candidate draws at most 20%, separately for
each family and split. Reference filtering remains separate. The failed 0.3
holdout is retained and consumed; it was not used as development data here.

## Law and selection chronology

SURGE uses `U=min(80D,180)` and destination shares proportional to summed chute
capacity divided by initial truck period. Exact largest-remainder rounding
totals 1000; equal remainders favor the later destination in list order. See
[spec 03](spec/03-simulation-model.md) for the complete law. Objectives, three
realized SURGE guards and the necessary bounds remain unchanged.

The 180 budget was **selected on public calibration**, after 120 reduced
congestion enough for many fixed merge orders to pass an induction-only
diagnostic. Its equality to the mean additive booking offset is a rationale,
not a deadline theorem or preregistration. Cold-dock waits may exceed pooled
backlog. The proportional mix then addressed remaining storage failures by
balancing mean service utilization, without a fitted variance margin or an
unreported rejection loop. Integer rounding approximates the real-valued
minimax quotas; it does not guarantee realized feasibility.

The mix is now deterministic given layout and timetable. Independent mix
variation is removed; shares remain public in the forecast. The historical
raw-weight calls are consumed but unused for SURGE. Changing windows and
acceptance can change later draws: paired keys are not identical physical days.
The maximum multiplier is 2787 per mille for two docks and 2909 for three/four.
Historical lint retains the old version contracts. NOMINAL/DISRUPT keep their
operating inputs, with changed provenance and hashes.

## Public calibration evidence

Development used only the existing public development key and
`factorybench-rejection-audit-public-v1`, indices 1–30 for `dev` and
`hidden-shift`. Every retry counted. These were design samples, not holdout.
The scratch prototype produced:

| Key / split | 0.3 rejected / all | 180 with 0.3 mix | 180 with proportional mix |
| --- | --- | --- | --- |
| Development / dev | 14/44 | 10/40 | 0/30 |
| Audit / dev | 7/37 | 5/35 | 2/32 |
| Development / shifted | 5/35 | 0/30 | 0/30 |
| Audit / shifted | 8/38 | 0/30 | 0/30 |

The two proportional-mix rejections were storage-guard failures. All 122
candidate draws were retained, and no index needed more than two attempts.
The committed implementation at `0b0de8c` reproduced all 122 candidate
acceptance/rejection decisions and rejection categories, plus accepted window,
arrival-count and base-rate metrics. All four cells pass the observed 20% gate;
small cells and selection on these same samples limit their interpretation.
This is calibration evidence, not release qualification.

The reproduction record is `public-calibration-0.4.jsonl` under the same scratch
root (SHA-256 `cc378c0d9cd8071f412ce4d2d9998b9cba1a15bd515ef8786d4b682b06aeb327`).
The affected scenario/hygiene suite passed 271 tests with one opt-in skip and
one outdated fixture failure. Updating that fixture to inject its degenerate
distribution after proportional allocation passed its focused rerun. Runtime
source was unchanged by that test correction.

Independent source review found no implementation defect. It requested a test
of lint's independent rounding tie rule: the nine-destination fixture now
accepts the builder's allocation and rejects swapped tied shares. All eight
focused allocation/history tests pass; deliberately reversing lint's tie rule
makes the new assertion fail. The review also checked the prototype algorithm
against the committed builder; the reproduction's accepted-window/count metrics
alone do not establish destination-mix equality.

Evidence is retained outside the repo in
`scratch/fb-finish-20261029/generator-04-design/probes/out-proportional/`.
Earlier variants, their selection order and the failed 0.3 holdout remain
separate. No private inputs or reference-controller source informed this law.

## Difficulty and qualification

On generator 0.3, a 32-run public diagnostic varied four merge policies while
holding safe-static routing fixed. Queue-responsive arbitration passed 4/8
days, versus 0/8 for each tested fixed/default policy, with no critical safety
violations or rejected actions. Every run agreed with the independent validator.
This is evidence about those policies on those days, not 0.4 difficulty or model
quality. Unused duplicate chutes exposed a routing weakness in this diagnostic.

A follow-up held stronger static routing fixed: each parcel uses a stable,
capacity-weighted assignment among class-reachable duplicate chutes. Routing
does not react to queues, bin fill or deadlines. The same four arbitration
policies then ran on both versions (64 full 3,600-tick episodes). All replay
hashes, source hashes and independent-validator agreements were checked, with
zero critical safety violations or rejected actions.

| Merge policy, identical static routing | 0.3 passes / days | 0.4 passes / days |
| --- | --- | --- |
| Default round robin | 0/8 | 0/8 |
| Fixed layout order | 0/8 | 0/8 |
| Fixed reverse inlet order | 0/8 | 1/8 |
| Longest observed queue first | 8/8 | 8/8 |

In 0.4, responsive arbitration reduced refused parcels on all eight paired
days (1,221 fewer than round robin in total). The correction makes these days
less congested, while preserving separation among the tested policies.
These eight development days are a diagnostic, not a representative estimate,
proof that feedback is necessary, or evidence of AI-model discrimination.
The fixed policies are not an exhaustive search for the best static policy.

Evidence: `scratch/fb-finish-20261029/generator-04-challenge-driver/`
`run-balanced-0.3-vs-0.4-r1/`. The summary SHA-256 is
`5765eff67ce11b43ee45b9864d8412a25bdcbf360b409d92af18001992d53d98`;
`root-evidence-check.json` records the coordinator's 64 replay checks.

An average over all fixed priority orders is not the best fixed policy's score.
Two hidden hot docks do not prove that every static policy fails. Record named
policy identities and paired per-day outcomes, including reverse differences,
before claiming a useful feedback contribution. An induction-only relaxation
does not replace full engine and reference qualification.

Implementation checks, calibration reproduction and the controller diagnostic
are complete. The [fresh holdout protocol](generator-0.4-holdout.md) was committed
before execution. No private 0.4 candidate is qualified by public checks alone.

## Fresh holdout result

The single completed holdout passed the strict generator-stage gate on
2026-10-29. Every rejected candidate counts in the denominator.

| SURGE layout split | Accepted days | Rejected / all draws | Rejection rate | Wilson 95% interval |
| --- | --- | --- | --- | --- |
| Development layouts | 60 | 0/60 | 0% | 0–6.02% |
| Unusual layouts | 60 | 1/61 | 1.64% | 0.29–8.72% |

The one rejection was from the unchanged merge-deadline guard. Both observed
rates meet the 20% gate; the intervals describe finite-sample uncertainty.
The coordinator checked all 121 candidate rows, contiguous attempt numbers,
120 accepted days, the complete terminal record, and source/protocol bindings.

The first launch failed on an invalid provenance label before any random draw.
Its failed record was retained. Independent review confirmed the label-only
correction leaves the draw stream unchanged; the corrected run used the same
committed key, indices and gate. No replacement key or outcome-selected rerun
was used. This holdout is now consumed and must not inform further tuning.

Evidence: `scratch/fb-finish-20261029/public-holdout-0.4-r2.jsonl`, SHA-256
`455723912b6d4d7433d5b86bca6e673f12b95f974bd2a8f4dff385ba9acae462`;
the independent row accounting is `public-holdout-0.4-r2-check.json`.
Runtime: CPython 3.12.13, isolated mode, optimizations disabled. Private
reference qualification and model discrimination remain unmeasured.

## Combined implementation checks

The full affected scenario/hygiene suite passed **272 tests**, with one opt-in
performance skip, on Python 3.13. The corrected tie and distribution fixtures
are included. The unchanged comparison/runner code retains its earlier gates.

Both 0.4 container images were rebuilt from the frozen source. A registered
real-container smoke study passed through task assembly, fake inference,
submission export, controller evaluation, independent validation, sealed run
records, attempt ledger and comparison. It counted one scripted submission and
one scripted agent failure, with no missing attempt or retry. The coordinator
verified all 24 artifact hashes across the two attempts and their unregistered
preflight, and confirmed no attempt container remained.

This checks integration, not model quality: inference was fake and the input
was a public shortened fixture. Evidence is outside the repository in
`scratch/fb-finish-20261029/generator-v04-scenarios-py313.log` and
`scratch/fb-finish-20261029/registered-study-smoke-0.4/`.
