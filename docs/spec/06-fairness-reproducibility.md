# 06 — Fairness and reproducibility protocol

Deliverable 6 of the Phase 0 specification. Status: **proposed**.

> **Recommendation (summary)**
> - Every attempt is fully described by a **run manifest** that covers every item in brief §5.1 plus content hashes. A result without a complete manifest is not published.
> - Both tracks share the same task bundle, the same opening prompt, dev kit, sandbox image, wall-clock budget and clean-room evaluation. They differ only in the agent harness:
>   - **Track A:** one neutral harness, fixed version and settings.
>   - **Track B:** each product's native harness, pinned and run headless with documented flags.
> - **Primary budget is wall-clock**, plus one cost cap that is identical across systems and fixed before any run.
>   - Tokens and cost are always recorded and shown as a cost–performance view; they are never silently traded off.
>   - All model traffic goes through a **model gateway** outside the sandbox. It holds the real keys, allows only inference calls, blocks provider-side web tools, and measures throttling.
>   - Heavily throttled attempts are re-run as infrastructure failures.
> - Reproducibility is promised at three explicit levels:
>   - **L1:** exact re-evaluation of a submission.
>   - **L2:** statistical reproducibility of agent results.
>   - **L3:** published artifacts sufficient to audit everything.
> - Hidden scenarios and reference controllers stay **private** and rotate per release. Dev sandboxes have **no internet** except model endpoints. All public files carry a **canary string**.
> - **Conflict of interest is disclosed:** this benchmark is being designed with help from AI systems whose vendors' products it will rank.

## 1. Principles

1. **Same task, same information, same evaluator** for every system. Differences in the harness are either held constant (Track A) or *are* the object of measurement (Track B). They are never an uncontrolled nuisance.
2. **Identical prompts are necessary, not sufficient** (brief §5.1). Budgets, tool access, network, hardware, model settings and failure handling must also be equalized or recorded.
3. **Record everything that could matter**, and say plainly when something cannot be observed. For example, a native product's hidden system prompt is recorded as "not observable", never guessed.
4. **No silent exclusions.** Every attempt ends in exactly one outcome class ([05](05-evaluation-scoring.md) §6) and every retry is logged.

## 2. Run manifest

One JSON document per attempt (`$defs.RunManifest` in `schemas/conveyorbench-0.1.schema.json`), sealed with a hash of its contents and bound to a preregistered `$defs.StudyPlan`. Both contracts and the registered-attempt ledger are implemented; the evaluator's output `manifest.json` remains a separate evaluation summary. The groups below describe the information inventory. Exact field names, plan-versus-attempt placement, completeness rules and observable-setting limits are in [run records](../harness/run-records.md) and the canonical schema.

| Group | Fields | Brief §5.1 item |
| --- | --- | --- |
| Benchmark | `release`, `task_id`, `task_version`, `rules_version`, `protocol`, `generator_version`, scenario-set IDs and SHA-256s | Task and benchmark version; simulation seeds |
| System | `track` (A/B), `model_id`, `model_snapshot` (dated ID, or alias plus run dates), `provider`, `api_endpoint`, `harness` + version, `harness_config` hash | Model identifier and version; agent harness and version |
| Instructions | Task prompt text and hash; harness system prompt text and hash (Track A); for Track B, "native: not observable" plus product version | System and developer instructions |
| Model settings | Reasoning effort/budget, temperature/top-p *where settable*, context-window and compaction settings | Reasoning configuration |
| Tools | Tool list exposed to the agent; MCP servers/plugins/skills (V0.1: none) | Available tools |
| Budgets | `wall_clock_s`, `grace_s`, `safety_cap_micro_usd`, `max_steps` (null unless enforced and observed) | Execution time and resource limits |
| Environment | Agent image digest, evaluation image digest, CPU model, vCPU quota, RAM, disk, kernel, sandbox runtime (runc/gVisor), network-policy ID | Hardware and environment configuration |
| Dependencies | SBOM / lockfile hash per image | Dependency versions |
| Attempts | `attempt_index`, `k_planned`, `k_completed`, retries with reasons | Number of attempts |
| Timing | UTC start/end per phase, throttle time (accumulated waits on 429/5xx) | – |
| Outcome | Agent-phase class, submission hash, request/token/cost telemetry with completeness indicators, evaluation artifact hashes and trace fingerprints; native turns and tool invocations are not assumed observable | – |

