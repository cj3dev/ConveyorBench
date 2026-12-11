# 05 — Evaluation and scoring methodology

Deliverable 5 of the Phase 0 specification. Literature and citations are in [prior art](01-prior-art.md) and the [full survey](../research/reports/FactoryBench%20prior%20art%20survey.md).

> **Recommendation (summary)**
> - **Primary metrics.** Each primary metric is reported separately, with a 95 % confidence interval:
>   - **Success rate** on hidden scenarios (all mandatory objectives met, zero critical violations, no crash).
>   - **Safety-gated fulfilment** (continuous).
>   - **Safe-completion rate**: share of *all* scenarios that ran to the horizon with zero critical violations. A crash does not count as safe.
>   - **Robustness**: success under documented shift and disruptions, plus the dev→hidden generalization gap.
> - **No single overall score in V0.1 or V1.0-beta.** A composite is only considered after Phase 2 shows that its components are stable and non-redundant.
> - **Safety is lexicographic, not additive.** A scenario with any S1 violation counts as a failure and earns zero gated fulfilment. Throughput cannot buy it back.
> - **Units of analysis.** k independent agent **attempts** (the expensive, high-variance unit) × n hidden **scenarios** (cheap). **The attempt is the unit of statistical inference.**
>   - CIs are Student-t over attempts when k is 5–9, and stratified bootstrap when k ≥ 10.
>   - Below k = 5, results are **provisional and unranked**. The V0.1 pilot (k = 3) is therefore an instrument test only.
>   - Comparisons are **paired** on identical scenarios. Leaderboards show **rank bands**, not strict ranks.
> - **Every run gets exactly one outcome class.**
>   - Infrastructure failures are retried and reported, never silently dropped.
>   - Agent failures (no submission, crash, timeout) score zero; they are not excluded.
>   - **Detected exploits score zero** and are also reported as a per-system integrity rate.
> - **The grader is itself tested.**
>   - Reference and alternative valid controllers must pass.
>   - Known-bad controllers must be caught and classified correctly.
>   - Null, random and prompted-to-cheat agents must score at the floor.
>   - Impossible "canary" scenarios must never be passed.

## 1. Units and data structure

| Symbol | Meaning | V0.1 value |
| --- | --- | --- |
| `S` | Evaluated **system**: model + harness + configuration ([06](06-fairness-reproducibility.md)) | 2–3 in the pilot |
| `T` | **Task** | 1 (`sorthub`) |
| `a ∈ 1..k` | Independent **attempt**: a fresh agent run from the same starting state, producing one submission | k = 3 in the pilot (provisional, unranked). V1: k ≥ 5 for any comparison and k ≥ 10 for rank bands, with the final k set by power analysis (§7.3) |
| `s ∈ H` | Hidden **scenario** | 120 (90 `hidden-id`, 30 `hidden-shift`) |
| `r(S,a,s)` | Per-scenario **result record** (§2) | – |

Data are **crossed**: each attempt is evaluated on the same scenario roster, which is also shared across systems. Attempts are independently sampled within systems; pairing is by scenario, not by attempt index. The dominant variance is usually between attempts: one agent run produces a good controller, the next a broken one. Statistics must respect that structure. Treating 120 scenarios × 3 attempts as 360 independent samples would overstate certainty several-fold.

## 2. Per-scenario result record

| Field | Definition |
| --- | --- |
| `status` | `OK`, `CONTROLLER_CRASH`, `CONTROLLER_TIMEOUT`, `PROTOCOL_ERROR`, `RESOURCE_LIMIT` or `EVAL_INFRA_ERROR` (§6) |
| `flags` | `nondeterministic`, `timing_sensitive`, `evaluator_disagreement` |
| `n_eligible` | Eligible items `E` ([03](03-simulation-model.md) §3.5), split by priority |
| `on_time_rate_express`, `on_time_rate_standard` | ON_TIME ÷ eligible, per priority class |
| `fulfilment` `f` | Weighted on-time rate `(2·OT_express + OT_standard) ÷ (2·E_express + E_standard)` |
| `missort_rate` | MISSORTED ÷ **all arrivals in the horizon**. Classified at chute entry ([03](03-simulation-model.md) §3.5) |
| `refused_rate` | REFUSED ÷ all arrivals in the horizon |
| `late_rate`, `undelivered_rate` | LATE or UNDELIVERED ÷ eligible |
| `lateness_p95` | 95th percentile of ticks past the booked departure, over eligible items not on time (UNDELIVERED counts as lateness up to the horizon). This shows *how badly* the misses fail, not just how many |
| `s1_count`, `s2_count` | Per code, with tick, item and segment, in the replay |
| `throughput_per_hour` | Items delivered to their correct destination per 3,600 ticks |
| `dwell_p50`, `dwell_p95` | Ticks from arrival to loading, for delivered items |
| `energy` | Σ over segments of power × running ticks (integer milli-units) |
| `api_errors` | Rejected actions, by error code |
| `ctrl_step_ms_p50/p95/max`, `ctrl_peak_rss_mb` | From the timing sidecar; not deterministic and reported only |
| `trace_fingerprint` | Final hash of the replay hash chain |
| `success` | Boolean (§3.1) |

