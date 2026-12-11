# FactoryBench — Project Vision & Technical Brief

> **Historical source brief.** This document preserves the name used when the project was proposed. The current
> project is **ConveyorBench**; current packages, commands and normative documentation use ConveyorBench/`cb`.

> Source: CJ's original project brief, received 2026-10-22. Preserved verbatim as
> the statement of intent. The Phase 0 specification responding to it lives in
> [`spec/`](spec/00-README.md); where the spec disagrees with this brief, the spec
> explains why in [`spec/00-critique-of-brief.md`](spec/00-critique-of-brief.md).

- **Status:** Concept and architecture planning
- **Working name:** FactoryBench
- **Project type:** Open-source AI coding-agent benchmark with interactive 3D simulation
- **Initial target:** V0.1 research and vertical slice, followed by V1.0

## 1. Executive summary

FactoryBench is an interactive, visually engaging benchmark designed to evaluate how effectively AI models and coding agents can design, implement, optimize, and maintain software that controls a simulated industrial environment.

Instead of asking AI models to answer questions or solve isolated coding exercises, FactoryBench gives them practical engineering problems inside a simulated factory.

Agents must write functioning software to accomplish objectives such as sorting packages, optimizing production, managing limited resources, coordinating machines, and recovering from unexpected failures.

Their implementations are executed against standardized simulation scenarios, with results evaluated through objective, reproducible measurements.

The benchmark should be both technically meaningful and entertaining. Users should be able to watch agents' solutions operate in an interactive 3D environment, compare different models, inspect failures, and understand why one implementation performs better than another.

**Core philosophy:** A serious benchmark disguised as an entertaining engineering simulation.

The benchmark must not prioritize visual spectacle at the expense of evaluation quality.

## 2. What FactoryBench measures

FactoryBench primarily evaluates the ability of AI coding agents to develop reliable software for constrained, dynamic environments.

The benchmark should distinguish between several capabilities.

### A. Functional correctness

Can the agent implement software that fulfills clearly specified requirements?

Examples:

- Correctly route packages to destinations.
- Coordinate machines without conflicts.
- Process orders within defined deadlines.
- Respect resource and capacity constraints.

### B. Algorithmic reasoning and optimization

Can the agent develop effective solutions rather than merely functional ones?

Examples:

- Minimize unnecessary movement.
- Reduce processing delays.
- Maximize throughput.
- Avoid congestion and deadlocks.
- Allocate resources efficiently.

### C. Robustness and generalization

Does the implementation continue working when conditions change?

Examples:

- Different factory layouts.
- Unfamiliar package distributions.
- Unexpected demand surges.
- Machine failures.
- Restricted resources.

The benchmark must distinguish performance on development scenarios from performance on unseen evaluation scenarios.

### D. Software engineering quality

Can the agent produce software that is executable, maintainable, and compliant with the provided interface?

Potential measurements:

- Successful execution.
- Correct API usage.
- Runtime and memory consumption.
- Error handling.
- Regression prevention.
- Quality of tests, where applicable.

Maintainability should not be reduced to arbitrary code-length penalties or subjective aesthetic judgments.

### E. Safety and constraint adherence

Can the agent achieve its objectives without violating operational constraints?

Examples:

- Avoid machine collisions.
- Prevent prohibited routing.
- Respect capacity limits.
- Avoid losing or corrupting packages.
- Preserve safe operation during failures.

Safety-critical violations must be reported independently of performance.

### F. Adaptability and recovery

Can the agent handle new information or disruptions without catastrophic failure?

This capability may be evaluated through controller behavior in unseen scenarios, and later through explicit agent intervention during an active incident.

These are related but different capabilities and should not be conflated.

## 3. What the agents actually do

The initial benchmark should focus on AI agents writing executable controllers for factory environments.

An agent receives:

1. A task specification with explicit requirements.
2. A standardized controller API.
3. Documentation of the simulation rules.
4. A starter repository or template.
5. A permitted development and testing environment.
6. A defined time and resource budget.

The agent must produce a software implementation that controls the factory.

