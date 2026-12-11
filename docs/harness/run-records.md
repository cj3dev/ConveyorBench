# Predeclared studies and canonical run records

`cb_harness.records` supplies the stdlib-only record boundary. The authoritative
contracts are [`$defs.StudyPlan` and `$defs.RunManifest`](../../schemas/conveyorbench-0.1.schema.json).
Runtime validation reads those definitions; there is no separately maintained
Python schema. Keep the repository schema available when installing this package.
A [synthetic example](../../packages/cb-harness/tests/fixtures/run_records_example.json)
shows the full shapes; its placeholder artifact hashes are not real evidence.

## Freeze before the first attempt

A study specifies the release, task/rules/generator/scorer/evaluator versions,
source commit, task-pack and practice commitments, evaluation image, lockfiles,
`evaluation_sources: {engine, validator, evaluator}` source SHA-256 commitments,
evaluation limits, scenario-set commitment and full scenario roster. Every
scenario entry has `id`, `sha256`, `split`, `family`, and `tier`. Scenario contents
and generating keys stay outside the public repository. The required
`benchmark.evaluation_policy` freezes `{submission_wall_ms, determinism_sample,
workers, hidden, controller_seed_secret_sha256}`: positive wall time/sample count,
one or two workers, hidden-artifact mode, and the controller RNG seed commitment.
Worker count matters to a shared wall-clock limit; the seed commitment binds both
controller randomness and determinism sampling. Any hidden-ID or hidden-shift row
requires `hidden: true`. The commitment records a hash, never the seed value.

`scenario_set_sha256(scenarios)`
computes the release commitment: SHA-256 of UTF-8 rows `<id>  <sha256>\n`, sorted
by scenario ID, including the final newline. `validate_plan` requires
`benchmark.scenario_set_sha256` to equal this value; a descriptive set label or
an unrelated commitment cannot replace the actual frozen roster.

All systems share the wall-clock budget, grace, safety cost cap, environment,
agent image, image lockfiles and opening prompt. `safety_cap_micro_usd: null` can
represent an unfinished study draft but blocks formal publication. `max_steps`
may be null; a nonnull bound needs observed enforcement in the build receipt.
`environment.disk_bytes` is the sum of the runner's bounded tmpfs allocations.

Each system has a display `id`, a complete `config`, and `config_sha256` computed
by `system_config_sha256(config)`. Configuration binds track, requested/configured
model, snapshot or alias observation, provider/route/endpoint, harness version and
binary/config hashes, gateway config hash, settings, command, environment names,
image, lockfiles, prompts, tools, context and fresh-attempt memory policy. A label
alone is never a system identity. Effort, thinking mode/budget, sampling, context,
compaction and requested service tier are explicit observation records.

An observation is `{status: "observed", value: ...}` or
`{status: "unknown" | "unobservable" | "not_requested" | "not_applicable", reason: ...}`.
`not_observable` is an accepted explicit synonym for `unobservable`.
Provider-unobservable values are allowed and reported honestly. Unresolved
`unknown` system/environment/provenance fields block formal publication.
An unrequested setting does not assert that the provider used any particular
value. Track A requires an observed system prompt; Track B can record a native
prompt as unobservable. Native `harness.config_sha256`, provider name and endpoint
may also use an explicit unobservable observation in place of a concrete value;
the observed receipt is never invented from the plan. A concrete claim requires a
matching receipt observation. Track A requires a concrete harness configuration
hash so an unknown hash cannot stand in for a fixed neutral harness. Prefer a
concrete runner-observed hash whenever it is available, including for Track B;
native products retain their Track B classification. In request settings, `not_requested`,
`not_applicable` and unobservable declarations cannot excuse a concrete override
seen in telemetry. Native hidden defaults remain valid when telemetry shows no
contradictory request override; an unrequested override does not establish the
provider's effective default.

`comparison_kind: "model"` requires Track A with the same harness, tools and
prompts; `"system"` describes whole systems. Tracks cannot share a study.
`primary_endpoint` is `"hidden-id:SR"`. Freeze `primary_contrast: [systemA, systemB]`
before running, or use null for a descriptive-only study. Neither this module nor
the seal grants permission for post-hoc contrasts or ranking.

Original attempts have unique `{id, system_id, index}` entries, with contiguous
one-based indices per system. `planned_order(plan)` rotates sorted system IDs
left by index minus one in each index block: A1, B1, B2, A2, A3, B3. Missing slots
never disappear from the denominator. Retry rules allow only `INFRA_ERROR`, with
`max_retries` between zero and ten, declared before the first trial.