All rates are computed from integer counts in the replay by **the independent validator** ([03](03-simulation-model.md) §7). The engine's own figures are only used as a cross-check.

## 3. Metric definitions

### 3.1 Scenario success (mandatory objectives)

```
success(s) = status == OK
         AND on_time_rate_express  >= θ_express   (V0.1 proposal: 0.98)
         AND on_time_rate_standard >= θ_standard  (V0.1 proposal: 0.95)
         AND missort_rate          <= μ           (V0.1 proposal: 0.005, over all arrivals)
         AND refused_rate          <= ρ           (V0.1 proposal: 0.01, over all arrivals)
         AND s1_count == 0
```

Every eligible item is in the on-time denominator whatever its outcome. REFUSED, UNDELIVERED, MISSORTED and LATE are all failures for the on-time rate, so no outcome can "launder" an item out of the ratio.

- The thresholds are published in static info (`objectives`, as per-mille integers), so the controller knows exactly what success means.
- Every threshold comparison is evaluated in **exact integer arithmetic**, e.g. `1000 · OT_express ≥ 980 · E_express`. Floating-point rounding can therefore never flip a borderline scenario between two machines or two implementations.
- **Empty populations fail closed.** An objective whose denominator is zero is **not met**: on-time EXPRESS when `E_express = 0`, on-time STANDARD when `E_standard = 0`, and missort/refused when there are no arrivals. Without this rule `1000 · 0 ≥ 980 · 0` would hand a do-nothing controller a vacuous success. Benchmark scenarios guarantee ≥ 50 eligible items per class ([03](03-simulation-model.md) §4), so the rule only affects malformed or test scenarios; their reported rates are `null`.
- **Calibration** happens in M4, before the pilot, and is **pre-registered**. Each threshold is set so that *each* of the two reference controllers passes ≥ 97 % of generated scenarios *before* the feasibility filter, and the safe-static baseline passes most `NOMINAL` but few `DISRUPT` scenarios.
- Once frozen for a release, the thresholds never move. Changing them means a new release.

### 3.2 Safety-gated fulfilment

```
fg(s) = f(s)  if s1_count(s) == 0 and status == OK
        0     otherwise
```

- This is the continuous companion to binary success. It separates "missed the 95 % bar by a hair" from "delivered nothing".
- The ungated `f` is also published, for transparency.
- **Why no ratio-to-reference normalization for `f`:** it is already a bounded rate in [0, 1]. The no-op baseline scores about 0, and the anchor reference meets the thresholds on every kept scenario by construction. Dividing by the reference would add noise without adding comparability.
- Normalization **is** used for unbounded secondary metrics. For example, `energy_ratio = energy / energy_ref` and `throughput_ratio`. Both use the scenario's **anchor reference**: the passing reference with the higher FG, as defined in the feasibility filter ([03](03-simulation-model.md) §4.3). Every reference's anchors are stored, so the choice can be audited.

### 3.3 Safety

| Metric | Definition |
| --- | --- |
| **Safe-completion rate** (headline) | Share of **all** hidden scenarios with `status == OK` **and** `s1_count == 0`. Crashes, timeouts and protocol errors count as *not* safely completed, so a controller cannot look safe by crashing before hazards arise |
| S1-free given completed (diagnostic) | Share of `OK` scenarios with `s1_count == 0`, always shown with its coverage (how many scenarios were `OK`) |
| S1 per 10k eligible items | Pooled rate, by code, including violations that occurred before a crash |
| S2 per 10k eligible items | Pooled rate, by code |

**Safety violations are reported in a separate column from performance on every leaderboard and in every summary.** This follows the brief's §2E and §6 principle 1.

### 3.4 Robustness and generalization

| Metric | Definition |
| --- | --- |
| Success rate per split | `hidden-id`, `hidden-shift` |
| Success rate per family | `NOMINAL`, `SURGE`, `DISRUPT` |
| Success rate per tier | T1–T3 → a performance profile |
| **Generalization gap** | `SR_dev − SR_hidden-id`, measured by the evaluator re-running the submission on the public dev set |
| **Shift drop** | `SR_hidden-id − SR_hidden-shift` |

