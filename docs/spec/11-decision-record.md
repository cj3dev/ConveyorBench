# 11 — Architecture decision record (Phase 0)

The brief's Phase 0 deliverable is "a reviewed benchmark specification **and architecture decision record**". Each decision below is **Proposed** until CJ approves the spec. After approval it becomes **Accepted** or is amended, and later changes are added as new entries rather than edits.

| ADR | Decision | Status | Why (one line) | Main alternatives rejected | Spec |
| --- | --- | --- | --- | --- | --- |
| 001 | Simulation engine in **Python**: pure, stdlib-only, integer state | Proposed | Same language as the controller API and the agents' strongest; public engine doubles as the rules reference | TypeScript (browser re-sim not needed), Rust (premature) | [07](07-architecture.md) §3.1 |
| 002 | **Fixed integer ticks**, integer-only state, **pre-materialized exogenous schedule** (no runtime RNG) | Proposed | Bit-exact determinism with the least machinery; scenarios are self-contained, hashable artifacts | Discrete-event queue; runtime seeded RNG | [03](03-simulation-model.md) §2 |
| 003 | Transport by the **maximal consistent move set** (order-independent; chains move; full cycles rotate) | Proposed | Real-belt behaviour, with results provably independent of iteration order | Sequential update (order-dependent); parallel update with "move only into empty cells" (unrealistic gaps) | [03](03-simulation-model.md) §3.3 |
| 004 | Controller **out-of-process**, JSON lines on dedicated descriptors (fds 3/4 locally; stdin/stdout remapped before user code in Docker), alone in a **hardened container** during official evaluation | Proposed | Hard trust boundary; language-neutral; stdout pollution impossible | In-process import; network RPC; WebAssembly | [04](04-controller-api.md) §1, [07](07-architecture.md) §3.2 |
| 005 | **Two-phase pipeline with a clean room**: only `/work/submission` crosses from agent to evaluation | Proposed | Makes "agent cannot modify the evaluator or hidden data" structural | Verifying inside the agent's environment | [06](06-fairness-reproducibility.md) §6 |
| 006 | **Independent validator** written from the docs by a different vendor's model; disagreement blocks publication | Proposed | The engine must not grade itself (brief §5.5) | Trusting engine metrics; LLM judging | [03](03-simulation-model.md) §7 |
| 007 | Replay **`fbr/0.1`**: NDJSON+gzip, per-tick deltas, keyframes every 60 ticks, rolling hash chain; timing kept in a non-deterministic sidecar. Amended 2026-11: **`fbr/0.2`** seals the footer into the chain; `fbr/0.1` files are refused | Proposed | Simple, streamable, verifiable; fingerprints stay exact | MessagePack; Arrow; full per-tick snapshots | [07](07-architecture.md) §5 |
| 008 | Viewer: **React + React Three Fiber**, a pure replay consumer with a keyframe-hash conformance test | Proposed | UI-heavy app; rendering can never change results | Vanilla Three.js; Babylon; Unity WebGL | [09](09-visual-experience.md) |
| 009 | **Pilot track: Track B** (native agents) | **Needs CJ** | No neutral-harness selection needed; uses access CJ already has; publicly interesting | Track A first (needs API keys for many models and a harness choice) | [08](08-v0.1-plan.md) §5 |
| 010 | Agent-phase orchestration: **Harbor behind an adapter** (provisional) | Proposed, confirmed by the M6 spike | Avoids re-implementing CLI adapters and cloud sandboxes; evaluation stays ours either way | Inspect AI; custom Docker runner | [07](07-architecture.md) §3.4 |
| 011 | Scoring: **SR + safety-gated FG + safe-completion rate + robustness, reported separately**; safety lexicographic; **no composite until validated** | Proposed | Follows brief §6; avoids an arbitrary single number | Weighted composite now | [05](05-evaluation-scoring.md) |
| 012 | **Open core, private hidden assets**: engine, SDK, dev kit, docs and baselines are open; hidden sets and reference controllers are private and rotate per release | **Needs CJ** | Open source *and* uncontaminated evaluation | Everything public (contaminates); everything private (not open source) | [06](06-fairness-reproducibility.md) §8 |
| 013 | V0.1 task: **SortHub** ("The Sorting Disaster") with families NOMINAL / SURGE / DISRUPT | Proposed | Most legible on replay; covers capabilities A, B, C, E and F in one mechanic set | Machine scheduling first (less visual, more mechanics) | [03](03-simulation-model.md) §3–4 |
| 014 | Isolation: **hardened Docker for maintainer-run V0.1; gVisor or microVMs before any third-party code** | Proposed | Proportionate to the threat in each phase | gVisor now (not installed); runc forever (too weak for public submissions) | [07](07-architecture.md) §3.3 |
| 015 | **Model-agnostic gateway**: any Anthropic- or OpenAI-compatible endpoint, including self-hosted servers (vLLM, SGLang, llama.cpp, Ollama, LM Studio, TGI), with self-hosted manifest fields | Accepted (CJ, 2026-10-22) | CJ wants any model usable, including self-hosted options | First-party APIs only | [06](06-fairness-reproducibility.md) §4.1 |
| 016 | **Git workflow**: work on `feature/*` / `fix/*` / `docs/*` branches; a PR is opened only after independent review and passing tests; CI must pass; squash-merge into `main`; no direct commits to `main` | Accepted (CJ, 2026-10-22) | Clean, credible history for later public release and marketing; every merge reviewed and tested | Committing lane output straight to `main` | — |

## Notes on the two decisions that need CJ

### ADR-009: pilot track

**Recommendation: Track B for the pilot**, with Claude Code and Codex CLI as the systems (optionally a third vendor).

- It answers "does the task work?" with the least setup, using products CJ already uses.
- Track A needs a neutral-harness selection and API keys with metered spend for every model.
- **Trade-off:** pilot results mix model and harness effects, which is acceptable for an instrument test.
- **Alternative:** Track A first gives cleaner model comparisons but costs more setup and API spend before we even know the task differentiates.

### ADR-012: what stays private

**Recommendation: open the code, docs, dev scenarios and baselines; keep hidden scenario sets and reference controllers private until each release retires.**

- This is the standard way to stay open source while preventing contamination.
- **Trade-off:** outsiders cannot fully re-run current-release scoring themselves. They can audit the evaluation of any published submission once the hidden set is retired, and verify L1 reproducibility on the public dev set at any time.
- **Alternative:** a fully public benchmark is simpler and more transparent, but its hidden set becomes training data within one model generation.
