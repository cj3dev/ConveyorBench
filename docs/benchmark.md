# ConveyorBench: a benchmark for AI-written factory controllers

**Technical report, V0.1. Updated 2026-11-24.** The exam has qualified. A formal pilot still needs to establish whether it measures reproducible differences between AI systems. For an introduction, read the [guide](GUIDE.md).

**Exam validity, 2026-11-24:** the exam drawn for validity protocol 3 is qualified: 120 of 120 days solvable, grading agreement on all 1,488 episodes, zero passes for five trivial strategies, both baselines within their pre-registered profiles. Four earlier attempts failed and stay on record ([history](validation/README.md)).

## 1. What problem this addresses

The practical decision is narrow: **which model-and-harness configuration is better at turning written operating rules into a program that keeps working under unfamiliar workloads?** The agent must discover useful control logic during development; its frozen program must react during evaluation. Logistics supplies concrete constraints: parcels arrive in surges, belts jam, maintenance closes sections, and some actions are forbidden regardless of throughput.

ConveyorBench asks one question: **can an AI coding agent develop, from a written specification and a public simulator, a controller that keeps meeting service objectives on unseen, disrupted days without breaking hard safety rules?**

It is deliberately narrow. It does not measure general software engineering, and it makes no claim about real plants (see §8).

## 2. The task: SortHub

A simulated parcel-sorting plant. Parcels arrive at inbound docks, ride belts through merges and diverters, and must reach the chute for their destination before the booked truck leaves. A day is 3,600 integer ticks.

- **Disruptions:** frozen belts, stuck diverters, blocked chutes, delayed trucks, demand surges, and announced maintenance lockouts.
- **Objectives:** per-priority on-time rates, and limits on missorted and refused parcels.
- **Safety:** hazmat must not enter the canteen-bridge lane; a parcel on a belt when its lockout begins is a critical violation. Doing nothing does not earn a passing score: throughput objectives still apply.

The rules are written in `task/docs/rules.md` with worked examples that the test suite checks against the engine.

## 3. How a run works

A run has two phases that never overlap.

**Build phase.** An agent receives the task pack: `TASK.md`, the rules, the API, 24 public dev days, two example controllers, a submission template, and the `cb` developer kit. The kit contains the same scoring code the official evaluator uses, so the agent can measure itself on dev days. The agent works under a wall-clock budget and leaves a Python controller in `submission/`.

**Evaluation phase.** The controller is frozen. In V0.1 the controller is a **program that responds every tick**: it implements `reset` and `step`. The engine sends it an observation (never the future), and it returns actions, 3,600 times per day. **No AI model runs during evaluation.** The model's only contribution is the code it wrote earlier.

The evaluation path:

1. Only `submission/` leaves the build environment, as a content-hashed archive, imported with safe extraction (no links, devices, path traversal, oversized files).
2. A trusted evaluator runs the deterministic engine. The controller runs alone in a hardened container that never sees scenario files.
3. An independently written validator, which does not import the engine, recomputes every score from the recorded replay.
4. A disagreement between engine and validator is flagged and blocks publication.

The engine is integer-only and has no clock or runtime randomness. A deterministic controller produces identical trace fingerprints on repeated evaluation; controller nondeterminism is separately checked and reported.

## 4. Scoring

The primary endpoint is the pass rate on 90 ordinary hidden days. The report gives the pass rate on the 30 unusual-layout days separately, alongside safety and fulfilment.

- **Success** per day: the day finished normally, every objective is met in exact integer arithmetic, and there are zero critical safety violations. Empty denominators fail closed.
- **Safety-gated fulfilment:** the weighted share of eligible parcels delivered on time. Each express parcel counts twice and each standard parcel once. The score is zero if the day ends abnormally or has a critical safety violation.
- **Safe-completion rate** and violation rates by code, in their own column.
- **Robustness:** success on in-distribution days versus days with documented shift (for example unusual layouts), and the gap between dev and hidden days.

The unit of statistical inference is the **fresh coding attempt**, with shared scenarios accounted for in resampling. Repeating one controller does not create another model attempt. Three attempts per system are an instrument test. Below ten, paired differences remain descriptive; constant resamples receive no inferential interval. Only a predeclared primary contrast receives an inferential comparison. Best-of-k is never the headline. The [comparison protocol](comparing-results.md) explains missing attempts, failed builds, retry costs and the limits of the intervals.

## 5. Public code, private active exams

The owner has adopted this policy. Code, rules, the generator and the 24 practice days are public. The scored days, the **active exam**, are a secret fresh holdout, rotated each release; when a release retires, its exam is published and becomes practice material. Knowing the public rules and generator and optimizing for them is fine. Obtaining the exact private future of a scored day, or tampering with seeds, scores or the evaluator, is not.

A full replay of an active day would leak it, so such replays are never published, and any day whose replay has been shown is retired from scoring. Exam feedback is bounded (the numeric bound is not yet set). Commitment hashes published before scoring show the set was not swapped, but cannot alone prove honest scores. Details and enforcement status: [evaluation-integrity.md](evaluation-integrity.md).

## 6. Status: what exists and what does not

| Component | State |
| --- | --- |
| Deterministic engine, rules documentation, golden traces | Implemented, tested |
| Independent validator (official scorer) | Implemented, tested |
| Scenario generator and 24 dev days | Generator 0.6 produced the qualified protocol 3 exam. Earlier results remain in the [validation history](validation/README.md). |
| `cb` dev kit, local runner, baselines | Implemented |
| Clean-room evaluator with hardened controller container | Implemented (intended for maintainer-run code) |
| 3D replay viewer | Implemented |
| Model gateway | Records bounded request metadata and accounts for spend outside the sandbox. |
| Study plan, run manifest and attempt ledger | Bind each registered build to its configuration, receipt and evaluation artifacts. |
| Registered comparison command | Checks the roster, retries, configuration and evidence before reporting a formal comparison. |
| **Sealed BUILD sandbox for agents** | Implemented and reviewed; exercised with fake inference only |
| **Qualified private exam** | **Yes**, since 2026-11-24: 120 days drawn with generator 0.6 ([validity protocol 3](validation/validity-3/RESULT.md)) |
| **Isolation for untrusted public submissions** | **Not built**; third-party submissions are not accepted |
| Agent pilot, any published AI result | **Not done** |