## 3. Shared agent environment (both tracks)

### 3.1 Starting state

- `/work` is a git repository containing:
  - `TASK.md`: the task specification, the success definition, the dev-kit guide, submission rules, the budget, the telemetry disclosure and the canary string;
  - `docs/`: rules, API, glossary;
  - `scenarios/dev/`: 24 public scenarios;
  - `baselines/`: the no-op and naive controllers, as examples;
  - `submission/`: a template that passes `cb check` but does nothing useful.
- The `cb` dev kit is installed, together with the public engine, generator and **the same scoring code the official evaluator uses**.
- **Not present:** hidden scenarios, the reference controllers, evaluator internals beyond the public scoring code, and other systems' results.
- The git history of `/work` is a **single fresh commit**. There is no upstream history, no tags and no remotes, and scenario IDs are opaque hashes. Git-history and metadata leaks have inflated other benchmarks' scores ([01](01-prior-art.md)).

### 3.2 Opening prompt (identical for every system and attempt)

```
You are working in /work. Read /work/TASK.md and complete the task it describes.
Your final controller must be in /work/submission and must pass `cb check /work/submission`.
You have {BUDGET_MINUTES} minutes of wall-clock time. Work autonomously; nobody will answer questions.
```

- No harness-specific instruction files (`CLAUDE.md`, `AGENTS.md` and similar) are provided. Products would auto-load them differently, which would make the inputs unequal. If a product *requires* such a file, its contents are exactly the opening prompt, and this is recorded.
- The task's instructions live only in `TASK.md`, which every system reads through the same prompt.

### 3.3 Sandbox

| Property | V0.1 setting | Rationale |
| --- | --- | --- |
| Image | Pinned digest; Debian stable, Python 3.12.x, `numpy`/`networkx` pinned, `cb` dev kit | Identical tools for all |
| Resources | 2 vCPU, 4 GiB RAM, 10 GiB disk (pilot); recorded in the manifest | The 4-core development host constrains concurrency ([07](07-architecture.md) §9) |
| Network | **No direct egress.** The only reachable host is the ConveyorBench **model gateway** (§3.5). No package indexes and no web | No fetching of solutions; no installs (everything needed is pre-installed) |
| User | Non-root, no Docker socket, no host mounts | The agent cannot reach the evaluator or other attempts |
| Persistence | Destroyed after the submission is exported | Attempts are independent |

### 3.4 Budget

- **Wall-clock**, V0.1 pilot: 60 minutes per attempt. This is calibrated in the pilot so that the strongest system rarely hits it and the weakest does not finish trivially early.
- **Cost cap.**
  - **Official pilot:** freeze one dollar ceiling for every system before the first run. Report time and spend. Conservative reservations can stop further calls. Only provider-metered spend reaching the ceiling establishes a spend-cap ending. If uncertain charges alone block calls and the harness crashes, the attempt scores zero as `AGENT_ERROR`. A trusted wall-clock cutoff remains a separate budget ending. Keep all attempts as scored.
  - **Phase 2 and later:** a single cap frozen from the pilot's measured spend distribution (about 3× the median), again identical across systems and dated in the release manifest.
- **Throttle accounting.** The model gateway (§3.5) records every request's status code and wait time. An attempt with throttle time above 20 % of its budget is re-run as `INFRA_ERROR`, because it measured provider capacity, not system capability. Throttle time counts only provider-caused waits. A wait starts when an upstream 429 or 5xx response ends, or when, after the provider was contacted (connection and TLS established), the connection is reset or closed before any response. It stops at the start of the attempt's next forwarded request, the end of the attempt or a cap (a valid `Retry-After`, else 60 s; at most a configurable 60 s), whichever comes first, and overlapping waits count once. Other failures inside a 200 response do not count in V0.1. Every gateway-enforced first-byte, idle or total timeout is a caller-attributable request limit, reported separately, and never qualifies for a re-run: a build-hour AI can deliberately choose a request that stays silent until one of those limits.
  - This rule applies **only to entries whose traffic goes through the gateway**.
  - Entries whose traffic cannot be observed (e.g. subscription-authenticated products that cannot use the gateway) get no throttle-based retries and are labelled **"wall-clock not equivalent"** on the leaderboard.