For example, a controller might receive observations describing machine states, conveyor occupancy, incoming orders, and available resources.

It must return actions such as starting machines, changing routes, assigning jobs, or scheduling production.

The controller is then executed by the benchmark's simulation engine.

The agent cannot modify the evaluator, hidden scenarios, or authoritative simulation state.

**Important distinction:** FactoryBench initially measures the agent's ability to write the controller. It does not primarily measure a conversational agent manually clicking buttons in a factory simulator.

A future track may test agents operating the factory directly through tools, but those results must be evaluated separately.

## 4. Example benchmark challenges

The following are candidate scenarios, not finalized V1 tasks.

| Challenge | Objective | Main capability |
| --- | --- | --- |
| The Sorting Disaster | Route packages correctly across constrained conveyor networks | Correctness and routing |
| Conveyor Spaghetti | Prevent congestion and deadlocks across intersecting routes | Planning and optimization |
| The Intern Pressed Something | Maintain operations after a machine failure | Fault tolerance |
| Black Friday Simulator | Process fluctuating demand under limited capacity | Scheduling and optimization |
| The Floor Is Lava | Reroute around unavailable factory zones | Generalization and adaptation |
| Budget Cuts | Fulfill production targets using limited energy and resources | Resource efficiency |
| Everything Is Fine | Recover from multiple simultaneous disruptions | Robustness and recovery |

Challenges should increase in complexity without relying on obscure instructions, artificial trick questions, or undocumented rules.

Humorous descriptions are encouraged, but the technical requirements must remain unambiguous.

## 5. Evaluation methodology

Evaluation quality is the highest priority.

### 5.1 Controlled execution

Each submission must run under documented and reproducible conditions.

Control or record:

- Task and benchmark version.
- Model identifier and version.
- Agent harness and version.
- System and developer instructions, where available.
- Reasoning configuration.
- Available tools.
- Execution time and resource limits.
- Hardware and environment configuration.
- Simulation seeds.
- Dependency versions.
- Number of attempts.

The same task prompt is necessary for a controlled comparison, but identical prompts alone do not establish fairness.

### 5.2 Two evaluation tracks

**Track A — Standardized model evaluation.** Different models use the same agent harness, tools, task definitions, and resource budgets wherever technically possible. This track attempts to isolate model differences.

**Track B — Native agent evaluation.** Complete products such as Claude Code, Codex, and OpenCode operate using their respective native harnesses. This measures real-world agent-system performance.

The two tracks must have separate leaderboards.

V0.1 may implement only one track, but the architecture should support both.

### 5.3 Development and hidden evaluation scenarios

Agents may access documented simulation rules and public development scenarios.

Final evaluation uses scenarios unavailable during development.

Hidden scenarios should vary layouts, order patterns, disruptions, and other parameters within a documented distribution.

The purpose is to measure generalization rather than memorization of a fixed solution.

Hidden evaluation must not depend on undocumented mechanics that contradict the task specification.

### 5.4 Deterministic simulation

The simulation should use deterministic, discrete-time execution.

Given the same controller implementation, initial state, simulation version, configuration, and random seed, the simulation should produce the same result.

Rendering must not influence simulation outcomes.

Randomness must be controlled, recorded, and reproducible.

### 5.5 Independent verification

The evaluator must independently verify outcomes.

It should not rely on:

- An agent claiming success.
- A screenshot looking correct.
- An LLM's subjective opinion as the sole judge.
- Tests written exclusively by the evaluated agent.

Each challenge must have a validated reference solution and known failure cases.

Where possible, valid alternative solutions should also be tested to ensure the grader is not overly restrictive.

## 6. Scoring and leaderboard

FactoryBench should publish several distinct metrics rather than hiding everything behind one arbitrary score.

### Primary metrics

- **Task success rate:** the percentage of evaluated scenarios where all mandatory objectives and critical constraints are satisfied.
- **Order fulfillment:** the percentage of required orders completed correctly within the evaluation horizon.
- **Robustness:** performance across unseen scenarios, including disturbances and varying initial conditions.
- **Safety violations:** the number and severity of operational constraints violated.

### Secondary metrics

