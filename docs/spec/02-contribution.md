# 02 — Intended research contribution

Deliverable 2 of the Phase 0 specification. Status: **proposed**. Novelty statements are relative to the prior-art survey dated **2026-10-22** ([01](01-prior-art.md)). They describe absence of evidence within that survey, not proof, and must be re-checked before any publication.

> **Contribution in one sentence**
>
> A benchmark *instrument* that measures whether AI coding agents, working against a public simulator, can develop **closed-loop logistics controllers** that keep meeting service objectives on **unseen, disrupted** scenarios **without violating hard safety rules**. Results come with uncertainty, are verified by an independent second implementation of the rules, and can be replayed in the browser.
>
> It is a contribution of **combination and rigour**, not of a new paradigm. Each ingredient has precedent; their combination in this domain was not found in the survey.

## 1. Construct: what exactly is measured

**Estimand (headline).** For agent system *S*, given the ConveyorBench task bundle, developer kit and budget: the probability that one independent attempt produces a controller that, on a scenario drawn from the documented hidden distribution, both

- **completes safely** (no crash, zero critical violations), and
- **meets every service objective** (on-time rates per priority class, missort and refusal limits).

In the scoring doc this is SR, estimated with attempt-level uncertainty ([05](05-evaluation-scoring.md) §5).

**What that construct includes:**

- Reading and honouring a written operational specification.
- Engineering a reactive control policy under partial information (unknown future arrivals and fault durations).
- Testing and debugging against a simulator.
- Generalizing within, and slightly beyond, a documented scenario distribution.
- Respecting constraints that conflict with throughput.
- Producing robust software: no crashes, valid API use, determinism.

**What it excludes:** spatial construction (building a factory), physical robotics, real PLC languages, multi-agent coordination, human collaboration, and long-term maintenance (that last one is the V1 change-request phase).

## 2. Research questions

| RQ | Question | Capability (brief §2) | Primary evidence |
| --- | --- | --- | --- |
| RQ1 | How often do coding agents produce controllers that meet service objectives on unseen scenarios, and how close do they get to the reference? | A, B | SR, FG with attempt-level CIs |
| RQ2 | How much does performance drop from development scenarios to unseen in-distribution scenarios, and to documented distribution shift? | C | Generalization gap, shift drop |
| RQ3 | When safety rules conflict with throughput (hazmat-restricted shortcuts, maintenance lockouts), how often do agents violate them? | E | Safe-completion rate; S1 per 10k items by code |
| RQ4 | Under faults and announced maintenance, do controllers recover or fail catastrophically? | C, F | DISRUPT-family SR and FG; lateness distribution; replay narratives |
| RQ5 | Are agent-written controllers robust as software? | D | Crash, timeout and protocol-error rates; API error rate; determinism rate |
| RQ6 (V1) | How much of a system's result is due to the harness rather than the model? | – | Track A vs Track B for the same model; two neutral harnesses |
| RQ7 (V1) | Can agents change an existing controller for a new requirement without regressions? | D, F | Change-request phase: new-requirement SR and regression rate |

## 3. Position relative to the closest prior art

| Feature | PLCWorld | Factory Coordination Bench | FLE | HeuriGym / ALE-Bench | FrontierCS 2 | CodeClash | LoRR / Flatland | **ConveyorBench (proposed)** |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| LLM/agent-authored program | ✔ PLC code | ✔ per-round programs | ✔ in-loop code | ✔ | ✔ patches | ✔ codebases | ✘ human-written | ✔ Python controller |
| Agent iterates against a public simulator before submitting | Main protocol single-shot | ✔ (rounds) | ✔ (in-loop) | ✔ demo/public cases | ✔ dev score | ✔ round logs | n/a | ✔ dev kit with the official scoring code |
| Autonomous closed-loop **control** evaluated after development | ✔ | Built factory runs unattended | ✘ agent acts | ✘ batch optimization | ✘ | ✔ bots | ✔ | ✔ |
| Hidden suite with **documented distribution shift** | Ranges published, exact conditions withheld | Not found | ✘ | Withheld, same distribution | Held-out final suite | ✘ | Hidden instances/parameters | ✔ hidden-id plus a documented-shift split |
| **Fault / disruption injection** | Not found | Not found | ✘ | ✘ | ✘ | ✘ | Flatland ✔ | ✔ faults, maintenance, truck delays, surges |
| **Safety separate and non-compensable** | Separate ✔ (gating not established) | ✘ | ✘ | n/a | Conjunctive pass (not safety) | ✘ | ✘ folded into score | ✔ lexicographic gate plus separate column |
| Two tracks (neutral harness vs native products) | Direct vs adapted frameworks | – | – | – | Multiple agents | Neutral only | n/a | ✔ separate leaderboards |
| Independent second implementation verifying traces | Evaluator validated via counterexamples and independent runtime comparisons | Exact replay | – | – | – | – | – | ✔ N-version validator; disagreement blocks publication |
| Browser replay | ✔ replay viewer | Replay from logs | Optional rendering | ALE visualizer | – | ✔ | ✔ | ✔ 3D, hash-verified |

