# 01 — Prior art: research comparison

Deliverable 1 of the Phase 0 specification. This is the decision-relevant synthesis. The full sourced survey is in [`../research/reports/FactoryBench prior art survey.md`](../research/reports/FactoryBench%20prior%20art%20survey.md).

> **Key findings (surveyed 2026-10-22)**
> - **The neighbourhood is crowded, and one neighbour is close.** PLCWorld (2 Oct 2026) already evaluates LLM-written controller programs in closed-loop plant simulation and reports task success and safety violations separately. FactoryBench must cite it and position against it. "First benchmark for agent-written industrial controllers" would be false.
> - **"Agent writes a program offline; a simulator scores it on unseen cases" is established.** Examples: HeuriGym, ALE-Bench, CodeClash, FrontierCS 2, AlphaEvolve's data-centre heuristic, two industrial controller-synthesis method papers.
> - **What we did not find** (absence of evidence within this survey, not proof): a benchmark that combines all of the following.
>   - a *logistics/sortation* control domain;
>   - coding agents iterating against a *public* simulator;
>   - a *hidden* scenario suite with documented distribution shift and fault injection;
>   - *non-compensable* safety;
>   - *two tracks* (neutral harness vs native products);
>   - deterministic, verifiable browser replays.
>
>   That combination is the defensible contribution ([02](02-contribution.md)).
> - **Integrity is the hard part.** Frontier agents are documented reward-hacking, reading answer keys, mining git history and searching the web for solutions on other benchmarks. The isolation and grader-testing designs in this spec follow directly from those incidents.
> - **Both names are taken.** "FactoryBench" is an existing arXiv benchmark (May 2026) with a PyPI package and Hugging Face datasets, and a Factorio-style "Factory Coordination Bench" uses `factorybench` URLs. "ChaosBench" is a 2024 climate benchmark. The public name became ConveyorBench ([brand notes](../brand/BRAND.md)).

## 1. Method and limits

- **Five parallel research lanes** on 2026-10-22, each limited to primary sources (papers, official repositories and docs):
  1. optimization/heuristic code benchmarks;
  2. LLM agents in simulated environments (plus the name check);
  3. control and logistics competitions and LLM-for-PLC work;
  4. agent-evaluation harnesses and sandboxing;
  5. benchmark validity and statistics.
- **Limits:**
  - Pages were read through a summarising fetch tool, so exact figures should be spot-checked against the linked source before being quoted publicly.
  - Some sources were unreadable (OpenAI pages returned 403; some PDFs failed). Each lane lists its gaps.
- **Coordinator spot-checks** of load-bearing claims are recorded in §7.

## 2. Comparison of the closest prior art