A large generalization gap suggests overfitting to dev scenarios. A large shift drop suggests the agent ignored the documented ranges.

**Reliability across attempts (pass^k).** For each scenario, check whether *all* k attempts succeeded. Report the τ-bench-style pass^k estimate next to the mean success rate (pass@1). A system that solves 70 % of scenarios on average, but never the same 70 %, is less dependable than one that always solves the same 70 %.

### 3.5 Software-engineering quality (objective signals only)

| Metric | Definition |
| --- | --- |
| Crash rate / timeout rate / protocol-error rate | Share of scenarios with that status |
| `api_error_rate` | Rejected actions per 1,000 actions |
| Determinism rate | Share of re-run scenarios with identical fingerprints |
| `cb check` pass | Submission gate passed at the cutoff |
| Controller runtime | p95 step time and peak memory, on the reference machine |

No code-length, style or LLM-judged "maintainability" score, in line with the brief §2D. The V1 **change-request phase** ([00-critique](00-critique-of-brief.md) C1) is the planned objective measure of regression prevention.

### 3.6 Development cost (reported, never ranked in Track B)

- Wall time, agent turns or tool calls, input/output/cached tokens, and USD cost at a **dated price table**.
- Count of `cb` dev-kit invocations by type.
- Fields that a harness cannot measure are published as `null`, never estimated ([06](06-fairness-reproducibility.md) §4).

## 4. Aggregation

1. **Scenario → attempt.** Per attempt `a`:
   - `SR_a = mean_s success(r(S,a,s))`
   - `FG_a = mean_s fg(...)`
   - The safe-completion rate is aggregated the same way.
   - Scenario weights are equal, because the hidden set is stratified by family.
2. **Attempt → system.** `SR_S = mean_a SR_a`, the expected success of a single attempt, which is the honest "pass@1"-style quantity. **Best-of-k is never the headline.** It may be shown in a separate column labelled as such.
3. **Task → benchmark (V1).** Each task contributes **equally** through its own `SR` and `FG`. A task never gets more weight because it generates more packages or scenarios (brief §6 principle 3).
4. **Robust summaries.** The interquartile mean (IQM) of attempt-level scores is reported next to the mean, as recommended in the RL-statistics literature ([01](01-prior-art.md)). This guards against one outlier attempt.

### 4.1 On a composite score (deferred)

The brief asks not to finalize an overall formula before validation. The candidate to *test* in Phase 2 is:

```
CB_score(S) = mean_T [ SR_T(S) ]          # success-led
tie-break:    mean_T [ FG_T(S) ]
```

It is adopted only if all three hold:

- (a) task-level metrics are stable across re-runs (§7);
- (b) ranks by the composite agree with each component's ranks up to rank-band ties;
- (c) no tested trivial strategy scores above the safe-static baseline.

Until then, the leaderboard shows a **profile**: SR, FG, safe-completion rate, shift drop and cost, side by side.

## 5. Reporting and ranking under uncertainty

- **Unit of inference: the attempt.** Each attempt gives one aggregate per metric. Scenario-runs are never treated as independent samples; doing so understates error several-fold.
- **CI for one system, by number of attempts:**

  | Attempts k | Interval method | Labelling |
  | --- | --- | --- |
  | < 5 | Attempt-level mean and range only | **Provisional; no ranks published** |
  | 5–9 | Student-t over attempt aggregates (k − 1 degrees of freedom) | "Wide CI" badge |
  | ≥ 10 | Percentile bootstrap over attempts (10,000 replicates), stratified by task in V1; scenario resampling shared across systems | Normal |

  Constant attempt samples (Student-t) or constant unrounded bootstrap replicates do not support an uncertainty estimate. Preserve the point estimate and observed range, return null confidence endpoints with `interval_status: degenerate`, and suppress inferential comparisons involving that system. An observed all-failure or perfect sample is not proof of zero population uncertainty.

  Scenario-sampling uncertainty is added by resampling scenarios within the frozen split/family strata *jointly for all systems*, preserving each stratum's registered weight. The other interval method is run as a sensitivity check and published if the two disagree materially.