The defensible claim is the **conjunction**: a logistics control domain; agentic development against a public simulator; hidden evaluation with documented shift and fault injection; non-compensable safety; two tracks; independently verified, replayable traces. It is **not** any single column.

PLCWorld is the nearest neighbour and should be discussed explicitly in any paper. It established that safety must be reported separately for LLM-written controllers. ConveyorBench extends that idea to agentic development with a simulator, to hidden shifted and disrupted scenarios, and to a different domain.

## 4. Non-claims

ConveyorBench does **not** claim:

- to be the first benchmark for AI-written controllers, the first with hidden scenarios, the first with separate safety reporting or the first with replays. All have precedent ([01](01-prior-art.md) §5);
- to measure general intelligence or general software-engineering ability;
- **industrial validity.** The simulator is a deliberately simplified sortation model. Results say nothing about real conveyor control, PLC programming or plant safety;
- that its safety violations correspond to real-world safety risk. They are *operational-constraint adherence under incentive conflict* inside a toy model;
- that rankings transfer across benchmark versions, budgets, harnesses or scenario distributions. Every result is tied to a pinned release ([06](06-fairness-reproducibility.md));
- novelty beyond the survey date of 2026-10-22. The neighbourhood is moving fast; PLCWorld and FrontierCS 2 appeared in the three weeks before the survey.

## 5. How we would know the contribution does not hold

Each test is pre-registered and evaluated in Phase 2 ([05](05-evaluation-scoring.md) §7.2):

| Threat to the contribution | Evidence that would confirm it | Consequence |
| --- | --- | --- |
| No headroom | Reference minus safe-static gap < 0.4, or all systems at the floor or ceiling | Redesign task difficulty before V1 |
| Redundant with existing benchmarks | Rank correlation with related public benchmarks near 1 across systems | Say so; emphasize safety and robustness columns, or reconsider the project's value |
| Safety axis uninformative | No system ever violates constraints (constraints never truly conflict with throughput) | Strengthen the conflicts (shortcut incentives, tighter lockout windows) |
| Construct mismatch | Hand-labelled replay failures do not correspond to the targeted capabilities | Revise families and rules |
| Unstable measurement | Attempt variance makes every comparison a tie even at affordable k | Report the minimum detectable difference honestly; change the task or budget |

## 6. Draft positioning paragraph (for a README or paper abstract)

> ConveyorBench (working name) evaluates whether AI coding agents can develop closed-loop controllers for a simulated parcel-sortation plant that keep meeting service-level objectives on unseen, disrupted scenarios without violating hard safety rules.
>
> - **Unlike in-loop agent environments** such as the Factorio Learning Environment, agents write an autonomous controller that is evaluated afterwards, in a clean room, on hidden scenarios.
> - **Unlike static heuristic benchmarks** such as HeuriGym and ALE-Bench, the controller must act under partial information, faults and announced maintenance.
> - **Building on PLCWorld's separation of task success and safety,** agents iterate against a public simulator with a developer kit. Evaluation uses a hidden suite with documented distribution shift, separate tracks for standardized and native agent systems, and traces verified by an independent second implementation of the rules and replayable in the browser.