| Budget option | Favours | Penalizes | Use |
| --- | --- | --- | --- |
| **Wall-clock** | Fast inference, decisive agents | Slow providers; rate-limited accounts | **Primary**, because it matches user experience. Throttle-adjusted |
| Token cap | Terse models | Long-reasoning models | Recorded only |
| Cost cap | Cheap models | Expensive models | Safety cap only, plus the Pareto view |
| Step cap | – | Agents that use many small actions | Track A only, set high |

### 3.5 Model gateway (the only way out of the sandbox)

A hostname allowlist on an HTTPS proxy is **not** sufficient egress control. It cannot tell an inference call from an upload. It leaves real provider keys inside the agent's container. And it cannot see *server-side* tools such as provider-hosted web search, which would let an agent search the web *through* the model API.

Every attempt therefore talks only to a ConveyorBench **model gateway**, an API-level reverse proxy running outside the sandbox:

| Function | Rule |
| --- | --- |
| Credentials | Real provider keys live only in the gateway. The sandbox gets a per-attempt token that the gateway maps to a key with its own spend cap |
| Allowed traffic | Only the inference endpoints and methods each harness needs, with request-size and rate limits |
| Server-side tools | Requests that enable provider-hosted web search, web fetch, code execution or file retrieval are **rejected**. Products are *also* launched with their own web tools disabled by flag, and the flags are published |
| Telemetry | Per request: timestamp, endpoint, status code, latency, token usage and cost. This is the source for throttle accounting and Track A cost |
| Audit | Denied requests are logged and feed the integrity column ([05](05-evaluation-scoring.md) §6.3) |

**Exception: subscription-authenticated products.** Products that can only reach their vendor directly, for example through a subscription login, cannot use the gateway.

- They run in a weaker mode: a hostname allowlist limited to that vendor's endpoints, with server-side web tools disabled only by the product's own flags.
- The manifest records `egress: allowlist`.
- The entry carries both labels, "wall-clock not equivalent" (§3.4) and "egress: allowlist", so readers can see it ran under weaker controls.

The M6 spike verifies the gateway with deliberate denied-path tests ([08](08-v0.1-plan.md) M6).

## 4. Track A — standardized model evaluation

- **One neutral harness**, version-pinned, not authored by any evaluated vendor. Same system prompt and tools (shell + file editing), same context-management policy, same step cap.
- The harness is selected in V0.1 milestone M6 ([08](08-v0.1-plan.md)). The selection rule is: Harbor's model-agnostic agent if the harness spike confirms it meets the requirements below; otherwise the closest maintained minimal harness found in the survey ([01](01-prior-art.md)).
- **Harness requirements:**
  - provider-agnostic model access;
  - full trajectory logging;
  - token and cost capture;
  - deterministic configuration;
  - runs headless in our sandbox.
- **Model settings:** each model runs at its provider's **documented default** reasoning setting, with sampling parameters left at provider defaults unless the API requires values. An additional "max reasoning" configuration may be published as a **separate, labelled entry**, never mixed with defaults.
- **Model identity:** prefer dated snapshot IDs. If only a floating alias exists, record the alias and the run dates, and flag the entry `alias` (results may not be reproducible later).
- **Routing:** first-party APIs preferred. If an aggregator is used, record the upstream provider. Hidden quantization or provider swaps are a known source of unexplained differences.
- **Honest naming:** Track A measures "model M under harness H", not "model M in general". Harness–model fit varies, so V1 should evaluate under **two** neutral harnesses to estimate harness sensitivity ([00-critique](00-critique-of-brief.md) C3).