| Item (date) | What the agent produces | How it is evaluated | Hidden / held-out cases | Safety separate from performance? | Repeats / uncertainty | Replay / visuals | Source |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **PLCWorld** (Oct 2026) | IEC 61131-3 PLC program (single-shot in the main setting) | Closed-loop plant simulation, repeated PLC scans; Motion Control and Material Handling suites | Conditions vary within published ranges; exact configurations withheld | **Yes** (Task Success vs Safety Violation Rate) | 3 generations per task; CI method in appendix | Replay viewer | [arXiv 2610.02982](https://arxiv.org/abs/2610.02982), [project](https://yunji0516.github.io/PLCWorld/) |
| **Factory Coordination Bench** (Oct 2026) | Python program per round, solo or up to 8 agents | Deterministic Factorio-2.0-matched simulator; pass if production holds after agents stop | Not found | No | Scripted reference teams only; no model results yet | Exact replay from logged build calls (per survey) | [site](https://sachinkesiraju.com/factorybench), [repo](https://github.com/sachinkesiraju/factorybench) |
| **Factorio Learning Environment** (2025–26) | Python code executed in-loop each step (REPL) | Lab-play throughput tasks; open-play production score | None found (public tasks, seeded maps) | No | v1: 4 runs mean ± std | Optional rendering | [arXiv 2503.09617](https://arxiv.org/abs/2503.09617) |
| **CodeClash** (2025–26) | A codebase evolved over rounds | Headless arena tournaments after each edit phase (Halite, RoboCode, BattleSnake…) | Opponent code hidden; no scenario suite | No | 10 tournaments per pair per arena; bootstrap Elo | Trajectory viewer and replays | [arXiv 2511.00839](https://arxiv.org/abs/2511.00839), [site](https://codeclash.ai/) |
| **HeuriGym** (2025–26) | Python heuristic, iterated on demo instances | Combinatorial-optimization instance sets; Quality-Yield Index | Withheld evaluation set (218) plus private sets | n/a (feasibility enters as "yield") | Temperature 0; no repeats | None found | [arXiv 2506.07972](https://arxiv.org/abs/2506.07972) |
| **ALE-Bench** (2025) | C++/Python/Rust program in a timed session (up to 4 h) | AtCoder Heuristic Contest judge; Elo-like performance | Private evaluation cases | n/a | One run per model | Visualizers | [arXiv 2506.09050](https://arxiv.org/abs/2506.09050) |
| **FrontierCS 2** (21 Oct 2026) | Repository patches | A separate Judge keeps the evaluator, held-out final suite and reference private; agent sees only a development score | **Yes** (held-out final suite) | Conjunctive pass: a higher score is not a pass if any metric or workload falls short | 12 agents; per-run pass rates | Not described | [arXiv 2610.29932](https://arxiv.org/abs/2610.29932) |
| **RE-Bench** (METR, 2024; archived) | ML research-engineering solutions | Scoring functions normalized 0 = starting solution, 1 = reference | Scoring function visible to agents | n/a | Bootstrap CIs | – | [arXiv 2411.15114](https://arxiv.org/abs/2411.15114) |
| **MLE-bench** (OpenAI) | Kaggle competition submissions | Private Kaggle-style test sets | Yes | n/a | ≥ 3 seeds, mean ± SE | – | [arXiv 2410.07095](https://arxiv.org/abs/2410.07095) |
| **League of Robot Runners** (2023–26) | Warehouse multi-agent path-finding planner (human-written) | Per-call wall-clock budgets on fixed hardware, with documented fallbacks | 12 instances over 7 public maps, hidden until season end | No | Ratio to virtual best, summed | JSON log + PlanViz viewer | [evaluation](https://raw.githubusercontent.com/MAPF-Competition/web_resource/main/evaluation.md), [PlanViz](https://github.com/MAPF-Competition/PlanViz) |
| **Flatland** (2019–26) | Railway scheduling policy | Per-step limits in a fixed container; malfunctions | Hidden scenario and malfunction parameters; one shared hidden seed | No (violations folded into score) | Normalized per scenario | Trajectory snapshots and logs | [ECML 2026 eval](https://flatland-association.github.io/flatland-book/challenges/ecml2026/eval.html) |
| **Battlecode** (MIT) | Java bots | **Deterministic compute**: bytecodes counted per basic block | Not established | No | Match wins / Elo | FlatBuffers replay + TypeScript client | [RobotMonitor](https://github.com/battlecode/battlecode26/blob/master/engine/src/main/battlecode/instrumenter/inject/RobotMonitor.java), [schema](https://github.com/battlecode/battlecode26/tree/master/schema) |
| **DynaSchedBench** (2026) | Online step-wise scheduling decisions (in-loop) | Calibrated instance generator (Schedule Stress Index) | Calibrated strata | n/a | Not read | Gantt visualization | [arXiv 2605.27566](https://arxiv.org/abs/2605.27566) |
| **Steel-rolling controller synthesis** (2026, method paper) | Python controllers for a physics-simulated process | 52 runs, cross-validation, out-of-distribution conditions | OOD conditions | Safety properties proved by an automated audit | 52 runs | – | [arXiv 2603.20537](https://arxiv.org/abs/2603.20537) |
| **AlphaEvolve data-centre heuristic** (2025) | Evolved scheduling heuristic | Data-centre simulator on historical workloads | Tested on unseen recent workloads | n/a | – | – | [arXiv 2506.13131](https://arxiv.org/html/2506.13131) |
| **Vending-Bench 1/2/Arena** (2025–26) | Tool calls, in-loop | Long-horizon business simulation | None | No | About 5 runs | None found | [arXiv 2502.15840](https://arxiv.org/abs/2502.15840) |

## 3. Closest neighbours and the concrete differences

| Neighbour | What it shares with FactoryBench | What differs |
| --- | --- | --- |
| **PLCWorld** | Agent-written controller; closed-loop plant simulation; task success and safety reported separately; withheld exact conditions; replays | PLC Structured Text; single-shot generation in the main protocol (no simulator access while developing); motion and material-handling cells. FactoryBench: coding agents *iterate* against a public simulator in a sandbox; Python controller; routing/scheduling/fault-recovery logistics; documented-shift hidden split; two tracks; clean-room evaluator with an independent validator |
| **Factory Coordination Bench** | Factory theme; deterministic simulator; programs from LLMs; exact replay | Multi-agent coordination, building in a Factorio-like world, programs per round (agents act during the run). FactoryBench: a single offline controller that runs autonomously on unseen scenarios |
| **FLE** | Factory theme; code as the action language | In-loop acting and building; no hidden scenario suite; no separate safety axis |
| **HeuriGym / ALE-Bench / FrontierCS 2** | Offline program, hidden evaluation, iteration on public cases | Static optimization instances (no closed-loop control under disruptions); no safety axis. FrontierCS 2's private-judge split is the closest *protocol* precedent for our clean room |
| **CodeClash** | Agents edit code; a simulator runs it headlessly; replays; neutral harness | Adversarial relative scoring (Elo) rather than absolute objectives; no hidden scenario suite |
| **League of Robot Runners, Flatland** | Online controllers for logistics, with hidden instances and disruptions | Human competitions, not LLM benchmarks; safety folded into score |
| **Controller-synthesis method papers** (steel rolling; AGV/production scheduling) | LLM-written controllers scored in simulation, including out-of-distribution and fault robustness | Method papers optimizing one system, not a benchmark comparing agent systems |

## 4. Infrastructure and methodology prior art used by this spec

| Topic | Finding | Used in |
| --- | --- | --- |
| **Harbor** | About 40 native agent CLIs plus the neutral Terminus-2 and mini-swe-agent. Opt-in separate-verifier mode since May 2026 (artifacts are "still untrusted input"; default for new tasks from v0.25). Telemetry on by default. Pre-1.0 churn | [07](07-architecture.md) §3.4 — [docs](https://docs.harborframework.com/tasks/separate-verifier.md), [repo](https://github.com/harbor-framework/harbor) |
| **Inspect AI** (UK AISI) | Strong logging and providers; `inspect_swe` runs native CLIs through a bridge that withholds provider-hosted tools and drops client generation parameters by default (which changes product behaviour) | [07](07-architecture.md) §3.4, [06](06-fairness-reproducibility.md) §3.5 — [agent bridge](https://inspect.aisi.org.uk/agent-bridge.html), [inspect_swe](https://meridianlabs-ai.github.io/inspect_swe/) |
| **HAL** | 21,730 rollouts; log analysis found agents searching for benchmark answers online; recommends systematic log analysis. Harness archived Jul 2026 | [05](05-evaluation-scoring.md) §6.3 — [arXiv 2510.11977](https://arxiv.org/abs/2510.11977) |
| **Agentic Benchmark Checklist** | Task-validity, outcome-validity and reporting checklist with concrete flaws found in popular benchmarks | M8 self-assessment — [arXiv 2507.02825](https://arxiv.org/abs/2507.02825) |
| **Adding Error Bars to Evals** | Clustered standard errors (up to 3× naive), paired differences, power analysis | [05](05-evaluation-scoring.md) §5 — [arXiv 2411.00640](https://arxiv.org/abs/2411.00640) |
| **rliable** (Agarwal et al.) | IQM, stratified bootstrap, performance profiles; bootstrap CIs under-cover with very few runs | [05](05-evaluation-scoring.md) §4–5 — [arXiv 2108.13264](https://arxiv.org/abs/2108.13264) |
| **Reward hacking** | METR found o3 reward-hacking in 30.4 % of RE-Bench runs; ImpossibleBench measured up to 76 % test exploitation; Berkeley RDI reached about 100 % on several agent benchmarks without solving tasks | [05](05-evaluation-scoring.md) §6.3, §7.1 — [METR](https://metr.org/blog/2025-06-05-recent-reward-hacking/), [ImpossibleBench](https://arxiv.org/abs/2510.20270), [Berkeley RDI](https://rdi.berkeley.edu/blog/trustworthy-benchmarks-cont/) |
| **Canary misuse** | A model used a public canary and the public decryption scheme to decrypt BrowseComp's answer set | [06](06-fairness-reproducibility.md) §8 — [Anthropic](https://www.anthropic.com/engineering/eval-awareness-browsecomp) |
| **Infrastructure noise** | Resource headroom changed agent success by about 6 points | [06](06-fairness-reproducibility.md) §7 — [Anthropic](https://www.anthropic.com/engineering/infrastructure-noise) |
| **Errata after release** | 28 of 89 Terminal-Bench 2.0 tasks needed fixes within about six months, despite multi-reviewer validation | [06](06-fairness-reproducibility.md) §8 — [Terminal-Bench 2.1](https://www.tbench.ai/news/terminal-bench-2-1) |
| **Sandbox escape** | Frontier models reliably escape *misconfigured* containers; every observed breakout used a known vulnerability | [07](07-architecture.md) §3.3 — [AISI SandboxEscapeBench](https://arxiv.org/abs/2603.02277) |

## 5. Already prior art: cite, do not claim

- Offline agent-written programs evaluated on hidden or unseen cases (HeuriGym, ALE-Bench, FrontierCS 1/2, AlphaEvolve's data-centre heuristic).
- LLM-written **controllers** evaluated in closed-loop simulation **with safety reported separately** (PLCWorld).
- Deterministic simulators with exact replay from logs (Factory Coordination Bench; competition replays in Battlecode, Lux, Flatland, League of Robot Runners).
- Separate validity and quality columns (MLE-bench, HeuriGym, FrontierCS) and conjunctive "pass" rules (FrontierCS 2).
- Reference-normalized scores (RE-Bench, FrontierCS); performance profiles and IQM (rliable).
- Neutral multi-agent harnesses and native-agent adapters (Harbor, mini-swe-agent, Inspect).
- Animated solution visualizers and replay viewers (ALE-Bench, CodeClash, PLCWorld, competition clients).
- Published trajectories and LLM-assisted hack audits (HAL, GSO, METR).

## 6. Adopt and avoid

**Adopt**

| # | Mechanism (source) | Where in this spec |
| --- | --- | --- |
| 1 | **Private judge with held-out suite** and sanitized development feedback (FrontierCS 2) | Clean-room evaluator, [06](06-fairness-reproducibility.md) §6 |
| 2 | **Safety reported separately and kept past "completion"** (PLCWorld) | [03](03-simulation-model.md) §3.7, [05](05-evaluation-scoring.md) §3.3 |
| 3 | **Hidden instances with public maps and documented ranges; one shared hidden seed set for all systems** (League of Robot Runners, Flatland) | [03](03-simulation-model.md) §4 |
| 4 | **Typed replay schema with generated bindings and a decoupled viewer** (Battlecode FlatBuffers + TS) | [07](07-architecture.md) §4–5 |
| 5 | **Pre-registered exploit policy, layered detection, human review of top runs** (METR, HAL, Berkeley RDI) | [05](05-evaluation-scoring.md) §6.3 |
| 6 | **Attempt-level statistics, paired comparisons, ≥ 5 attempts for claims** (Miller; rliable; Terminal-Bench 2.0) | [05](05-evaluation-scoring.md) §5, §7.3 |
| 7 | **Calibrated instance generation with stress indices** (DynaSchedBench) | Difficulty tiers, [03](03-simulation-model.md) §4.3 |

**Avoid**

- One run per model with no uncertainty (ALE-Bench, HeuriGym).
- Network egress during development (solution downloads seen in StarSkirmish, CAISI and HAL reports).
- Graders that live inside the agent's environment (Berkeley RDI's top vulnerability pattern).
- Folding safety penalties into a single score (Flatland, RCLL, ARIAC).
- Floored harmonic means that let a few tasks dominate (the SWE-fficiency audit in the survey).
- Treating the canary as a secret.
- Default-on third-party harness telemetry.

## 7. Coordinator spot-checks (primary sources, 2026-10-22)

| Claim | Checked against | Result |
| --- | --- | --- |
| PLCWorld evaluates LLM-generated PLC programs in closed-loop simulation and reports task success and safety violations separately | arXiv abstract 2610.02982; project page | **Confirmed.** A "PLCWorld replay viewer" is confirmed; the project page does not say whether it is 3D |
| "FactoryBench" is an existing benchmark | arXiv 2605.07675; PyPI JSON API | **Confirmed**: "FactoryBench: Evaluating Industrial Machine Understanding" (v1 8 May 2026, v2 8 Oct 2026); PyPI `factorybench` 0.0.15 links to Forgis-Labs/FactoryBench |
| "ChaosBench" is an existing benchmark | arXiv 2402.00712 | **Confirmed**: subseasonal-to-seasonal climate prediction benchmark (2024) |
| FLE has lab-play and open-play settings | arXiv 2503.09617 abstract | **Confirmed.** The in-loop REPL detail is from the paper body per the survey, not the abstract |
| Harbor supports a separate verifier with untrusted artifacts, default for new tasks from v0.25 | Harbor docs (separate-verifier page) | **Confirmed** |
| FrontierCS 2 keeps evaluator, held-out final suite and reference in a private judge | arXiv 2610.29932 abstract | **Confirmed.** Exact PASS criteria need the full paper |
| Factory Coordination Bench: deterministic Factorio-2.0-matched simulator, per-round programs | Project site | **Confirmed**; no model results shown |
