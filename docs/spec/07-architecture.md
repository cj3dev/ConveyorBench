# 07 — Technical architecture

Deliverable 7 of the Phase 0 specification. Status: **proposed**. Facts about third-party frameworks come from the prior-art survey ([01](01-prior-art.md)); the harness choice is confirmed by a spike in V0.1 milestone M6.

> **Recommendation (summary)**
> - **Python engine** (pure, standard library only, integer state) plus a **TypeScript/React Three Fiber viewer**. They meet only at versioned JSON Schemas: scenario, protocol, replay, results and manifest. Schemas are the single source of truth, and code generation produces both the Python and TypeScript types.
> - A **two-phase pipeline with a trust boundary**:
>   - *Agent phase:* any harness, inside a network-restricted sandbox. It produces exactly one artifact, the submission archive.
>   - *Evaluation phase:* a **clean-room evaluator** that we own, with no network. The engine runs in the trusted evaluator process; the controller runs alone in a hardened, network-less container that speaks the protocol over stdin/stdout. Every trace is then checked with an independent validator.
> - **Harnesses are adapters, not foundations.**
>   - Use Harbor for the agent phase. It has the native CLIs and the neutral agent; its separate-verifier mode is real but has no inner boundary.
>   - ConveyorBench's evaluator never depends on any harness, and hidden data never enters one.
>   - All model traffic goes through a ConveyorBench model gateway.
> - Isolation: **hardened Docker for V0.1**, and **gVisor or microVMs before accepting public third-party submissions**.
> - Results: **content-addressed files plus SQLite** in V0.1. The website is a static export, with no live server to operate.
> - Hosting reality: the current development host (4 vCPU, 15 GB RAM, disk 94 % full) can run the V0.1 pilot only sequentially and only after freeing about 20 GB. Anything larger needs cloud sandboxes or a separate evaluation box (a decision for later).

## 1. System overview

```
 PUBLIC (open source)                                         PRIVATE (maintainers only)
 ┌──────────────────────┐                                     ┌──────────────────────────┐
 │ Task bundle          │                                     │ Hidden scenario sets     │
 │ TASK.md, docs, dev   │                                     │ Reference controllers    │
 │ scenarios, cb devkit │                                     │ Release signing key      │
 └─────────┬────────────┘                                     └────────────┬─────────────┘
           │ baked into image                                              │ mounted read-only
           ▼                                                               ▼
 ┌─────────────────────────────┐  submission.tar  ┌──────────────────────────────────────────┐
 │ AGENT PHASE (per attempt)   │ ───────────────► │ EVALUATION PHASE (clean room, no network)│
 │ sandbox: /work + harness    │  (only artifact  │  per scenario:                           │
 │ egress: model gateway only  │   that crosses)  │ engine (trusted) ⇄ stdio ⇄ [ctrl ctr]    │
 │ adapter: Harbor/native CLI  │                  │  validator re-checks every replay        │
 │ out: manifest, trajectory,  │                  │  scoring + bootstrap statistics          │
 │      devlog, telemetry      │                  └───────────────────┬──────────────────────┘
 └─────────────┬───────────────┘                                      │ results, replays, timing
               │ manifest + telemetry                                 ▼
               └─────────────────────────────►┌─────────────────────────────────────────────┐
                                              │ RESULTS STORE: content-addressed files +    │
                                              │ SQLite index → static JSON export           │
                                              └───────────────────┬─────────────────────────┘
                                                                  ▼
                                              ┌─────────────────────────────────────────────┐
                                              │ VIEWER + LEADERBOARD (static site, browser) │
                                              │ replays (3D), comparisons, profiles, CIs    │
                                              └─────────────────────────────────────────────┘
```

## 2. Repository layout

This refines brief §9. The changes are deliberate: `schemas/` is the contract layer; the validator is separate from the engine; private assets get their own repository.