- Throughput.
- Average order completion time.
- Energy consumption.
- Material waste.
- Resource utilization.
- Controller execution time.
- Development cost and token usage.
- Variability across repeated runs.

Efficiency metrics should use defined units and normalized baselines where necessary.

### Score aggregation

A possible overall score may eventually combine completion, efficiency, robustness, and safety. However, its formula should not be finalized before experimental validation.

Important principles:

1. Mandatory safety violations cannot simply be compensated for by high throughput.
2. Scores must remain comparable across agents within a benchmark version.
3. Tasks should not dominate the score merely because they generate more packages or events.
4. Statistical uncertainty should be reported.
5. Failed runs, infrastructure failures, and timeouts must be classified separately.
6. All score calculations must be reproducible from saved evaluation data.

The public website may display humorous ranks and achievements, but these must remain separate from the scientific measurements.

## 7. Interactive 3D experience

Visual presentation is a central product requirement, not an optional afterthought.

FactoryBench should feel like an interactive engineering game.

The visualization should allow users to:

- Explore a factory in 3D.
- Watch machines, conveyors, and packages operate.
- Replay completed benchmark runs.
- Pause, resume, and adjust playback speed.
- Inspect individual machines and package routes.
- Observe failures, congestion, and recovery.
- Compare two agents' solutions.
- View metrics alongside the simulation.
- Understand why a controller succeeded or failed.

### Visual direction

A polished, stylized industrial simulation with readable machinery, clear animations, attractive lighting, and a coherent visual identity.

The design should prioritize clarity over photorealism.

The environment should communicate important operational information visually: machine status, congestion, routing decisions, failures, and throughput.

### Critical architectural requirement

The 3D viewer must be decoupled from the authoritative simulation engine.

The evaluator produces deterministic event logs and state snapshots.

The viewer consumes those records to reconstruct and visualize a run.

This enables headless benchmark execution, fast batch evaluation, browser-based replays, and potentially live visualization.

The same recorded run must produce the same underlying result regardless of rendering frame rate.

## 8. Proposed technical architecture

The following stack is provisional and should be validated during the architecture phase.

- **Simulation engine:** Python or TypeScript, depending on determinism, performance, and controller-isolation requirements.
- **3D rendering:** Three.js or React Three Fiber.
- **Physics:** Prefer deterministic, explicit factory mechanics for authoritative evaluation. A general-purpose physics engine should only be introduced where genuinely necessary.
- **Agent controller interface:** Initially Python, with a documented observation/action schema.
- **Evaluation:** Deterministic assertions, property-based tests, scenario suites, and independently validated reference implementations.
- **Execution environment:** Isolated containers or stronger sandboxing where appropriate.
- **Agent orchestration:** Investigate Harbor or a comparable existing framework before implementing custom orchestration.
- **Results:** Versioned JSON artifacts and a lightweight database.
- **Frontend:** Interactive browser-based viewer, replay system, and leaderboard.
- **CI/CD:** Automated engine tests, scenario validation, regression testing, and reproducibility checks.

The architecture should permit additional simulation environments without rewriting the evaluation framework.

## 9. Suggested project structure

```
factorybench/
├── docs/
│   ├── vision.md
│   ├── benchmark-methodology.md
│   ├── architecture.md
│   └── task-design.md
├── simulation/
│   ├── core/
│   ├── machines/
│   ├── logistics/
│   └── scenarios/
├── controllers/
│   ├── api/
│   ├── examples/
│   └── baselines/
├── evaluation/
│   ├── metrics/
│   ├── validators/
│   └── scoring/
├── harness/
│   ├── adapters/
│   └── execution/
├── viewer/
│   ├── factory/
│   ├── replay/
│   └── leaderboard/
├── tests/
└── README.md
```

This is a conceptual layout, not a mandatory implementation structure.

## 10. Development roadmap

### Phase 0 — Research and benchmark specification

Before substantial implementation:

- Review existing coding-agent, simulation, and optimization benchmarks.
- Identify the precise research contribution.
- Define the controller API and simulation rules.
- Establish evaluation fairness requirements.
- Specify scoring and success criteria.
- Design reproducibility and security requirements.
- Define the visual identity and user experience.
- Identify risks of benchmark contamination and overfitting.