### 4.1 Any model, including self-hosted

ConveyorBench is **model-agnostic**: any model that can be reached through the model gateway can be evaluated.

- **Supported API styles:** Anthropic-compatible Messages and OpenAI-compatible Chat Completions/Responses.
- **Sources:** first-party providers; aggregators (recorded with their upstream provider); and **self-hosted inference servers** exposing an OpenAI-compatible API, such as vLLM, SGLang, llama.cpp server, Ollama, LM Studio and TGI.
- **Track A:** the neutral harness only ever talks to the gateway, so adding a model is configuration, not code: an endpoint URL, a model name and optional sampling defaults.
- **Track B:** products that accept a custom endpoint, such as OpenCode or Codex with a custom provider, may also run self-hosted models through the gateway. Such entries are labelled.
- **Manifest fields for self-hosted entries:**
  - weights identifier and immutable revision (e.g. `org/model@<commit>` or a file SHA-256);
  - quantization;
  - inference server name and version;
  - hardware (accelerator type and count, memory);
  - context length;
  - sampling parameters;
  - tokens per second measured by the gateway.
- **Fairness:**
  - Self-hosted entries use the same wall-clock budget. Because hardware speed then matters, the leaderboard shows hardware and measured tokens/s next to the score.
  - Cost is reported as "n/a (self-hosted)" unless the submitter declares an hourly hardware rate, which is labelled as declared.
- **Reproducibility:** if the weights are public, maintainers can re-run a self-hosted entry with the recorded configuration (L2). Otherwise the entry is labelled "externally developed" (§10).

## 5. Track B — native agent evaluation

- Each product is version-pinned and runs headless with only the flags needed for unattended operation inside the sandbox, e.g. permission prompts disabled. **The exact command line is published.**
- The model is the product's default or an explicitly chosen model. Either way it is recorded and becomes part of the entry name: product version + model + settings.
- **No customisation:** no user instruction files, MCP servers, plugins, skills, hooks or custom subagents beyond the product defaults.
- **Authentication:** API keys through the model gateway are preferred, because usage is metered, throttling is observable and versions are pinned. If subscription credentials are used, the manifest records this, and the entry is labelled because rate limits and silent model routing may differ and the gateway cannot observe the traffic (§3.4).
- **Web tools off:** each product's built-in web search and fetch tools are disabled by flag, and the gateway additionally rejects server-side tool requests (§3.5).
- **Telemetry:** whatever the product exposes (structured output streams, usage reports) is captured. Missing fields are published as `null`, never estimated, and cost is not ranked in Track B ([05](05-evaluation-scoring.md) §3.6).
- Track B and Track A have **separate leaderboards** (brief §5.2) and are never merged into one ranking.

## 6. Evaluation environment (clean room)

- **Only `/work/submission` is exported** from the agent sandbox, by the orchestrator, as a content-hashed archive. Nothing else crosses: no virtualenvs, no modified engine, no caches.
- **The archive is untrusted input.** It is imported with a safe-extraction protocol ([07](07-architecture.md) §6.1) that rejects links, devices, path traversal and oversized or disallowed files *before* anything is written, then repacks it canonically. The canonical archive's hash is the submission's identity.
- The evaluator runs in a **separate, pinned evaluation image** with the official engine, the hidden scenarios and the independent validator. It has no network.
- For each scenario, the engine runs inside the trusted evaluator process and the controller runs **alone in a hardened container**. The controller never sees scenario files ([04](04-controller-api.md) §12, [07](07-architecture.md) §3.2).
- Consequence: anything the agent did to its own environment, such as editing the engine or patching the scorer, cannot affect evaluation. It can only make the agent's own local testing misleading. The brief's "the agent cannot modify the evaluator" is enforced by architecture, not by policy.

## 7. Reproducibility levels