```
conveyorbench/                    (public)
├── schemas/        JSON Schema 2020-12: scenario, static-info, observation, actions, replay, result, manifest
├── engine/         cb_engine     — authoritative simulation (pure Python, stdlib only)
├── validator/      cb_validator  — independent trace checker; MUST NOT import cb_engine (CI contract)
├── scenarios/      cb_scenarios  — generators, public dev sets, scenario linter
├── sdk/            conveyorbench  — controller SDK + `cb` dev CLI (run, eval-dev, gen, render, explain, check, view)
├── baselines/      no-op, naive, safe-static (public)
├── evaluator/      cb_eval       — clean-room runner, metrics, scoring, statistics, known-bad suite
├── harness/        cb_harness    — adapters (Harbor tasks, native CLI configs, neutral agent), manifest + telemetry import
├── viewer/         TypeScript app — replay viewer + leaderboard (static build)
├── docs/           vision, spec, methodology, rules, task docs
└── tools/          codegen, release scripts
conveyorbench-private/            (private)
├── hidden/         hidden scenario sets per release (+ hashes)
├── reference/      reference controllers (≥ 2, different algorithms)
└── releases/       sealed release manifests
```

Tooling: a **uv** workspace (Python 3.12) and **npm workspaces** (Node 24 is already on the host; pnpm is not and isn't needed). `datamodel-code-generator` turns the schemas into Python types and `json-schema-to-typescript` into TypeScript types. CI fails if generated code is stale.

## 3. Key decisions and alternatives

### 3.1 Engine language

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **Python** | Same language as the controller API and the agents' strongest language; agents can read the public engine as the ultimate rules reference; the evaluation and statistics ecosystem is Python; Harbor and Inspect are Python | Slow (fine at V0.1 scale, [03](03-simulation-model.md) §8); the browser cannot re-simulate (not needed: the viewer replays logs) |
| TypeScript | The same engine could run in the browser for "what-if" play | Agents need Node toolchains; the Python SDK would talk to a TS engine anyway; two languages in the core |
| Rust (+PyO3, +WASM) | Speed; strongest determinism tooling; one engine in Python and in the browser | 3–5× the build effort; slower iteration while rules are still changing |

**Recommendation: Python now.** Keep the integer and order-independence rules so that a later Rust port can be verified against golden traces if profiling demands it.

### 3.2 Episode topology (engine ⇄ controller)

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| One container: engine user plus a controller confined by nsjail/bubblewrap | One container start per episode; simple pipes | Scenario file and controller share a kernel *and* a filesystem view; isolation rests on correct file permissions |
| Two containers per episode, Unix socket on a shared tmpfs volume (original proposal) | The controller container never contains scenario files at all; independent resource limits; the controller container can run under a stronger runtime (gVisor) without slowing the engine | About 0.5–1 s extra start-up per episode (≈ 1–2 minutes per 120-scenario evaluation) |

**Recommendation (revised during the V0.1 build): engine in the trusted evaluator process, controller alone in a hardened container.**

- The property that matters is that **the controller's container never contains scenario files, keys or evaluator state**. Running our own trusted engine in a second container adds start-up cost but no protection against the untrusted party.
- The controller container is started with `docker run -i` (no `--init`; no `--rm`: the evaluator removes it explicitly after reading its state) and speaks the protocol over its stdin/stdout. Inside it, the SDK host duplicates fds 0/1 for the protocol, then points fd 1 at stderr and fd 0 at `/dev/null` before importing user code. User prints, including C-level writes, therefore become logs and can never corrupt the protocol.
- The container's PID 1 is the trusted supervisor `conveyorbench.sdk.container`, which never imports submission code. It starts the SDK host in its own process group, keeps no copy of the protocol stdout, reaps orphaned processes, forwards SIGTERM/SIGINT to the host's group, and **exits as soon as the host exits**. `docker run -i` reports end-of-file on stdout only when the container exits, so this is what lets the evaluator see a crashed controller as a crash rather than a timeout.
- **Resource labels.** `R_MEMORY` comes from Docker's own host-side record of an OOM kill (`State.OOMKilled`, kept after exit). `R_PIDS` comes from the container's cgroup counters while it still runs (the timeout path), otherwise from the supervisor's reserved exit status 251, set when `pids.events` shows a refused fork. The supervisor maps controller exit codes 125, 126, 127 and 251 to 1, so a controller cannot produce Docker's client-error codes or the reserved status. Logs are never evidence. A controller running as the same user could tamper with the supervisor, but at most it relabels its own failure: no label grants success or a retry.
- The evaluator applies the same deadlines as the local runner to the container's stdout and kills the container on any fatal status.
- This replaces the earlier two-container and Unix-socket design.

### 3.3 Isolation technology

| Option | Strength | Overhead / effort | Use |
| --- | --- | --- | --- |
| **Hardened Docker (runc)**: `--network none`, read-only rootfs, `--cap-drop ALL`, `no-new-privileges`, default seccomp, non-root user, cgroup CPU/memory/PIDs limits, small tmpfs | Good against ordinary misbehaviour; still a shared kernel | Low; already installed on the host | **V0.1** (maintainer-run pilots only) |
| gVisor (`runsc`) | User-space kernel; much smaller host-kernel attack surface | Moderate syscall overhead; not installed on the host | **Required before public third-party submissions** (V1) |
| Firecracker / Kata microVMs, or cloud sandboxes | Hardware virtualization | Higher start-up cost; infrastructure work, or use a provider | Option for scaled cloud runs |
| nsjail / bubblewrap only | Lightweight | Easy to misconfigure; weaker without a VM or gVisor | Not recommended as the sole layer |

**Agent sandboxes** need to reach model APIs. Each agent container sits on an internal Docker network with **no default route**. The only reachable service is the ConveyorBench **model gateway**, an API-level reverse proxy outside the sandbox ([06](06-fairness-reproducibility.md) §3.5) that:

- holds the real provider keys;
- forwards only the inference calls each harness needs;
- rejects provider-side web tools;
- logs per-request status, latency and tokens.

A plain hostname allowlist was rejected as the default. It would leave real keys inside the container, allow arbitrary payloads to allowed hosts, and miss server-side tools such as provider-hosted web search. It survives only as a *labelled* fallback for subscription-authenticated products that cannot use the gateway ([06](06-fairness-reproducibility.md) §3.5).

### 3.4 Orchestration of the agent phase

**Requirements:**

- **(R1)** run native CLIs headless *and* a neutral model-agnostic agent;
- **(R2)** per-attempt sandbox whose only egress is the model gateway;
- **(R3)** pinned versions and published command lines;
- **(R4)** trajectory, token and cost capture;
- **(R5)** export of `/work/submission` as the only artifact;
- **(R6)** run on this host *and* on at least one cloud sandbox provider;
- **(R7)** hidden data never enters the agent environment. This holds automatically, because we do not use the harness's verifier for scoring.

What the survey found (verified against Harbor's documentation on 2026-10-22; details in [01](01-prior-art.md)):

- **Harbor** (Apache-2.0; latest stable v0.24.0, 5 Oct 2026; pre-1.0 with frequent breaking minor releases):
  - Ships about 40 pre-integrated native agent CLIs plus a model-agnostic neutral agent (Terminus-2, via LiteLLM) and mini-swe-agent.
  - Since May 2026 it has an opt-in **separate-verifier mode**: a fresh environment receives only declared artifacts, which Harbor's own docs call "still untrusted input". The docs say this becomes the default for new tasks from v0.25.
  - Harbor restores the artifact into the *same* verifier container as the tests. So it does **not** isolate an untrusted controller from hidden data during evaluation.
  - Harbor's usage telemetry is **on by default** and must be disabled (`HARBOR_TELEMETRY=off`).
- **Inspect AI** (UK AISI) has strong logging, epochs and model breadth, but no built-in separate trusted evaluation phase. Its bridge for native CLIs changes their behaviour, which is a poor fit for Track B.
- The **HAL** harness repository was archived in July 2026.
- **Daytona**, one of Harbor's main cloud sandbox providers, archived its open-source repository in October 2026. No single cloud provider should be mandatory.

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **Harbor for the agent phase only** | Native CLIs and a neutral agent already integrated; per-phase network policy; trajectory format (ATIF); artifact export with sanitization | Pre-1.0 churn (pin versions); default-on telemetry; its verifier cannot be the authoritative scorer for us (no inner boundary) |
| Inspect AI | Mature logging and viewer; many providers; repeats | Native-CLI bridging alters product behaviour; no trusted evaluation phase |
| Custom Docker runner | Full control | Re-implements about 40 agent adapters, telemetry parsing and cloud backends |

**Recommendation: Harbor for the agent phase, behind our own `cb_harness` adapter interface.**

- **Official scoring always happens in ConveyorBench's own clean-room evaluator, outside Harbor**, consuming the exported submission artifact.
- Harbor's separate verifier may run only a *non-authoritative* smoke check (`cb check` plus the public dev set) that contains **no hidden data**. Hidden sets never enter any Harbor task, dataset, Hub upload or telemetry stream.
- Pin the Harbor version per release, set `HARBOR_TELEMETRY=off`, and point every harness at the model gateway (§3.3).
- The **M6 spike** (1 day) verifies R1–R6 on a real attempt and records ADR-010. It specifically checks that every pilot CLI accepts the gateway's base URL and per-attempt token in place of a real key. Harbor normally installs agents with real keys inside the container, which our gateway design replaces. The fallback, if R2 or R5 fail, is a custom Docker runner for Track B, with Harbor's neutral agent or Inspect kept for Track A.

### 3.5 Replay encoding

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **NDJSON + gzip, keyframes every 60 ticks** | Human-readable, streamable, trivial in Python and the browser (`DecompressionStream`), diff-friendly | Larger than binary; gzip blocks random access (fine at ≤ 5 MB) |
| MessagePack / CBOR | Smaller, faster | Not human-readable; needs codecs |
| Arrow / Parquet columns | Excellent for analytics | Awkward for event streams and browser streaming |

**Recommendation: NDJSON + gzip** in V0.1. Move to chunked binary only if replays exceed about 20 MB.

### 3.6 Viewer stack

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **React + React Three Fiber + drei + zustand** | UI-heavy app (timeline, inspector, metrics panels) where React is the natural fit; R3F handles instanced meshes and frame loops well; large ecosystem | One abstraction layer above Three.js |
| Vanilla Three.js + a separate UI framework | Maximum control | The UI and scene state have to be wired up by hand |
| Babylon.js / PlayCanvas | Strong engines | Smaller ecosystem for React-style UI |
| Unity/Godot WebGL export | Polished visuals | Heavy bundles; poor fit for web-native inspection UI; licence and tooling friction |

**Recommendation: React + React Three Fiber.** Full design in [09](09-visual-experience.md).

### 3.7 Results storage

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **Content-addressed files + SQLite index**, static JSON export | Zero services to operate; artifacts are the source of truth; trivially archived and published | Single-writer |
| Postgres | Concurrent writers, rich queries | A service to run, which the workspace rules discourage on this host |
| Parquet + DuckDB | Fast analytics | Not needed until thousands of attempts; can be added on top later |

**Recommendation: files + SQLite**, adding Parquet/DuckDB exports for analysis in V1.

## 4. Data contracts (schemas)

| Schema | Producer → consumer | Notes |
| --- | --- | --- |
| `scenario` | generator → engine, validator, viewer | Canonical JSON; SHA-256 is the scenario's identity |
| `static-info`, `observation`, `actions` | engine ⇄ controller | Protocol `cb-ctrl/0.1` ([04](04-controller-api.md)) |
| `replay` | engine → validator, viewer, `cb explain` | §5 |
| `result` | evaluator → store, statistics | Per scenario ([05](05-evaluation-scoring.md) §2) |
| `manifest` | harness → store | Per attempt ([06](06-fairness-reproducibility.md) §2) |
| `release` | maintainers → everyone | Pins every version and hash of a benchmark release |

Changing a schema is a versioned event. Breaking changes bump the major version and come with a migration note.

## 5. Replay format `cbr/0.2`

```jsonc
{"type":"header","format":"cbr/0.2","engine":"0.1.0","rules":"0.1.0","scenario_sha256":"…","controller":{"name":"…","submission_sha256":"…"},"layout":{…},"keyframe_every":60}
{"type":"tick","t":0,"ev":[["ARRIVE",1,"IN1",{"dest":"D01","prio":"STANDARD","hazmat":false,"weight":"L","due_truck":0}]],"act":{"ok":[],"rej":[]},"mv":[],"tx":[[1,"IN1","s1"]],"dl":[],"dep":[],"st":[],"vio":[],"note":[],"h":"9f2c…"}
{"type":"keyframe","t":60,"state":{…},"state_hash":"…"}
{"type":"footer","ticks":3600,"status":"OK","fingerprint":"…","engine_metrics":{…},"seal":"…"}
```

| Field | Meaning |
| --- | --- |
| `ev` | Exogenous events applied this tick |
| `act` | Accepted actions plus rejected ones (with index and error code) |
| `mv` | Item IDs that advanced one slot within their segment |
| `tx` | Node crossings `[item, from, to, detail]` (detail = diverter decision source or merge win) |
| `dl` | Bin entries |
| `dep` | Truck departures with per-item outcomes |
| `st` | Status changes |
| `vio` | Violations |
| `note` | Controller notes |
| `h` | Rolling hash chain |
| `fingerprint` (footer) | The `h` of the last tick or keyframe record: the identity of the recorded trace |
| `seal` (footer) | The chain step applied to the footer itself (below) |

**Hash chain and footer seal.** The chain starts at `SHA-256(canonical JSON of the header)`. Each tick and keyframe record carries `h = SHA-256(bytes.fromhex(previous) || canonical JSON of the record without h)`. The footer is written after the last `h`, so the chain alone does not cover it. Since `cbr/0.2` the footer is sealed: `seal = SHA-256(bytes.fromhex(fingerprint) || canonical JSON of the footer without seal)`, the same step applied to the footer body. `ticks`, `status` and `engine_metrics` therefore cannot be edited without recomputing the seal. `fingerprint` keeps its meaning, so the seal does not change any trace fingerprint. The engine writes the seal; the validator, the CLI reader and the viewer recompute it, and a missing or wrong seal is a failed check exactly like a broken `h`.

The chain and the seal are unkeyed. They show that a file is consistent with itself, and anyone can recompute them after changing a replay; whether a replay is the official record is established by the validator's re-simulation against the scenario and by the evaluator's manifest, never by these hashes.

**Older files.** `fbr/0.1` had no seal: one word of its last line (for example `status`) could be changed without touching any hash, and every reader still reported the file as verified (audit finding IN-02, 2026-11). Readers of this version refuse an `fbr/0.1` file with a message that names it as the older format; the episode has to be recorded again. No converter is provided: the committed fixtures are recorded again from their sources by `tools/regen-fixtures.sh`.

The viewer **never re-simulates**. It applies `mv`, `tx`, `dl` and `dep` and checks the result against the keyframes ([09](09-visual-experience.md) §6).

## 6. Security model

| Boundary | Threat | Controls |
| --- | --- | --- |
| Agent sandbox → world | Agent fetches solutions (including through provider-side web tools), exfiltrates credentials, attacks the host | No direct egress; model gateway holding real keys, allowing inference calls only and rejecting server-side tools; product web tools disabled by flag; non-root; no Docker socket; no host mounts |
| Agent sandbox → evaluation | Agent tampers with the evaluator or hidden data | Hidden data never present; only the submission archive crosses, through the safe import protocol (§6.1); evaluation in a separate image, outside the harness |
| Controller → engine | Malicious messages, resource exhaustion | Schema validation; message size caps; timeouts; controller alone in its own container; cgroup limits |
| Controller → host | Sandbox escape | V0.1 hardened runc (maintainer-run code only); **gVisor/microVM mandatory before third-party submissions** |
| Controller → later episodes | Memory across episodes: recognising a re-run, adapting from day to day, passing facts to a later evaluation | Fresh process, fresh container and fresh copy of the submission for every episode; container removal checked. **Not closed on shared-kernel Docker:** a deliberate covert channel through shared read-only image files and host cache timing ([04](04-controller-api.md) §12). Closed by gVisor/microVM per episode |
| Controller → evaluator host | Filling the disk with replays; a container that outlives its episode | Per-episode replay cap; per-evaluation disk budget and free-space check before every episode; removal checked with a bounded number of retries. Either failure stops the evaluation, which is then incomplete |
| Supply chain | Compromised dependency in the dev kit or evaluator | Pinned lockfiles with hashes; minimal dependencies (engine is stdlib-only); SBOM per image |
| Results integrity | Tampered published numbers | Release manifests and result bundles hashed and signed (V1); anyone can recompute from artifacts (L1) |
| Harness telemetry | A third-party telemetry service receives job summaries (scores, tokens) from hidden-set work | Harness telemetry disabled; hidden sets never pass through a harness |

### 6.1 Safe submission import

The submission archive is attacker-controlled.

**Where it is parsed (as built).** The archive is parsed on the evaluator host, by a short-lived child process of the evaluator with hard limits: 256 MiB of address space, 10 s of CPU, 16 MiB of file size, and a 15 s deadline enforced by the parent. That process runs as the evaluator user, with the evaluator's view of the filesystem and network. **It is a resource limit, not a container and not an OS sandbox.** A bug in the gzip, tar or TOML parser would therefore compromise the evaluator host, with access to the exam files and the controller-seed secret. Run the evaluator as an unprivileged user on a host without network access.

**Open item (not built):** run the import worker inside the controller image, with no network, a read-only root filesystem, and only the archive and an empty output directory mounted.

The import steps:

1. **Enumerate before extracting.** Read the archive's index and reject the whole submission on any of these:
   - absolute paths, `..` components or duplicate names after Unicode/case normalization;
   - symlinks, hardlinks, device files or FIFOs;
   - file types outside the allowlist ([04](04-controller-api.md) §2);
   - a total over 5 MB, or more than 2,000 files;
   - a header at which the tar reader would stop, so that no later part of an archive is silently ignored.
2. **Extract** regular files only, with no-follow semantics, into a freshly created empty directory owned by the evaluator user. The modification and access times of every extracted file and directory are set to 0.
3. **Repack canonically:** sorted paths, fixed timestamps, uid/gid 0, mode 0644. The SHA-256 of the canonical archive becomes the submission's identity.
4. **Copy and mount read-only, once per episode.** Every episode (first run, determinism re-run, timeout confirmation) gets its own copy of the extracted tree: new files, times 0, in a per-episode directory with a neutral name, mounted read-only into that episode's container and deleted afterwards ([04](04-controller-api.md) §12).

Submission *code* is never imported or executed outside the controller container. The archive's *bytes* (the gzip stream, the tar headers and the TOML manifest) are parsed on the host as described above.

The import is tested with a corpus of malicious archives (path traversal, symlink escape, zip-bomb-style size, Unicode collisions) in CI.

## 7. Testing and CI

| Job | What it proves |
| --- | --- |
| Lint and types (ruff, pyright/mypy, tsc) | Basic hygiene; float/set-iteration lint rules on the engine |
| Unit + property tests (Hypothesis) | Conservation, exclusivity, legal moves, merge/chute limits |
| Determinism matrix | Python 3.12 × 3.13 × several `PYTHONHASHSEED` values × shuffled visit order → identical fingerprints |
| Golden traces | Engine matches the hand-written expected traces from the rules doc |
| Engine ⇄ validator equivalence | Zero disagreements on golden traces plus a fuzz corpus of about 1,000 random episodes |
| Validator mutation corpus | 100 % of injected trace corruptions caught |
| Grader suite | Known-bad controllers classified correctly; trivial strategies score ≈ 0 ([05](05-evaluation-scoring.md) §7.1) |
| Viewer conformance | Delta reconstruction equals the keyframe hashes on the replay corpus; production build succeeds |
| Schema codegen freshness | Generated Python/TS types are in sync |
| Import contract | `cb_validator` never imports `cb_engine`; the engine imports only the standard library |
| Scenario-set integrity | Dev and hidden set hashes match the release manifest (the hidden check runs in the private repo's CI) |

On the development host, heavy suites run through `scripts/agent-build-scope.sh` (workspace rule). Public CI runs on hosted runners once the repository is public.

## 8. Extensibility (beyond factories)

The brief wants new environments without rewriting the evaluation framework. The seams are:

- an engine package implementing `load(scenario) → state`, `observe`, `apply`, `step` and `snapshot`;
- a schema set;
- a validator;
- a task's metric definitions.

The evaluator, sandboxing, statistics, results store and viewer shell are environment-agnostic. Only the viewer's scene module and the metric plugins are per-environment. **This is designed for, but not built, in V0.1.** One environment proves the seams before a second exists, which avoids speculative generality.

## 9. Operations on the current host

| Fact (checked 2026-10-22) | Implication |
| --- | --- |
| 4 vCPU, 15 GB RAM (≈ 7 GB available) | At most one agent attempt at a time, plus 2–3 parallel evaluation episodes |
| Root disk 94 % used, about 6.6 GB free | **Blocker for any real run.** Agent images (Node + Python) plus artifacts need about 15–20 GB. Free space or use other compute first |
| Docker 29 (runc only), cgroup v2, no gVisor | Hardened runc is fine for the maintainer-run V0.1 pilot; gVisor must be installed later |
| System Python 3.9; `uv` available | Use uv-managed Python 3.12 per project; never the system Python |
| Workspace rules: no daemons from provider shells; heavy work via the build-scope wrapper | Batch runs go through `agent-build-scope.sh` or a dedicated systemd scope; no long-lived services started from agent shells |