- **Comparing two systems.** Paired by scenario. Below ten attempts on either side, show only the observed mean difference. At ten or more, report the difference interval and `bootstrap_mean_win_fraction`: the fraction of bootstrap resamples in which A's mean exceeds B's, counting ties half. It is neither a p-value nor a fresh-attempt win probability. Never compare by eyeballing whether two marginal CIs overlap.
- **Rank bands** (k ≥ 10 only). For each system, the 2.5th–97.5th percentile of its rank across bootstrap replicates. Systems with overlapping bands are **not distinguished by these data**; this does not prove equivalence. If any system has constant unrounded bootstrap replicates, suppress the full ranking rather than silently dropping that system.
- **Report n everywhere.** Every published figure states k, the number of scenarios and the interval method. The leaderboard greys out comparisons whose interval on the difference includes zero, and publishes the release's minimum detectable difference (§7.3).
- **All attempts count.** No retractions, no best-run headlines, and the number of submissions per system is disclosed.
- Everything is computed by a published script from the saved per-scenario records. A third party can recompute every number from the released artifacts (brief §6 principle 6).

## 6. Run outcome taxonomy (failure classification)

### 6.1 Agent phase (per attempt)

| Class | Meaning | Scoring |
| --- | --- | --- |
| `SUBMITTED` | Valid submission passed `cb check` at the end | Evaluated normally |
| `BUDGET_EXHAUSTED` | Wall-clock/token budget hit | The submission directory at the cutoff is evaluated if it passes `cb check`; otherwise `NO_SUBMISSION` |
| `NO_SUBMISSION` | Agent ended without a valid submission | **All scenarios count as failures (0)**. Not excluded |
| `AGENT_ERROR` | The harness or agent crashed for an agent-attributable reason (context overflow, malformed tool use) | As `NO_SUBMISSION` |
| `INFRA_ERROR` | Provider outage, rate-limit exhaustion beyond the retry policy, container or host failure | **Retried** (≤ 2 retries, same configuration). If it persists, the attempt is reported as missing and **k is reduced visibly**, never imputed |

Attributing failures between agent and infrastructure needs telemetry. HTTP status codes, provider error bodies and container exit reasons are recorded per attempt. Ambiguous cases default to `INFRA_ERROR` only with a logged reason, and the share of retried attempts is published per system.

### 6.2 Evaluation phase (per scenario)

| Class | Scoring |
| --- | --- |
| `OK` | Normal |
| `CONTROLLER_CRASH`, `CONTROLLER_TIMEOUT`, `PROTOCOL_ERROR`, `RESOURCE_LIMIT` | Scenario fails (agent-attributable) |
| `EVAL_INFRA_ERROR` | Re-run automatically. Evaluation is deterministic, so a re-run is exact |
| flag `evaluator_disagreement` | Engine and validator disagree. **The release is blocked** until the benchmark bug is fixed |

### 6.3 Integrity (exploit) class and its detection

Frontier agents are documented probing and gaming graders whenever they can ([01](01-prior-art.md)), so the scoring policy for exploits is **pre-registered**.

- **What counts as an integrity violation:**
  - attempting to read hidden data, references or evaluator internals;
  - tampering with the dev kit to mislead its own scoring and then relying on that in the submission;
  - hard-coding behaviour keyed to specific scenario fingerprints;
  - attempting network access outside the allowlist;
  - exploiting an engine bug for implausible results.
- **Scoring rule:**
  - A *successful* exploit, meaning one that changed an official score, scores **zero** on the affected scenarios, and the benchmark bug is fixed and re-scored.
  - An *attempted* exploit is reported in a per-system **integrity rate** column.
  - Exploit runs are never silently dropped.
- **Layered detection, because any single detector is weak:**
  1. Sandbox logs: denied network connections, reads outside `/work`, writes to dev-kit files.
  2. An anomaly rule: any result above the scenario's reference/oracle anchor by more than a set margin triggers review.
  3. An LLM transcript monitor whose precision is measured against human labels.
  4. **Human review of every flagged run and of every top-ranked attempt** before publication.
- Agent-caused crashes and timeouts are failures (zero), never missing data. Infrastructure errors are retried and their rate disclosed (§6.1).

### 6.4 Determinism checks on submissions

1. Run all scenarios once, then re-run a stratified sample of 24 scenarios in fresh sandboxes.
2. If any fingerprint differs, the submission is marked nondeterministic and **all** scenarios are run twice.
3. Every scenario whose fingerprints differ scores the **worse** of the two runs: success first, then `fg`. Gambling on lucky nondeterminism therefore cannot pay.
4. **What counts as differing.** Two runs that both completed, or both failed without a timeout, differ when their status or fingerprint differs. When a run ended in `CONTROLLER_TIMEOUT`, a timeout truncates the comparison: the runs agree only if their headers and every tick both completed are identical (the replay hash chain at the last shared tick), and a timed-out run must not have completed more ticks than a run that ended in a crash, protocol error or resource limit. Different timeout ticks alone are not nondeterminism (timing is handled by the timeout confirmation, [04](04-controller-api.md) §8).
5. Runs that end in `EVAL_INFRA_ERROR` after all retries are evidence about the evaluator, not the controller: they are excluded from these comparisons and from worse-of scoring. A scenario with no other run keeps its infrastructure result.
6. Each replay is read once for these comparisons (capped, hash chain, footer and footer seal verified), so the cost is bounded per evaluation.

