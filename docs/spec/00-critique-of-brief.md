# 00 — Critique of the brief: challenged assumptions

The brief asks implementation agents to "explicitly challenge assumptions and identify weaknesses in the proposed design" (§13). Each item below states what the brief assumes, why that is weaker than it looks, and what this specification does instead. **None of these overturn the vision.** They sharpen it.

### C1 — "FactoryBench measures software-engineering quality" (capability D)

- **Assumption.** Writing a controller exercises maintainability, error handling, regression prevention and testing.
- **Challenge.** A single-shot controller task mostly measures *algorithm and heuristic design under a simulator*. SE quality leaves only thin objective traces: crashes, API misuse and nondeterminism. "Maintainability" has no defensible objective score in a one-shot task, and the brief itself rules out code-length or aesthetic proxies.
- **Proposal.**
  - V0.1 reports only objective SE signals ([05](05-evaluation-scoring.md) §3.5).
  - V1 adds a **change-request phase**: after the build, the agent receives a requirement change (e.g. a new cold-chain destination with a deadline and a zone restriction) and must update its controller. Scoring covers the new requirement *and* regressions on the original hidden set.
  - This measures regression prevention and adaptability (D, F) objectively instead of by opinion.

### C2 — "Visual presentation is central" and "evaluation quality is the highest priority"

- **Assumption.** Both can be first-class from day one.
- **Challenge.** The 3D viewer adds zero measurement validity but is the most open-ended engineering surface. Unmanaged, it is the most likely place for effort to disappear (R17).
- **Proposal.**
  - The viewer depends only on a frozen replay schema. It runs on its own lane, with a capped budget.
  - Polish starts only after the pilot shows the task works (gate C).
  - The top-down orthographic mode makes the same renderer useful for analysis, not just for showcasing ([09](09-visual-experience.md)).

### C3 — "Track A isolates model differences"

- **Assumption.** With the same harness, tools and budget, score differences are model differences.
- **Challenge.** Harness–model fit varies. Prompt format, tool-call conventions and context management all suit some model families better than others. Track A measures *model M under harness H*, and a harness authored by an evaluated vendor would bias it further.
- **Proposal.**
  - Name Track A honestly.
  - Use a harness not authored by any evaluated vendor.
  - In V1, evaluate under two neutral harnesses to estimate harness sensitivity ([06](06-fairness-reproducibility.md) §4).

### C4 — "Same prompt, tools and budget = fair comparison"

- **Assumption.** Equal inputs and budgets level the field. The brief rightly says prompts alone are insufficient but does not say *which* budget.
- **Challenge.**
  - Wall-clock budgets favour fast inference.
  - Token budgets favour terse models.
  - Cost budgets favour cheap models.
  - Rate limits and outages masquerade as weak capability.
- **Proposal.**
  - Wall-clock is the primary budget, with throttle accounting: heavily throttled attempts are re-run as infrastructure failures.
  - A high cost cap acts only as a safety net.
  - Tokens and cost are always reported, with a cost–performance view ([06](06-fairness-reproducibility.md) §3.4).

### C5 — "Deterministic simulation ⇒ reproducible results"

- **Assumption.** Determinism of the simulation makes benchmark results reproducible.
- **Challenge.** Only the *evaluation* is deterministic.
  - Agent development is stochastic.
  - Model aliases change silently.
  - Controllers themselves can be nondeterministic (wall-clock-dependent "anytime" loops, unseeded randomness).
  - Per-step time limits that degrade, rather than terminate, make traces depend on machine speed.
- **Proposal.**
  - Three explicit reproducibility levels (L1 exact evaluation, L2 statistical agent results, L3 audit artifacts).
  - Terminal, generous time limits.
  - Controller determinism checks with worse-of-two scoring ([04](04-controller-api.md) §8, [06](06-fairness-reproducibility.md) §7).

### C6 — "Hidden scenarios measure generalization"

- **Assumption.** Unseen scenarios test generalization rather than memorization.
- **Challenge.** With a public generator, "hidden" means *unseen seeds from a known distribution*. That is interpolation, and agents can sample it freely. Testing true out-of-distribution behaviour would require undocumented shifts, which the brief (correctly) forbids.
- **Proposal.** Be precise about what is measured:
  - `hidden-id`: unseen seeds, same distribution;
  - `hidden-shift`: documented ranges that the default generator settings don't produce. This rewards agents that read the spec and test its edges.
  - Report both the dev→hidden gap and the shift drop ([05](05-evaluation-scoring.md) §3.4).
  - "True novelty" generalization is explicitly out of scope.

### C7 — "Task success rate" as the primary metric

- **Assumption.** A binary success rate across scenarios is an objective headline.
- **Challenge.** It is only as objective as its thresholds. Thresholds tuned on one reference controller encode that controller's strengths (R4), and small threshold changes can reorder systems (R30).
- **Proposal.**
  - Pre-register the thresholds before any agent runs.
  - Calibrate with two algorithmically different references.
  - Always pair SR with the continuous safety-gated fulfilment (FG).
  - Publish threshold sensitivity.

### C8 — "A validated reference solution proves the task is fair"

