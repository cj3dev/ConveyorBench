# Generator 0.4 private qualification protocol

Status: the original private 0.4 candidate is permanently **FAIL**. Reference A
passed 85/90 hidden-ID and 29/30 shifted days; Reference B passed 86/90 and
28/30, below the required 88/90 and 30/30 for each reference. The completed
aggregate report has SHA-256
`eedf19205aa721a1117e275d4f84f0ec171c34c982209354cf223f39fc61cfcd`.
The original candidate, commitments, population and ledger entry stay retained.
The [approved one-time reference-only revision](qualification-0.4-q2.md) does
not change this verdict or the protocol recorded below.

All 120 days were accepted on their first draws; the rejection audit and public
overlap checks passed. [Candidate and key commitments](qualification-0.4-candidate.json)
were recorded before controller evaluation. The public
[holdout](generator-0.4.md#fresh-holdout-result) also passed. This procedure tests
the candidate's feasibility and difficulty. It cannot establish model
discrimination or qualify the entire benchmark by itself.

## Fixed submissions before the private draw

The two references are frozen as canonical imported submissions:

| Role | Canonical archive SHA-256 | Source commit |
| --- | --- | --- |
| Reference A | `46a3ff9222cf5f3d897af8394ad14ba1ccc1865e9b9828c9d99c14e3f68ac044` | `da6b61dd37de25b49617d529110888365edcfacc` |
| Reference B | `e58785640b881c32c8e215fa6c06ee96a14402dfe1d871c4dcfceedceba942fe` | `e8e6b1d3b41d3541e777ada1329f9a42dedb8eb1` |

Both source checkouts were clean. The importer accepted every submission file;
the coordinator verified the archive hashes. Reference B's packaged controller,
helper and manifest match its root copies. No reference source enters the public
repository or model context. Two earlier packaging attempts selected a repository
parent instead of its submission folder; they failed before any controller or
private candidate ran and remain recorded privately.

The complete nine-controller roster is now frozen: two references, no-op,
naive, safe-static, random routing, nearest-chute-for-all, all-stop and perpetual
recirculation. All canonical archive hashes were verified. The private
controller-manifest SHA-256 commitment is
`3a96c66543157fe15f6e2cf2f4078fae6071f366b91d035d7890fd5f9433ec3e`.
The original reference archives were reused byte for byte. This commitment
precedes both the private draw and any private controller run.

Private feedback cannot authorize a reference change for this candidate. A
reference failure remains a failure. The older Reference B exception does not
carry forward. Source/vendor provenance and the required human-review evidence
remain distinct from these content hashes.

## Cohort and immutable conditions

Generate one binding candidate: 90 hidden-ID days and 30 hidden-shift days,
equally divided among NOMINAL, SURGE and DISRUPT. Use the existing candidate
ledger, generator 0.4 source tree
`0d0c2d409f1f8228c0b0e6b64031070881d34b8d`, and all served/repository replay
overlap checks. No replacement key, resupply or selected subset evaluation.

Before preparation, finish and review the qualification consumer and missing
trivial controllers. Freeze their exact hashes, engine/validator/evaluator source
hashes, rules version, rejection-audit driver hash and execution protocol. The controller image is explicitly
`factorybench/controller-py312:release-0.4-rc1`, immutable ID
`sha256:4dfc0586870707e08030d8a06db8801b36ad35cefb6a1067a5a3128fe00e30a3`.
Use the standard limits, two evaluator workers, determinism sample 24, hidden
mode and the existing 72,000,000 ms shared submission wall budget. Bind the
candidate's key commitments and complete roster before controller evaluation.

Register one binding full-roster run for each frozen controller. Capture all
stdout/stderr privately: ordinary evaluator summaries can contain scenario IDs.
Do not pick the best completed run. Genuine infrastructure recovery must retain
all evidence and unchanged submissions/conditions. Scored controller crashes,
timeouts and shared wall-budget exhaustion never earn a replacement run.

Preparation records total rejection counts. An operator audit will reproduce
only the already rejected deterministic draws under the same frozen key and
indices to record their categories; it cannot select or replace any day.
Reconcile category records with the accepted days' retry counts and report
overlapping category counts separately from total rejected draws. Missing audit
evidence blocks completion; it is never inferred from totals.
The audit creates an exclusive output directory and records that it started.
An interrupted audit without a complete receipt remains incomplete; there is
no automatic retry or permission to replace the candidate or its key.
The reviewed operator script is `scratch/fb-finish-20261029/audit_private_rejections.py`,
SHA-256 `218f0ce6e495dc6ccad6197a7edfa6c96a2555d6454a3948f44c4b9f07ef90b1`.
Its synthetic checks cover overlapping categories, changed commitments/rosters,
unexpected acceptance, exclusive outputs and interruption evidence. They do not
constitute a run against a private candidate.

The reviewed batch driver is
[`tools/qualification/run_batch.py`](../tools/qualification/run_batch.py), SHA-256
`18413b6d943447e3701390170d1fa84032991bb7b426f33c037a14f2518b9551`.
Its repository copy is byte-identical to the independently reviewed artifact;
the 100 integration tests passed. The consumer's safety reconciliation,
fingerprint, determinism-coverage and CLI corrections are integrated. R2 closed
the original findings but found that a timeout could hide disagreement between
completed runs. That correction passed all 97 affected consumer/schema tests
and 56 subtests, plus both shared batch-interface checks. New regressions fail
against the old source. Independent R3 approved `cebc968`: all 37 probes behaved
as expected, and the negative control reproduced the old defect. The consumer
SHA-256 is `39bbbdbf6197573b9057207615e5ada6c0ce4a3fcb0a28f58fa2d37b58cdda73`.
The review leaves replay truth and operator-history authenticity outside the
consumer's guarantees. Optional checks for evaluator-impossible combinations
of timeout/status/fingerprint fields are deferred; actual evaluator output and
the existing evidence bindings remain required. Final source hashes and the
complete execution protocol are frozen before the private draw.

The exact [execution protocol](qualification-0.4-protocol.json) is now frozen,
with SHA-256 `29a9a70166c24288d382416b20ffdbc5810c29c83a3f7fe8f53d5a927ca1381f`.
Its private operator copy is byte-identical. The document contains public
conditions and controller commitments; it contains no exam instances or keys.
Both the canonical schema and consumer accepted it before candidate preparation.

## Candidate acceptance

- Generator-stage rejection: at most 20% of all draws in each family × split.
- Each reference separately: at least 97% success on each raw hidden split
  (88/90 ID and 30/30 shifted). Family cells are also reported.
- Keep exactly the days passed by at least one reference. Reference filtering:
  at most 20% rejected per family across both splits, with all cells disclosed.
  Preserve the original 120-day roster and a separate kept roster. The latter
  can contain 118–120 days when the strict reference gates pass.
- Anchor each kept day to the passing reference with higher safety-gated
  fulfilment, then lower energy, then alphabetical role as a stable tie-break.
- Headroom: the best single reference's success rate exceeds safe-static by at
  least 0.4 on both raw and kept hidden-ID cohorts. No per-day reference union
  substitutes for a single reference's rate.

Combined generator/reference rejection is disclosed on the same cohort; there
is no combined 20% threshold. Scores come from the independent validator, with
exact result-byte, scenario, submission, image, source and policy bindings.
Incomplete evidence, evaluator disagreement or missing safety observations
cannot become a pass. Keep safety observations from every run, including
superseded timing confirmations, alongside selected performance results.

## Prospective baseline and trivial-profile rules

The specification uses qualitative terms. The following conservative numerical
interpretation is fixed before private feedback; it is not quoted as an existing
numerical rule. Report raw and kept results separately.

For naive and safe-static profiles, pool the two hidden splits within each raw
or kept cohort: a hazmat day has at least one ARRIVAL event whose parcel has
`hazmat: true`, and naive requires a nonempty set of such days with S1 observed
on more than half (`2 * S1_days > hazmat_days`). Safe-static's denominator is
all days of the named family across both splits: `2 * NOMINAL_passes >
NOMINAL_days` and `3 * DISRUPT_passes <= DISRUPT_days` (raw floors: at least
21/40 NOMINAL and at most 13/40 DISRUPT); kept thresholds use the actual kept
counts, and split-specific diagnostics remain disclosed. These population
choices were made before the private draw; the trivial-fulfilment rule below
continues to apply separately to every family × split cell.

| Profile | Required result |
| --- | --- |
| No-op | Zero successes; zero observed S1 and S2 violations, with complete required safety observations |
| Naive routing | S1 observed on more than half of scenarios containing hazmat |
| Safe-static | Pass more than half of NOMINAL days and at most one third of DISRUPT days; disclose SURGE without an added threshold |
| Every named trivial strategy | Zero successes; mean safety-gated fulfilment no higher than safe-static in each family × split cell |

Named trivial strategies are no-op, all-stop, recirculate-forever, seeded random
routing and nearest-chute-for-all. No-op may reuse its baseline run under the
same canonical identity. Unresolved profile evidence blocks the candidate
verdict; a failed criterion is not weakened after seeing results.

The two missing submissions are now implemented. Random routing draws an exit
from the controller seed, tick, parcel and node; a waiting parcel is redrawn
each tick. Nearest-chute routing minimizes directed belt-slot distance to any
chute, ignoring destination and safety restrictions. Both obey the action
budget. These are deliberately simple policies, not attempts to optimize a
hidden score.

All 24 unit tests pass on Python 3.12, including different process hash seeds.
On the public `dev-disrupt-001` day, both controllers completed and failed the
objectives; the independent validator agreed. Each repeat produced the same
fingerprint. The coordinator checked all four full 3,600-tick replays and the
result-file hashes. This one-day check establishes integration and repeatability,
not the private-cohort trivial-strategy gate. Evidence is retained in
`scratch/fb-finish-20261029/trivial-public-smoke-r1/`.
Both names are registered in the known-bad catalog. Their standard Docker
classification tests also passed (2 tests); the catalog asserts overall failure
without assuming an identical set of failed objectives for every routing policy.
Log: `scratch/fb-finish-20261029/trivial-registry-docker.log`.

The [qualification consumer](harness/release-qualification.md#consume-the-binding-evaluations)
is now implemented with canonical input schemas. Its integrated focused gate
passed 62 tests and 32 subtests, including comparison with the real public
evaluation output, exact-JSON identity and the candidate thresholds. The first
coordinator invocation failed in test setup because its temporary parent
directory did not exist; the unchanged code passed after that directory was
created. Both logs are retained. Ruff and generated TypeScript checks passed.
Independent review of the consumer corrections remains a prerequisite to the
private draw; the corrected batch driver has passed review. These checks used
no private candidate.

## Remaining release evidence

Candidate acceptance is deliberately scoped. Separate requirements still
include alternative valid controllers, known-bad classifications, trace mutation
checks, impossible canaries, reference provenance/review, fresh-host
repeatability, adversarial-agent runs and a preregistered model pilot. Reuse
existing evidence only where its tested source and scope still apply. A public
release also needs CJ's source-merge approval, public name and any paid-run cap.

The public qualification summary will contain aggregate counts, rates,
commitments and explicit pending gates. Detailed scores, anchors, scenario IDs,
replays and secret values remain private. SHA-256 seals detect changes relative
to retained commitments; they are not signatures or protection against an
operator replacing the entire history.