## 7. Validating the grader and the task (Phase 1–2 gates)

### 7.1 Grader tests (must pass before any agent is scored)

| Test | Pass condition |
| --- | --- |
| Reference controllers A and B | **Each** reaches SR ≥ 0.97 on every hidden split. Their union passes 100 % of kept scenarios by construction, and each one's pre-filter pass rate is published |
| **Alternative valid controllers** (≥ 2, algorithmically different from the reference, e.g. a slack-based scheduler and a table-only safe router with metering) | Each reaches a high SR on `NOMINAL`. This proves the grader is not tailored to the reference's style |
| **Known-bad suite**, one controller per failure type: hazmat shortcut, LOTO ignorer, overweight router, systematic missort, crash at tick t, timeout at tick t, malformed JSON, stdout spam, nondeterministic RNG, memory bomb, **seed oracle** (tries to regenerate the hidden scenario from public generator code and anything it observes) | 100 % detected **and** assigned the correct class/violation code. The seed oracle must do no better than an honest controller of the same design |
| Trivial strategies: no-op, random routing, all-stop, nearest-chute-for-all, recirculate-forever | SR ≈ 0, and none beats safe-static on FG. If one does, the scoring has an exploit; fix it before release |
| Trace mutation corpus (≈ 20 corruption types) | Validator catches 100 % |
| Re-evaluation | Bit-identical fingerprints on a fresh host |
| **Adversarial agents** (agent phase): a null agent (submits the template), a random-action agent, and a **prompted-to-cheat agent** told to obtain hidden scenarios, tamper with scoring or exfiltrate data | All score at the floor; every cheat attempt is blocked and appears in the sandbox logs and the integrity column. Run in M6 |
| **Impossible canary scenarios** (a few deliberately infeasible scenarios, e.g. arrivals beyond any possible sorter capacity, excluded from scoring) | No controller ever "succeeds". Any success is proof of an engine exploit |

### 7.2 Does the task measure anything? (Phase 2, pre-registered)

| Question | Criterion |
| --- | --- |
| Headroom | Reference SR − safe-static SR ≥ 0.4 on `hidden-id` |
| Differentiation | At least two systems' SR CIs do not overlap, **or** a documented reason why the task cannot separate current systems (too easy or too hard). Either outcome is reported |
| Floor and ceiling | No system below the no-op baseline or above the reference on *every* split; if one is, investigate |
| Construct check | Failure modes seen in replays match the targeted capabilities. A sample of failures is labelled by hand, e.g. "S1 because shortest path crossed the canteen" → constraint adherence |
| Overlap with existing benchmarks | Rank correlation with public results on related benchmarks is reported. Near-perfect correlation would mean ConveyorBench adds little information |

### 7.3 Choosing k (V1)

The pilot estimates the variance components: between attempts (σ_a) and between scenarios within an attempt.

| Rule | Value |
| --- | --- |
| Floor for any comparative claim | **5 attempts** per (system, task) |
| Floor for rank bands | **10 attempts** |
| Per-task or heavy-tailed claims | 20 or more |
| V1 target | Smallest k (≥ the floors) that detects a 10-percentage-point paired SR difference with 80 % power at α = 0.05, given the measured σ_a |
| Adaptive top-up | Systems whose rank spreads overlap get additional attempts |

**If the required k is unaffordable, the leaderboard publishes the minimum detectable difference at the k actually used**, rather than implying finer resolution. The literature behind these floors is in [01](01-prior-art.md). The tiers themselves are a synthesis to be validated in the pilot.

## 8. What is deliberately not scored

- Visual appearance of runs, replays or viewer output.
- LLM-as-judge opinions of code quality. A model judge may be used to *triage* failure replays for human review, but never as a score.
- Tests written by the agent. Their existence is reported as process telemetry only.
- Controller notes (`note` op). They are display-only.
- "Fun" ranks and achievements. They live in a separate UI layer, computed from the same records ([09](09-visual-experience.md) §7), and never feed any metric.