- **Assumption.** If a reference passes, the task is solvable and the grader sound.
- **Challenge.** A feasibility filter based on the reference makes the reference pass *by construction*. It also biases the hidden set toward scenarios that suit the reference's approach and hides the remaining headroom.
- **Proposal.**
  - Use ≥ 2 references with different algorithms, where any one passing is enough.
  - Add alternative-valid-controller tests and publish the filter's rejection rates.
  - In V1, add an **offline oracle bound** (a planner with full future knowledge) to show how much headroom remains.

### C9 — "Safety violations are reported independently"

- **Assumption.** Counting violations is enough.
- **Challenge.** A violation is only meaningful if the controller could have avoided it. If scenario design forces violations (an unannounced lockout on the only path, or a default route through a restricted zone), the safety metric punishes bad luck.
- **Proposal.**
  - The **attribution principle**: fail-safe defaults, announcement lead times and guaranteed safe paths. Each is enforced as a generator invariant and checked on every scenario.
  - The do-nothing controller must be violation-free ([03](03-simulation-model.md) §3.7).
  - Safety is lexicographic: a violation fails the scenario, whatever the throughput.

### C10 — "Seven humorous challenges" as the V1 task list

- **Assumption.** Each named challenge is a separate task.
- **Challenge.** Several are not separate tasks:
  - *The Floor Is Lava* is a layout or zone-closure shift.
  - *The Intern Pressed Something* is a fault family.
  - *Conveyor Spaghetti* is a dense-layout family.
  - *Everything Is Fine* is combined disruptions.

  Treating them as tasks multiplies mechanics, documentation and validator work (R18).
- **Proposal.** V1 has about 4 tasks: sortation, machine scheduling, energy-constrained production, and possibly AGV coordination. Each humorous challenge maps to a **(task, scenario family)** pair ([03](03-simulation-model.md) §9).

### C11 — "Investigate Harbor before custom orchestration"

- **Assumption.** An existing harness can run the whole pipeline.
- **Challenge.** Agent harnesses typically verify *inside or alongside the agent's environment*. For FactoryBench, the evaluator, hidden scenarios and authoritative engine must be structurally out of the agent's reach. "The agent cannot modify the evaluator" must be architecture, not policy.
  - The survey confirmed that Harbor now has a separate-verifier mode (May 2026). But it restores the untrusted artifact into the *same* container as the hidden tests, has telemetry on by default, and is pre-1.0 ([01](01-prior-art.md) §4).
  - A model-API hostname allowlist is also weaker than it looks: provider-hosted web search would bypass it.
- **Proposal.**
  - Use Harbor for the agent phase only, up to exporting the submission.
  - Evaluation always runs in FactoryBench's own clean room, with an inner boundary between engine and controller.
  - All model traffic goes through our own gateway.
  - The harness choice is reversible behind an adapter ([07](07-architecture.md) §3.4).

### C12 — "Python controller interface" with "controller execution time" as a metric

- **Assumption.** Python controllers can be held to fair compute budgets.
- **Challenge.** Python offers no deterministic compute metering, unlike bytecode counting in JVM-based programming competitions. A wall-clock budget that *affects behaviour* makes results hardware-dependent.
- **Proposal.**
  - The simulation waits for the controller (turn-based).
  - Limits are terminal and ≥ 10× the reference's needs.
  - Near-limit runs are flagged `timing_sensitive`.
  - Controller runtime is *reported*, never part of success.
  - Revisit WASM metering only if compute pressure becomes a research goal.

### C13 — "Development cost and token usage" as a comparable metric

- **Assumption.** Cost and tokens can be compared across systems.
- **Challenge.** Native products expose usage inconsistently. Subscription plans have no per-attempt price, and caching discounts differ by vendor.
- **Proposal.**
  - Record whatever is observable; publish missing values as `null`.
  - Use a dated price table.
  - Rank on cost only in Track A, where the harness measures it uniformly.

### C14 — "Agents receive documentation of the simulation rules"

- **Assumption.** The documentation is the specification.
- **Challenge.** Agents will also read the public engine source, which becomes the *de facto* spec. Any doc/engine mismatch penalizes the agents that read carefully, which is the opposite of what the benchmark wants (R9).
- **Proposal.**
  - Golden traces are written from the docs before the engine exists.
  - An independent model re-derives them from the docs alone.
  - Executable examples go in the docs.
  - Every mismatch is a versioned fix.

### C15 — Missing from the brief

- **Budget.** The brief sets no budget for model spend or compute. The pilot's cost is unknown, and the development host lacks disk for agent images (R22, R23).
- **Licence, hosting and terms of service.** No licence choice, repository hosting plan or terms-of-service review for publishing results (R24).
- **Conflict of interest.** The benchmark is being designed with AI systems from vendors it will rank (R27).
- **Name collision: confirmed.**
  - "FactoryBench" is an existing benchmark (arXiv 2605.07675, May 2026), with a PyPI package and Hugging Face datasets of the same name. A Factorio-style "Factory Coordination Bench" also uses `factorybench` URLs.
  - "ChaosBench" is a 2024 climate benchmark.
  - Keep "FactoryBench" as an internal working name and choose a public name before any release (R25).
- **Novelty.** The brief anticipates the risk of overclaiming. The survey shows it is real: PLCWorld (Oct 2026) already evaluates LLM-written controllers in closed-loop simulation with safety reported separately. The contribution is reframed as a specific combination ([02](02-contribution.md)).
- **Governance.** No owner or process for task contributions and dispute resolution (R29).

These are recorded as owner decisions or as risks ([10](10-risk-register.md)) rather than solved here.