| Level | Promise | How it is verified |
| --- | --- | --- |
| **L1 — Evaluation** | Given a submission, the release's evaluation image and the scenario set, anyone gets **bit-identical** trace fingerprints and scores | CI re-evaluates a sample of published submissions on a fresh host at every release; any mismatch blocks the release |
| **L2 — Agent statistics** | Re-running a system's attempts yields a success rate inside the published CI | Phase 2: one system gets a second, independent batch of k attempts; overlap of CIs is checked and reported |
| **L3 — Audit artifacts** | Everything needed to audit a published number is downloadable | Per attempt: manifest, prompt, trajectory (where the product exposes it and terms allow), devlog, submission, per-scenario results; replays for the public showcase subset |

The agent phase is **not** bit-reproducible: model sampling and provider changes make that impossible. The protocol claims nothing more than L2 for it.

**Infrastructure noise.** Resource headroom (CPU, memory, pod or container errors) measurably changes agent success rates in published evaluations ([01](01-prior-art.md)). Agent-sandbox resources are therefore fixed per release and published. The L2 check spreads a system's attempts across **different days**, so that a bad provider afternoon does not become a capability claim.

## 8. Contamination and leakage controls

| Threat | Control |
| --- | --- |
| Hidden scenarios leak into training data or agent sandboxes | Stored privately; never mounted in agent sandboxes; replays published only for a rotating showcase subset that is removed from scoring once public |
| Reference controller copied | Private until its release is retired |
| Agent fetches published solutions | No internet in dev sandboxes |
| Model trained on the public dev set and generator | Expected and acceptable (it is documentation). Scored sets use fresh secret seeds per release |
| Long-term saturation and memorization | **Release rotation**: each release (e.g. `2027.1`) gets new hidden seeds and may widen documented ranges; retired hidden sets become public dev material |
| Training-data canary | A unique GUID canary string in every public benchmark file, with a do-not-train notice. The canary is a **label only**: it is never used as a secret, key or decryption material, because a model has been documented using a public canary to decrypt an answer set ([01](01-prior-art.md)) |
| Model release date after the benchmark release | Both dates recorded on the leaderboard |
| Tasks found defective after release (this happens even after careful human review) | Public **errata log**; versioned releases; an explicit rule for which results remain comparable across versions; a fix budget planned after each release |

### 8.1 Owner policy: public code, private active exams (adopted 2026-10-24)

- Code, rules, generator, practice (dev) days and every **retired** exam are public. The **active exam** and its generating keys are private and never enter the public repository or an agent's build environment.
- A replay of an active exam day is never published. A day whose replay has been shown is retired from scoring. Exam feedback is bounded; the numeric bound is not yet set.
- Commitment hashes published before scoring show a set was not swapped; they do not prove honest scores, so evaluation is also checked by the independent validator and re-run by maintainers.
- Implementation status (reviewed sandbox and run records, remaining qualification and public-service boundaries): [evaluation-integrity.md](../evaluation-integrity.md).

## 9. Conflict of interest and disclosure

- Phase 0 was drafted by AI agents (Claude, with Codex and Kimi as reviewers). The benchmark will rank products from those vendors. Task design, reference solutions and thresholds could unintentionally favour one vendor's "style" of solution.
- **Mitigations:**
  - At least two algorithmically different reference controllers, authored by different vendors' models and reviewed by a human.
  - Alternative-solution grader tests ([05](05-evaluation-scoring.md) §7.1).
  - Thresholds pre-registered before any system is scored.
  - A cross-vendor review of each task before release.
  - A disclosure section on the website and in any paper.

## 10. Third-party results (V1 onward)

- **Evaluation is always re-run by the maintainers**, from the submitted controller plus manifest. Self-reported scores are never accepted.
- **Agent-phase claims** (budget, configuration) cannot be verified from outside. Entries are labelled either **"maintainer-run"** or **"externally developed, evaluation verified"**, and the default leaderboard view shows maintainer-run entries only.
- **All attempts count.** Submitters declare every attempt they ran. There are no retractions and no best-of-N headlines, and the number of submissions per system is shown. Selective reporting is a documented way leaderboards mislead ([01](01-prior-art.md)).
- **Terms of service:** before publication, each provider's terms on benchmarking and publishing outputs are checked and recorded ([10](10-risk-register.md) R24).
