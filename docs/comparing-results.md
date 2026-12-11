# Comparing results without overstating them

ConveyorBench asks whether a coding system can build a program that meets the
written delivery and safety requirements on unfamiliar simulated shifts. The
unit being compared is **model + harness + settings + development budget**.
A result does not establish that a model is generally better, or that its code
is safe to operate a physical factory.

## If someone shares a score

Ask which days they used and what they are claiming. For public practice, use the same source revision, public days and controller to repeat the score. For a claim about an AI, the controller alone cannot tell you who wrote it, how much time it had or whether earlier attempts were discarded.

For an official comparison, obtain the study plan and expected ledger head from the operator through a source independent of the result bundle. Use `cb-eval compare` with those records and all terminal attempts as shown below. A matching hash ties the files to that record. The active days stay private until retirement, and the project currently provides no operator-signed result bundles. An outside team can publish its own study and evidence as an independent result. [Qualification of the active exam](validation/validity-3/RESULT.md) · [Operator trust and isolation](evaluation-integrity.md)

## Two different repetitions

Replaying the **same submitted program** checks the evaluator's repeatability.
It does not create another independent model attempt. A fresh attempt starts
the coding system in a clean workspace and may produce a different program.
Both kinds of repetition are necessary, and they must not be counted together.

## Inspecting saved controller evaluations

`cb-eval stats --system NAME=run1,run2,...` analyzes saved controller results.
It requires a complete evaluator manifest, matching scenario identities and
content hashes, an immutable controller-image digest, and matching controller
limits. It rejects repeated result files (including symlinks and hard links),
duplicate scenario IDs, duplicate system labels, invalid numbers, infrastructure
failures, and engine/validator disagreements. Missing scenario results are an
evidence error, not an invented model failure.

It also requires each results file to be the one its manifest describes: the
manifest's own checksum of `results.json` and its success count must match the
file. A results file copied in from another run is refused. Runs scored by
different engine, validator or evaluator sources (`code_identities`) are not
pooled. A manifest must state its completeness lists (`incomplete_reasons`,
`infra_only`, `determinism_unchecked`, `evaluator_disagreements`,
`publication_blockers`, `wall_exhausted`, `determinism_wall_limited`); a list
that is absent is an error, not an empty list.

`--allow-unverified` permits exploratory legacy files without complete evaluator
metadata. It still rejects duplicate files, different scenario rosters, malformed
scores, reported evaluator failures and a manifest that contradicts its results.

**Neither mode establishes a model ranking.** This command cannot establish that
the input files represent independent coding attempts or the full planned set of
attempts. Its output therefore marks `model_comparison_ready: false` and disables
rank bands. Copying a results file into a new directory does not create a fresh
model attempt; only a trusted attempt record can establish that distinction.

Fewer than five attempts show a mean and observed range. Five to nine show the
existing per-system Student-t interval. Pairwise differences below ten attempts
are descriptive only; no bootstrap interval or win probability is emitted.
With ten or more, bootstrap draws share scenario indices between systems while
resampling attempts independently. Constant unrounded resamples have no confidence interval or inferential ranking; their observed mean and range remain visible. The `bootstrap_mean_win_fraction` describes those
resampled mean differences; it is not the probability that a randomly selected
new controller beats another one. Reliability (`pass_k`, meaning all k attempts
pass) always uses binary scenario success, even in a fulfilment report.

## Comparing registered coding attempts

`cb-eval compare` verifies a roster frozen before
the runs, a unique record for every attempt and retry, sealed run manifests,
submission and evaluator-artifact hashes, model/harness configuration, and
recorded development time, usage and cost basis. Failed builds count as failures;
unresolved infrastructure failures remain visibly missing. Configuration changes
create separate entries. Different releases, budgets or agent tracks cannot be
silently pooled.

The frozen evaluation policy includes the shared evaluation time cap, worker
count, determinism sample size, hidden seed mode and release-key commitment.
When a controller consumes that cap, each interrupted or unstarted required
run is a resource failure with zero success/fulfilment and no safe-completion
credit. It remains in the denominator and earns no infrastructure retry.
Earlier unaffected results remain valid under the usual worse-of rule. Reports
list `wall_exhausted` and `determinism_wall_limited` explicitly: these checks
were prevented by the cap, not demonstrated to pass. Such outcomes depend on
the recorded host and run order. Unexplained missing checks still block comparison.

```sh
cb-eval compare --plan study.json --ledger attempts.jsonl \
  --attempt runs/a-1 --attempt runs/b-1 --json comparison.json
```

Each attempt directory contains `attempt.json`, `build-receipt.json`, and, for a
valid submission, `eval/manifest.json` and `eval/results.json`. Pass every
registered terminal attempt, including earlier infrastructure failures that
were retried. The command checks exact artifact bytes against the seals and
operator ledger. A missing registered terminal is an error. Unattempted planned
slots remain visible as missing and suppress the primary difference interval.
Identical programs from separate registered attempts are valid evidence;
reusing an attempt record is not.

Three more checks apply to every attempt:

- **The results belong to the evaluation.** The evaluator manifest's checksum
  of `results.json` and its success count must match the results file, both
  when the attempt is finalized and when it is compared. This catches a wrong
  path and a one-file edit. It does not authenticate the evaluator.
- **The evaluation is complete and on the frozen exam.** `publication_blockers`,
  `incomplete_reasons`, `evaluator_disagreements`, `infra_only` and
  `determinism_unchecked` must each be present and empty, and
  `frozen_scenario_set_sha256` must equal the plan's roster hash. An absent
  field makes the evaluation incomplete.
- **The attempt stayed within its development budget.** The time from agent
  start to agent end may not exceed `wall_clock_s + grace_s` plus 30 seconds
  (`BUDGET_STAMP_SLACK_MS`, the allowance for the runner to stop the agent and
  stamp the time). A longer attempt is recorded with the binding issue
  `budget:exceeded` and cannot be published.

The report states `ledger_head_sha256` and `ledger_entries`: the last event of
the ledger it read, and how many events. A ledger with its last attempts cut off
is still a valid chain, so note the head when the study closes. Two reports made
from different ledger lengths then differ in these two fields, not only in
their counts. To require a head, pass it; any other head is refused:

```sh
cb-eval compare --plan study.json --ledger attempts.jsonl --ledger-head <sha256> \
  --attempt runs/a-1 --attempt runs/b-1 --json comparison.json
```

The report separates hidden-ID success (the primary endpoint), hidden-shift
performance, fulfilment, safe completion and ledger cost including retries.
Safe completion retains every evaluated run's safety evidence, including an
unsafe rerun tied on the selected fulfilment score. Only a predeclared primary
contrast receives a difference interval; small or degenerate samples remain
descriptive. A complete evidence record does not itself qualify the exam set or
prove practical value.

A content hash detects changes relative to a trusted commitment. It does not
authenticate the author, prove an operator's honesty or establish statistical
independence. Those depend on the isolated runner, immutable roster and retained
audit evidence as well.

`--metric safe-completion` measures completed shifts without critical violations; it requires recorded safety counts and treats controller crashes as failures.

Report success, safety, fulfilment, disruption/shift performance and cost
separately. The planned three-attempt pilot is an instrument check, not a model
leaderboard. Benchmark value is demonstrated only if the pilot identifies useful,
reproducible differences above trivial baselines, with failures attributable to
the advertised task rather than evaluator defects.
