# ConveyorBench Phase 0 specification — start here

**Current status (2026-11-24).** Protocol 3 qualified the first private exam. The sealed build runner, attempt records, validator and comparison tools are implemented. Formal model scores are still pending. The documents below originated as Phase 0 proposals in October 2026. For current use, start with the [README](../../README.md), [implemented safeguards](../evaluation-integrity.md) and [qualification result](../validation/validity-3/RESULT.md).
**Name:** ConveyorBench (owner decision, 2026-11-22). The working name until then was "FactoryBench", which an unrelated published benchmark already uses ([01](01-prior-art.md) §7); dated records keep it.

## The proposal in 60 seconds

- **What is measured:** whether AI coding agents can develop **closed-loop logistics controllers** that keep meeting service objectives on **unseen, disrupted** scenarios **without violating hard safety rules**. It is framed as a specific combination of known ingredients, not a new paradigm, because close prior art exists ([02](02-contribution.md)).
- **V0.1 task, "SortHub" ("The Sorting Disaster"):**
  - **Plant:** packages arrive at docks, ride conveyors through merges and diverters, and must reach the right chute before their truck leaves.
  - **Disruptions:** faults, surges and maintenance lockouts.
  - **Safety rules:** hazmat must stay off the canteen bridge. Breaking that rule is a critical violation, and so is leaving an item on a belt when its lockout starts.
  - **Engine:** deterministic, integer-only, with an order-independent movement rule ([03](03-simulation-model.md)).
- **Agents** write a Python controller (`reset` / `step`) against a public simulator and developer kit. The controller runs **out-of-process** and sees only observations ([04](04-controller-api.md)).
- **Evaluation happens in a clean room the agent can never reach:**
  - The only thing that crosses is the submission archive, imported safely.
  - The engine runs in the trusted evaluator; the controller runs alone in a hardened container that never sees scenario files.
  - An **independent second implementation** of the rules re-checks every trace ([06](06-fairness-reproducibility.md), [07](07-architecture.md)).
- **Scores are reported separately, never as one number:**
  - success rate (safe and on time);
  - safety-gated fulfilment;
  - safe-completion rate;
  - robustness (shift drop, generalization gap).

  Statistics treat the **attempt** as the unit: ≥ 5 attempts for any comparison, rank bands only at ≥ 10. The V0.1 pilot (3 attempts) is explicitly an instrument test ([05](05-evaluation-scoring.md)).
- **Two tracks** with separate leaderboards: A (many models, one neutral harness) and B (native products such as Claude Code and Codex). All model traffic goes through a gateway that holds the keys and blocks web tools ([06](06-fairness-reproducibility.md)).
- **3D replay viewer** in the browser, checked against recorded engine state. Hash checks establish replay integrity; they do not prove that every rendering is correct ([09](09-visual-experience.md)).
- **V0.1 plan:** about 39 lane-days, **4–6 weeks**, with three go/no-go gates ([08](08-v0.1-plan.md)).

## What this spec changes from the brief (details in [00-critique](00-critique-of-brief.md))

1. **One task in V0.1.** Several humorous "challenges" become scenario families of a few tasks, not separate mechanics (C10).
2. **No composite score** until Phase 2 shows the parts are stable. Safety is a gate, not a weight (C7, ADR-011).
3. **Software-engineering quality** is measured by objective signals now, plus a **change-request phase** in V1, rather than by code-quality opinions (C1).
4. **The viewer is gated:** a minimal, conformance-tested 3D replay comes first, and polish only after the pilot (C2).
5. **"Agent cannot touch the evaluator" is enforced by architecture:** a clean room, a model gateway and safe import (C11).

## Decisions

Owner decisions adopted so far include the test-day policy (public code, private active exams; [evaluation integrity](../evaluation-integrity.md)). The licences are Apache-2.0 for code and CC BY 4.0 for documentation, and the public name is ConveyorBench ([brand notes](../brand/BRAND.md)).

## Document map

| Brief §13 deliverable | Document |
| --- | --- |
| (challenge assumptions) | [00-critique-of-brief.md](00-critique-of-brief.md): 15 challenged assumptions and what we do instead |
| 1. Research comparison | [Synthesis](01-prior-art.md) · [full survey](../research/reports/FactoryBench%20prior%20art%20survey.md) |
| 2. Research contribution | [02-contribution.md](02-contribution.md): construct, research questions, positioning, non-claims, falsification tests |
| 3. Deterministic simulation model | [03-simulation-model.md](03-simulation-model.md) |
| 4. Controller API | [04-controller-api.md](04-controller-api.md) |
| 5. Evaluation and scoring | [05-evaluation-scoring.md](05-evaluation-scoring.md) |
| 6. Fairness and reproducibility | [06-fairness-reproducibility.md](06-fairness-reproducibility.md) |
| 7. Architecture with trade-offs | [07-architecture.md](07-architecture.md) |
| 8. V0.1 vertical-slice plan | [08-v0.1-plan.md](08-v0.1-plan.md) |
| 9. Visual experience | [09-visual-experience.md](09-visual-experience.md) |
| 10. Risk register | [10-risk-register.md](10-risk-register.md) |
| Phase 0 decision record | [11-decision-record.md](11-decision-record.md) (14 ADRs, 2 needing CJ) |
| Original brief | [../vision.md](../vision.md) (verbatim) |

## How this spec was checked

| Check | Result |
| --- | --- |
| Prior-art survey: 5 parallel research lanes, primary sources only | ≈ 460 KB of notes with 541 unique source links, plus a synthesized report. Key surprises: the name is taken, and PLCWorld is a close neighbour |
| Coordinator spot-checks of load-bearing claims | 7 claims checked against primary sources, all confirmed ([01](01-prior-art.md) §7) |
| Independent adversarial review by a different vendor (Codex, GPT-5.6) | **15 findings, all verified and all fixed.** The most serious: a scenario seed visible to controllers would have leaked the hidden future. Also fixed: overlapping-event semantics, truck reordering, `0/0` rates, a crash-rewarding safety metric, inconsistent time limits, post-hoc pilot budgets, unsafe archive import, weak egress control and an over-scoped viewer |
| Focused loophole review (Kimi K3) | 5 loopholes raised. 3 led to rule fixes: missorts final at chute entry; missort and refusal rates over all arrivals; an explicit lockout-entry argument. 1 led to a new metric (lateness p95). 1 was already handled (denominator laundering) |
| Builder check (a fresh reader asked what they would have to guess) | Nothing important left to guess. One transport description was inconsistent; it now reads the same in every document |

## After approval (original plan)

Milestone **M0**:

- freeze the schemas;
- write the SortHub rules doc;
- write ≥ 15 golden traces by hand, independently re-derived by a second model.

M0 is about 3 lane-days. Nothing executable was to be built before M0's contracts were frozen.