## API and lifecycle

```python
from cb_harness.records import (
    AttemptLedger, build_run_manifest, canonical_json, finalize_run_manifest,
    load_plan, planned_order, scenario_set_sha256, seal_document, system_config_sha256,
    validate_plan, validate_run_manifest, verify_seal,
)

# Prepare config hashes and order, then commit the plan before running anything.
for system in draft["systems"]:
    system["config_sha256"] = system_config_sha256(system["config"])
draft["planned_order"] = planned_order(draft)
draft["benchmark"]["scenario_set_sha256"] = scenario_set_sha256(draft["scenarios"])
plan = seal_document(draft)
validate_plan(plan)
plan_path.write_bytes(canonical_json(plan))

# Persist the registration before handing control to the runner.
ledger = AttemptLedger(load_plan(plan_path), ledger_path)
registration = ledger.register("A1", registered_utc_ms=operator_clock_ms)
# Run the isolated build; its declared.plan_sha256 must equal plan.seal.value.
manifest = build_run_manifest(plan, attempt_dir / "build-receipt.json",
                              registration=registration)

# Only valid cutoff submissions need evaluation. Failure rows need no fake files.
if manifest["submission_sha256"] is not None and manifest["outcome"]["class"] in (
    "SUBMITTED", "BUDGET_EXHAUSTED"
):
    manifest = finalize_run_manifest(
        manifest, plan=plan,
        evaluation_manifest_path=attempt_dir / "eval/manifest.json",
        results_path=attempt_dir / "eval/results.json",
        eval_start_utc_ms=eval_start_ms, eval_end_utc_ms=eval_end_ms,
    )
# Resolve evaluation infrastructure failures before writing a terminal record
# when recovery is possible. Terminal records cannot be silently replaced.
(attempt_dir / "attempt.json").write_bytes(canonical_json(manifest))
ledger.record(manifest)
```

`seal_document` returns a deep copy and replaces any prior seal. `verify_seal`
returns false on a content mismatch and raises `RecordError` on malformed input.
`load_plan`, `validate_plan` and `validate_run_manifest` raise `RecordError` on
invalid data. `load_document(path)` provides strict JSON parsing without semantic
validation; `file_sha256(path)` hashes raw file bytes.

Canonical bytes use sorted keys, compact separators, UTF-8 and no NaN. Floats
(including `1.0`), duplicate JSON keys, non-string object keys, surrogate strings,
non-JSON types and integers outside ±(2^53−1) are rejected. Records are bounded to
16 MiB and 64 nesting levels. The seal is SHA-256 of canonical bytes with `seal`
removed. Thus `plan_sha256` is `plan.seal.value`, **not** a hash of the formatted
plan file. File checksums, by contrast, hash exact bytes.

`build_run_manifest(plan, receipt, *, registration, telemetry=None)` accepts a
trusted, prevalidated `cb-build/0.1` receipt path or dictionary. A path binds exact
file bytes; a dictionary binds canonical bytes. Runner receipt files should use
canonical bytes without a trailing newline for these identities to match. The
optional telemetry argument is a consistency assertion: it must equal telemetry
derived from the receipt and cannot override it. Wrong declared plan/system
identities are rejected. Missing or different observed configuration is retained
in `receipt_binding: {complete, issues}` and blocks publication. The receipt hash
also binds runner source, observed task pack, environment, logs and integrity
checks that are not copied into the small run record.

The observed receipt binding uses `image.harness_config_sha256`,
`config.network_policy_sha256`, `gateway.provider_name`, `gateway.endpoint`, and
`config.settings.{temperature_milli,top_p_milli,context_window_tokens,compaction}`.
The runner's harness hash commits its executed command (excluding the separately
hashed opening prompt) and non-secret environment values. The network policy hash
is recomputed from canonical `{network: config.network, sandbox_argv:
config.sandbox_argv}` before comparison with the plan. A missing observation of a
concrete claimed field is a publication blocker. Neither a route alias nor an
absent provider name is relabeled as an observed provider identity. The runner's
`not_observed` reason `"varies across requests"` is explicit variation evidence,
not an unobservable default; it blocks publication for that setting.

A model snapshot is an identity, not a request setting. Its schema accepts
`observed` with a nonempty identity string, `unobservable`/`not_observable`,
`not_applicable`, or `unknown` with a reason. `not_requested` is invalid.
`unknown` is usable for diagnosis but blocks formal publication; `not_applicable`
means no snapshot identity applies and cannot excuse an available provider report.