Deliverable: Reviewed benchmark specification and architecture decision record.

### Phase 1 — Functional vertical slice

Build one complete scenario from agent task to verified result.

Required components: deterministic factory simulation; controller API; one meaningful task; reference controller; naive baseline controller; independent evaluator; event recording; interactive 3D replay; automated tests.

Deliverable: A complete, reproducible demonstration of the benchmark pipeline.

### Phase 2 — Benchmark validation

Test multiple controllers and AI agent systems. Determine:

- Whether the task differentiates approaches.
- Whether scores are stable.
- Whether valid solutions are accepted.
- Whether trivial strategies exploit the scoring.
- Whether evaluation remains deterministic.
- Whether the task genuinely measures its claimed capabilities.

Deliverable: Pilot evaluation report and revised methodology.

### Phase 3 — V1 challenge suite

Expand to a small collection of carefully validated tasks. Suggested initial target: 5–10 challenges spanning routing, scheduling, resource management, and disruption recovery.

Add: multiple factory configurations; hidden evaluation scenarios; more baselines; repeat-run aggregation; agent harness adapters; improved replay and comparison tools.

Deliverable: Public beta benchmark.

### Phase 4 — Public release

Publish: source code; task documentation; evaluation methodology; versioned benchmark datasets; reproduction instructions; leaderboard; interactive results viewer; contribution and task-review guidelines.

Deliverable: FactoryBench V1.0.

## 11. Non-goals for the initial version

V1 should not attempt to:

- Simulate an entire realistic industrial supply chain.
- Build a general-purpose factory game engine.
- Support every programming language.
- Create an elaborate multiplayer game.
- Rank models based primarily on visual appearance.
- Claim to measure general intelligence.
- Claim real-world industrial validity without evidence.
- Implement complex physical robotics before the core benchmark is validated.

A small, rigorous benchmark is more valuable than a large, visually impressive but scientifically weak one.

## 12. Long-term direction: ChaosBench

ChaosBench can become a separate challenge pack or evaluation mode within the same framework.

Where FactoryBench primarily tests building effective controllers, ChaosBench emphasizes robustness under disruptions.

Potential environments include: factories; traffic networks; warehouses; logistics systems; robotic coordination; distributed service simulations.

The shared infrastructure would include scenario generation, controller execution, evaluation, event recording, visualization, and leaderboard management.

The environments should only share scores when their metrics and normalization methods make such comparisons defensible.

## 13. Instructions for implementation agents

Do not treat this document as authorization to immediately implement the entire benchmark.

Start by reviewing the proposed design critically.

The first assignment is to produce:

1. A research comparison against relevant existing benchmarks.
2. A precise definition of FactoryBench's intended research contribution.
3. A proposed deterministic simulation model.
4. A controller API specification.
5. An evaluation and scoring methodology.
6. A fairness and reproducibility protocol.
7. A technical architecture proposal with trade-offs.
8. A detailed V0.1 vertical-slice implementation plan.
9. A visual experience proposal.
10. A risk register identifying likely benchmark design failures.

Explicitly challenge assumptions and identify weaknesses in the proposed design.

Do not invent performance results, claim unverified novelty, or prematurely optimize for a public leaderboard.

Where major design alternatives exist, present them with advantages, disadvantages, and a recommendation.

The first milestone is an agreed technical specification, not a large quantity of generated code.

## 14. Definition of success

FactoryBench succeeds if it can reliably distinguish how different AI coding agents develop software for constrained environments, while making those differences understandable through interactive visualization.

A successful benchmark run should answer:

- Did the agent implement the required functionality?
- How well did its solution perform?
- Did it respect mandatory constraints?
- Did it generalize to unseen situations?
- What happened when conditions deteriorated?
- How much time and compute did it consume?
- Can another developer reproduce the result?
- Can a human understand the outcome by watching the replay?

The ambition is to create a benchmark that is technically credible enough to reference and entertaining enough that people voluntarily want to watch it.