Historical public-key calibration: reference A passed 88/90 development and 89/90 shifted days; reference B passed 89/90 and 87/90. Reference B's shifted SURGE subset was **27/30**. The owner accepted the 87/90 overall exception; the earlier 29/30 description was incorrect. This is not qualification of a private exam. The [generator release note](generator-0.2.md) preserves the distinction.

Generator 0.3's separate, committed public holdout rejected 12/72 ordinary draws (16.7%) and
17/77 shifted draws (22.1%), exceeding the working 20% limit for shifted days. The failed
holdout is retained and consumed; it was not rerolled. [Protocol and full counts](generator-0.3.md).

## 7. Planned agent runs

API access through the gateway is the accepted path in principle. The implemented [run-record contract](harness/run-records.md) records:

- provider, model and exact version or snapshot, reasoning effort, and inference or service mode;
- UTC date of the run, and the harness name and version;
- tokens used, cost and the pricing date;
- the actual budgets: wall-clock and any spend cap.

The approved public practice session gives Claude Code and Codex CLI up to 15 minutes each on the same task, with $20 total across both. Before the official pilot, maintainers will use those measurements to set a common emergency ceiling for the 60-minute build. Report cost and elapsed time for each system. [Budget policy](spec/06-fairness-reproducibility.md#34-budget)

## 8. Limitations and non-claims

- **Pilot validity.** Whether the task separates good from bad systems is untested. The pilot must show headroom between reference and baseline, stable measurement, and a safety axis that actually bites ([spec 02](spec/02-contribution.md) §5).
- **Saturation.** If systems score near the ceiling, the benchmark stops discriminating. Release rotation and wider ranges are the planned response, not a guarantee.
- **Scope.** V0.1 writes a controller once and does not test debugging a live system, change requests or maintenance. It does not measure industrial software engineering as a whole.
- **No industrial validity.** The simulator is a simplified model. Results say nothing about real conveyors, PLC code or plant safety.
- **Not tamper-proof.** No claim of security completeness is made. See the table in §6 and [evaluation-integrity.md](evaluation-integrity.md).
- **No formal comparisons.** There are no formal comparisons with other benchmarks here (§9 is informal context only), and no claim to be the first of any kind.
- **Conflict of interest.** The design was drafted with help from AI systems whose vendors' products it may later rank. Mitigations are listed in [spec 06](spec/06-fairness-reproducibility.md) §9.
- **Reviewer spot-checks, not proof.** Cross-vendor reviews found and fixed many defects; they do not show the absence of others.

## 9. Related practice (sourced, not a survey)

Other benchmarks handle the same leakage and cheating problems in different ways. The three primary sources below were checked on 2026-10-24. The full prior-art survey is [spec 01](spec/01-prior-art.md).

[PLCWorld](https://arxiv.org/abs/2610.02982), checked on 2026-10-29, already evaluates generated control programs in closed-loop environments and reports task success and safety separately. ConveyorBench does not claim to invent that evaluation paradigm. Its intended contribution is a small, inspectable task, reproducible comparison machinery and visual explanations of concrete failures. Whether those help users choose configurations remains an empirical question.

- **SWE-bench Pro, public V2** ([Scale leaderboard, 22 Sep 2026](https://labs.scale.com/leaderboard/swe_bench_pro_public_v2)) restricts agent egress to inference only with web access disabled, re-grades in fresh images, and gates tasks two-sided with reference and empty solutions. It notes residual risks: verifier execution and a trusted relay.
- **LiveCodeBench** ([site](https://livecodebench.github.io/)) dates contest problems so evaluation can use slices after a model's training cutoff, and keeps adding fresh tasks.
- **Terminal-Bench** ([leaderboard integrity update](https://www.tbench.ai/news/leaderboard-integrity-update)) documents agents using solutions downloaded from the internet, now requires transcripts of passing trials, audits them, and zeroes or removes violating results.

ConveyorBench's rotation of secret exams resembles LiveCodeBench's freshness, its inference-only gateway design resembles SWE-bench Pro V2's egress rule, and its integrity column and audit plan resemble Terminal-Bench's. Local fake-provider tests exercise the gateway in sealed runs; no paid model study has run. None of these practices prevents contamination or cheating outright, and none is claimed to here.

## 10. Licence and naming

Code is licensed Apache-2.0 ([LICENSE](../LICENSE)); documentation and task text CC BY 4.0 ([LICENSE-DOCS.txt](../LICENSE-DOCS.txt)). The licence texts are the unmodified official texts. Unless otherwise marked, machine-readable assets and code examples follow Apache-2.0; repository documentation and task prose follow CC BY 4.0. Third-party material retains its own notices. Nothing has been published. "ConveyorBench" is the public name. A bounded public search found no conflicting project; that is not a trademark clearance. See [brand notes](brand/BRAND.md).

## 11. Where to read more

[Specification](spec/00-README.md) · [Simulation model](spec/03-simulation-model.md) · [Controller API](spec/04-controller-api.md) · [Scoring](spec/05-evaluation-scoring.md) · [Fairness and reproducibility](spec/06-fairness-reproducibility.md) · [Architecture and security model](spec/07-architecture.md) · [Evaluation integrity](evaluation-integrity.md)