A claimed observed snapshot must match every `gateway.model_upstream_reported`
ID. For every nonobserved snapshot status, even one concrete reported model creates
a binding issue; mixed model reports are also blocked. If the provider exposes a
snapshot, learn it from separate preflight evidence and freeze it in the plan
before the study. This may require preflight work before registration and can
block a study if an alias changes later. Do not repair the frozen declaration after
seeing outcomes. A provider that truly cannot report a snapshot can retain an
explicit unobservable declaration without inventing an identity.

Missing reported identity normally blocks an attempt under an observed snapshot
expectation. Two narrowly evidenced failures can still count: a zero-request failed
build, or a build without a canonical submission whose every request was cancelled
at shutdown. The latter requires `gateway.cancelled_at_shutdown` to equal the
positive summary request count, all requests denied and attributed to configuration
groups, complete rows and wait accounting, and every request accounted solely as
`reservation_upper_bound` (after provider contact) or `not_charged` (before contact).
Groups consisting only of `not_charged` requests must cost exactly zero. Group
request, denial, missing-usage and cost counts must agree exactly, with no observed
usage and complete spend matching the ledger.
Integers and booleans are distinct; missing or malformed evidence fails closed.

These are counted zero-score failures with missing provider identity evidence:
`NO_SUBMISSION`, `AGENT_ERROR`, or `BUDGET_EXHAUSTED` without code. Model provenance
remains explicitly `unobservable`; the frozen expected snapshot is never promoted
to a claimed observation. The cancellation exception requires a null receipt
submission hash, even if invalid exported code could otherwise be discarded for
scoring. Submitted/evaluated attempts, partial cancellations, ordinary completed
requests without model reports, and incomplete request accounting cannot use it.
Any concrete mismatching model remains a blocker, including on failures. All
settings, harness, boundary and other publication checks remain in force.

`finalize_run_manifest` requires `plan=plan` (including rejecting explicit None).
It reads each artifact once and hashes the full evaluation
manifest and full results file, including all safety evidence. Its exact output
fields are `evaluation: {manifest_sha256, results_sha256, complete}`. It checks the
required `submission_sha256`, evaluation image and limits. The evaluator's
`evaluation_policy` must exactly equal the frozen `benchmark.evaluation_policy`,
including worker count and seed commitment; numeric coercion is not allowed.
This binding does not change timeout/completeness classification. It requires
`manifest.code_identities[component].source_sha256` to match every frozen
`benchmark.evaluation_sources[component]`; missing or changed source identities
are rejected. Version strings remain descriptive and cannot replace these hashes.
It always checks the exact scenario IDs and content hashes, and requires the
evaluator's `scenario_set_sha256` to equal the verified plan roster commitment.
Duplicate scenario IDs,
missing/extra scenarios and changed hashes are rejected. An incomplete evaluation,
nonempty `publication_blockers`, evaluator disagreement, unchecked determinism,
or `EVAL_INFRA_ERROR` remains a diagnosed incomplete record. Finalizing twice is rejected. Comparison must verify
these artifact hashes again and validate their result/safety semantics. The
`nondeterministic` controller flag alone does not block publication: the existing
policy retains worse-of evaluation evidence. Null/malformed result flags are
rejected with `RecordError`.

The two paths must come from one evaluation. The evaluator manifest's
`result_artifacts["results.json"]` must equal the SHA-256 of the results file, and
its `successes` must equal the number of rows with `success: true`; otherwise
finalization raises `RecordError`. Every row needs a boolean `success`. This
catches a wrong `results_path` and an edit of one file. It does not authenticate
the evaluator. Completeness is fail-closed: `publication_blockers`,
`incomplete_reasons`, `evaluator_disagreements`, `infra_only` and
`determinism_unchecked` must each be present and exactly `[]`, and
`frozen_scenario_set_sha256` must equal the plan's `scenario_set_sha256`. An absent
or wrongly typed field gives `complete: false`, the same as a reported gap.

The development budget is checked against the observed timestamps:
`agent_end_utc_ms - agent_start_utc_ms` may be at most
`(wall_clock_s + grace_s) * 1000 + BUDGET_STAMP_SLACK_MS`. The slack is 30,000 ms,
the allowance for the runner to revoke the token, freeze the container and stamp
the time after the deadline. `build_run_manifest` records a longer attempt with the
binding issue `budget:exceeded`. Publication validation re-derives the check from
the timestamps, so a record that omits the issue is refused as well.

`validate_run_manifest(manifest, plan, publication=True)` additionally requires
complete receipt binding, observed timing, a frozen safety cap, resolved identity
metadata and complete available evidence. Submitted code needs complete evaluation
and evaluation phase dates. `NO_SUBMISSION`, `AGENT_ERROR`, and
`BUDGET_EXHAUSTED` without valid code require no evaluation. Comparison generates
their all-zero performance rows; physical violation observations remain unobserved.
Gateway attempts need the summary and spend ledger commitments, complete attributed
cost, ledger agreement and complete provider throttle accounting. More than 20%
provider throttle requires `INFRA_ERROR`; the exact integer decision is
`throttle_ms * 5 > wall_clock_s * 1000`. The receipt's raw `gateway.throttle_ms`
must match the summary; rounded permille is display-only. In particular,
720001 ms out of 3600 seconds exceeds the limit even though its displayed fraction
rounds down to 200 permille. Gateway waits never qualify for this rule.

## Ledger reconciliation

An optional ledger path enables locked, append-only, fsynced JSONL events. Every
event is sealed and commits the previous event (or the plan seal for the first).
Readers reload the journal; stale writer instances cannot reuse a registered ID.
The operator must retain a checkpoint of the journal head to detect deletion of
its suffix. In-memory ledgers are suitable for tests, not durable precommitment.

- `.register(id, registered_utc_ms=..., retry_of=None)` registers an original in
  planned order. For a retry, supply a new ID and the previous failed attempt ID.
  Only a terminal infrastructure failure can be retried. Branching retries, reuse
  of original slots and retries beyond the frozen bound are rejected.
- `.record(manifest)` appends exactly one terminal per registered attempt and
  verifies every identity/registration commitment. Receipt reuse is rejected.
  Independently registered attempts may legitimately have identical submission,
  evaluation-manifest and results checksums.
- `.entries`, `.registrations`, `.terminal_records` return deep-copied lists.
  Terminal events contain the entire sealed manifest. Earlier infrastructure
  failures remain present when a retry succeeds.
- `.counts()` returns each system's `k_planned`, `k_registered` (original slots),
  `k_completed`, `k_missing`, `pending`, `unattempted`, `retries`, `infra_errors`,
  `no_submission`, and `agent_errors`. Completion counts the latest terminal in a
  slot's retry chain; infrastructure loss and incomplete evaluation stay missing.
- `.reconcile(manifests)` rejects duplicate, omitted, extra or changed terminal
  records and pending registrations. Unattempted slots remain `k_missing` in the
  returned counts. Comparison must withhold inferential claims while slots are
  unresolved; this module does not compute ranks or statistical intervals.
- `.head()` returns `{ledger_head_sha256, ledger_entries}` for the journal as last
  read: the seal of its last event (the plan seal when empty) and the event count.
  It does not reload, so after `.reconcile` it names the snapshot the counts came
  from. The comparison report prints both, and `compare_study(..., ledger_head=...)`
  refuses another head. This is the checkpoint that detects a deleted suffix.

## Telemetry and trust limits

`telemetry_from_summary(summary, summary_sha256=..., ledger_sha256=...,
provenance=...)` extracts bounded evidence. It retains every validated gateway
configuration group: configured model, effort, thinking, requested/reported tier,
pricing identity/source/date, usage, reasoning observations, cost bases, partial
subtotals and completeness counts. Unknown/request-default sentinels are retained.
An arbitrary floating-point summary field is not copied into the canonical record;
its raw artifact can be hashed separately. Missing usage is not zero usage.
Incomplete total cost is null, even when known subtotals exist. Reservations and
metered estimates retain their distinct cost bases and are not invoices.

Seals provide tamper evidence, **not authentication**, proof of wall time, proof of
an honest operator, or proof that the plan existed before seeing results. Publish
or independently timestamp the plan commitment before the first trial; protect
the operator ledger, its head checkpoint, build receipts and evaluator artifacts
outside the agent sandbox. Never treat an agent-created receipt or self-reported
evaluation as trusted evidence. A complete internally consistent fabrication is
still possible if an operator can replace all commitments and records. The
comparison consumer owns authentication policy, artifact loading, result semantics,
safety aggregation and statistical claim permissions.

No paid model calls, private exam access, deployments or model ranking are part of
this record implementation. The focused tests use synthetic records and no Docker.
