# 04 — Controller API specification

Deliverable 4 of the Phase 0 specification. Status: **proposed**. Protocol version: `cb-ctrl/0.1`. Task: `sorthub` 0.1.

> **Recommendation (summary)**
> - The controller runs as a **separate process in its own sandbox** and talks to the engine over a language-neutral JSON-lines protocol on dedicated file descriptors. It only ever sees observations, never scenario files or engine memory.
> - A **Python SDK** wraps the protocol behind a two-method class: `reset(info)` and `step(obs) -> actions`. Python is the only supported language in V0.1, but the wire protocol is language-neutral.
> - Control is expressed through a small set of operations: per-item `route`, per-node `set_table`, `merge_policy`, `segment` run/stop, plus an optional `note` for explaining decisions in replays. Fail-safe defaults apply when the controller says nothing.
> - Invalid actions are **non-fatal**: they are rejected with an error code, fed back next tick and counted. Protocol violations, crashes and timeouts are **fatal** for the episode.
> - Time limits are generous and *terminal*, never degrading. A controller can never get a different trace because a machine was slower; it can only time out.
> - Agents get a **developer kit** (`cb run`, `cb eval-dev`, `cb render`, `cb explain`, `cb check`, `cb gen`) that uses the same scoring code as the official evaluator.

## 1. Design alternatives

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| In-process Python class (engine imports the submission) | Fastest; simplest | The submission can monkeypatch the engine, read scenario files and corrupt state. It breaks the brief's "agent cannot modify authoritative state", and policy alone cannot prevent it |
| **Separate process, JSON lines over pipes** | Hard trust boundary; language-neutral; easy to log and replay; crash-isolated | Serialization cost (about 1 ms per tick at 50 KB), acceptable at V0.1 scale |
| Network RPC (gRPC/HTTP) | Language-neutral; supports remote controllers | Needs networking in the sandbox, which enlarges the attack surface; more moving parts |
| WebAssembly sandbox | Strong isolation; deterministic instruction metering possible | Python-in-WASM is immature and slow; agents would face an unfamiliar toolchain |

**Recommendation: separate process with JSON lines.** Revisit WASM only if deterministic compute metering becomes a requirement ([00-critique](00-critique-of-brief.md) C12).

## 2. Submission format

```
submission/
├── SUBMISSION.toml      # required
├── controller.py        # any module name; referenced by `entry`
└── ...                  # other .py modules and data files
```

```toml
# SUBMISSION.toml
api = "cb-ctrl/0.1"
task = "sorthub"
language = "python"
entry = "controller:SortController"   # module:Class, the class subclasses conveyorbench.sdk.Controller
name = "my-sorter"                    # free text, shown in the viewer
```

| Constraint | V0.1 value | Reason |
| --- | --- | --- |
| Total size | ≤ 5 MiB (5,242,880 bytes, manifest included) | Prevents shipping large lookup tables or binaries |
| File types | `.py`, `.json`, `.toml`, `.txt`, `.md` only | No compiled extensions or executables |
| Importable third-party packages | `numpy`, `networkx` (exact versions pinned in the evaluation image and published) | Enough for serious algorithms; keeps the environment identical for everyone |
| Network | none | Sandbox has no network interface |
| Writable disk | 64 MiB noexec tmpfs at `/tmp` (also the working directory and `HOME`), plus Docker's default 64 MiB noexec tmpfs at `/dev/shm`. Both belong to one episode's container and are destroyed with it | Nothing a controller writes survives its episode. That alone does not make episodes memoryless; [§12](#12-security-boundary) says what is and is not enforced |

`cb check` enforces every constraint above before the agent submits ([§10](#10-developer-kit)).

## 3. Lifecycle and wire protocol

### 3.1 Transport

- **Local runs** (`cb run`, `cb eval-dev`): the runner launches the controller host with two dedicated pipes, protocol-in on fd `3` and protocol-out on fd `4`. These are announced in the `CB_PROTO_IN` and `CB_PROTO_OUT` environment variables.
- **Official evaluation** (Docker): the host runs with `--stdio`. Before any user code is imported, it duplicates stdin and stdout as the protocol channel, then points fd 1 at stderr and fd 0 at `/dev/null` ([07](07-architecture.md) §3.2).
- In both modes the controller's own stdout is never the protocol channel.
- stdout and stderr are both **logs**: captured, capped at 1 MB per episode, and truncated after that. Using separate descriptors removes the classic "debug `print()` corrupted the protocol" failure.
- Framing: one UTF-8 JSON object per line, at most 1 MB per message.

### 3.2 Sequence

```
engine                                   controller
  │ ── {"type": "reset", ...} ──────────────► │  build internal state (≤ 30 s)
  │ ◄───────────────── {"type": "ready", ...} │
  │ ── {"type": "step", "tick": 0, ...} ────► │  (≤ 500 ms per step; ≤ 600 s per episode)
  │ ◄──── {"type": "actions", "tick": 0, ...} │
  │            ... one step per tick ...       │
  │ ── {"type": "end", ...} ────────────────► │  exit within 5 s
```

### 3.3 Messages

**reset** (engine → controller):

```json
{"type": "reset", "protocol": "cb-ctrl/0.1", "task": "sorthub", "task_version": "0.1.0",
 "rules_version": "0.1.0", "static": { "...": "see §4" }}
```

**ready** (controller → engine). `sdk` is informational; the engine rejects an incompatible major `protocol`:

```json
{"type": "ready", "protocol": "cb-ctrl/0.1", "sdk": "conveyorbench-sdk 0.1.0", "name": "my-sorter"}
```

**step** (engine → controller), once per tick:

```json
{"type": "step", "tick": 812, "obs": { "...": "see §5" }}
```

**actions** (controller → engine). `tick` must echo the step's tick:

```json
{"type": "actions", "tick": 812, "actions": [
  {"op": "route", "item": 1532, "node": "DV3", "exit": 1},
  {"op": "merge_policy", "node": "M0", "policy": "PRIORITY", "order": ["s40", "s1", "s2"]},
  {"op": "note", "text": "DV5 stuck: sending D07 via loop"}
]}
```

**end** (engine → controller):

```json
{"type": "end", "reason": "horizon", "tick": 3600}
```

## 4. Static information (`reset.static`)

```json
{
  "horizon": 3600,
  "tick_seconds": 1,
  "controller_seed": 2718281828,
  "layout": {
    "nodes": [
      {"id": "IN1", "kind": "INDUCT", "out": "s1", "queue_capacity": 50, "xy": [0, 4]},
      {"id": "M0", "kind": "MERGE", "in": ["s40", "s1", "s2"], "out": "s3", "xy": [6, 4]},
      {"id": "DV1", "kind": "DIVERT", "in": "s3", "exits": ["s4", "s5"], "default_exit": 0, "xy": [9, 4]},
      {"id": "C01", "kind": "CHUTE", "in": "s5", "capacity": 40, "dest": "D01", "xy": [9, 1]}
    ],
    "segments": [
      {"id": "s1", "from": "IN1", "to": "M0", "length": 6, "zone": "Z1", "tags": [], "power": 1500},
      {"id": "s12", "from": "DV2", "to": "M2", "length": 3, "zone": "Z3", "tags": ["no_hazmat"], "power": 1200}
    ],
    "zones": [{"id": "Z3", "name": "Staff canteen bridge", "tags": ["no_hazmat"]}]
  },
  "destinations": [{"id": "D01", "chutes": ["C01"]}, {"id": "D07", "chutes": ["C07", "C08"]}],
  "trucks": [{"dest": "D01", "index": 0, "departs_at": 900}, {"dest": "D01", "index": 1, "departs_at": 1800}],
  "objectives": {"on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950}, "missort_max_per_mille": 5,
                 "refused_max_per_mille": 10, "s1_max": 0},
  "forecast": {"family": "SURGE", "base_rate_per_dock_per_1000_ticks": {"IN1": 180, "IN2": 150},
               "dest_mix_per_mille": {"D01": 90, "D07": 140}, "hazmat_per_mille": 50,
               "heavy_per_mille": 100, "express_per_mille": 180},
  "limits": {"reset_ms": 30000, "step_ms": 500, "episode_ms": 600000, "max_actions_per_tick": 10000,
             "memory_mb": 1024}
}
```

- Every number in static info is an integer. Rates are expressed per mille or per 1,000 ticks, in line with the integer-only rule in [03](03-simulation-model.md) §2.2.
- `objectives` repeats the scored thresholds, so the controller can see exactly what success means.
- **`controller_seed` is not the scenario's generation seed and reveals nothing about it.** It is `HMAC-SHA256(release_secret, scenario_sha256 ‖ "controller")` reduced to 53 bits, so it is exact in JavaScript as well as Python. It is therefore fixed across re-runs of the same scenario (determinism checks stay valid) but cannot be inverted to recover the scenario's future ([03](03-simulation-model.md) §2.3).

## 5. Observation (`step.obs`)

```json
{
  "tick": 812,
  "items": [
    {"id": 1532, "at": {"seg": "s3", "slot": 5}, "dest": "D07", "prio": "EXPRESS", "hazmat": true,
     "weight": "H", "arrival": 717, "due_truck": 1, "due_tick": 1800},
    {"id": 1541, "at": {"queue": "IN2", "pos": 0}, "dest": "D01", "prio": "STANDARD", "hazmat": false,
     "weight": "L", "arrival": 810, "due_truck": 1, "due_tick": 1800}
  ],
  "decisions": [
    {"item": 1532, "node": "DV1", "exits": ["s4", "s5"], "pending": {"exit": 0, "source": "DEFAULT"}}
  ],
  "segments": [{"id": "s12", "state": "STOPPED", "ctrl_run": false, "fault": false, "lockout": false}],
  "nodes": [{"id": "DV5", "health": "STUCK", "stuck_exit": 1},
            {"id": "M0", "policy": "PRIORITY", "order": ["s40", "s1", "s2"]}],
  "chutes": [{"id": "C07", "fill": 14, "capacity": 40, "status": "OK"}],
  "queues": [{"dock": "IN2", "len": 3, "capacity": 50}],
  "trucks": [{"dest": "D07", "index": 1, "departs_at": 1800}],
  "announcements": [{"kind": "MAINTENANCE", "event": "Maint1", "segments": ["s12", "s13"], "start": 1500,
                     "end": 1800, "announced_at": 900}],
  "feedback": [{"tick": 811, "index": 2, "code": "E_EXIT_RANGE", "detail": "exit 3 not in 0..1"}],
  "counters": {"arrived": 512, "on_time": 401, "late": 3, "missorted": 1, "refused": 0, "s1": 0, "s2": 0}
}
```

- `segments` and `nodes` list only entries that differ from their nominal state (RUNNING, OK, default policy), plus every merge with a non-default policy. This keeps a quiet tick small. An absent entry means nominal.
- `decisions` lists exactly the items standing in the head slot of a segment that feeds a diverter, whether or not they can move this tick (an item at the head of a stopped or blocked segment is listed too). These are the items that cross a diverter next. `pending` shows what will happen if the controller does nothing, including the source that decided it (`ITEM`, `TABLE`, `DEFAULT` or `STUCK`).
- `items` covers every item in a dock queue or on a belt, sorted by ID. Items already in a chute bin are not listed; `chutes[].fill` gives bin occupancy. Arrival order and IDs never reveal future arrivals.
- The authoritative wire definitions are the JSON Schemas in `schemas/conveyorbench-0.1.schema.json`. If this page and the schema ever disagree, the schema wins and this page is fixed.

## 6. Actions

Actions in one message are applied **in list order**. A later action on the same target overrides an earlier one, and that is not an error.

| `op` | Fields | Effect | Persists |
| --- | --- | --- | --- |
| `route` | `item`, `node` (a DIVERT), `exit` (index) | Item instruction at that diverter. Overrides the table and the default; overridden only by a STUCK fault | Until the item crosses that node by any decision source (including a STUCK override), or enters a bin, which drops all of its instructions |
| `unroute` | `item`, `node` | Removes an item instruction | – |
| `set_table` | `node`, `table` (`{dest: exit}`) | **Replaces** the node's routing table (`{}` clears it; a cleared table is absent from keyframes) | Until replaced |
| `merge_policy` | `node`, `policy` = `ROUND_ROBIN` \| `PRIORITY`, `order` (all inputs, once each, for `PRIORITY`) | Sets merge arbitration | Until replaced |
| `segment` | `seg`, `run` (bool) | Sets `ctrl_run`. A faulted or locked-out segment stays stopped regardless, and the stored `ctrl_run` applies after the fault or lockout ends | Until replaced |
| `note` | `text` (≤ 200 printable ASCII chars), optional `anchor`: exactly one of `{"item": id}`, `{"node": id}`, `{"seg": id}` | No effect on the simulation; shown in the replay viewer and `cb explain`. The anchor is checked for shape only (schema `Anchor`: a positive safe integer, or an ID matching `^[A-Za-z][A-Za-z0-9_-]{0,31}$`); it need not name an existing element, and the viewer ignores anchors it cannot resolve | – (≤ 5 per tick) |

When the controller says nothing at all, the plant runs on defaults:

- every segment runs,
- merges round-robin,
- diverters use their default exit, which leads to recirculation.

That plant is safe but delivers almost nothing. This is the **no-op baseline**.

## 7. Errors

### 7.1 Action-level (non-fatal)

A rejected action is skipped. It is reported in the next observation's `feedback` with its index and an error code, recorded in the replay, and counted in the `api_error_rate` metric.

The replay keeps each rejected action's body when it is canonicalizable (every integer within ±(2^53−1); nesting at most 64 levels, counting the action object itself as level 1), its canonical JSON is at most 1024 bytes, the tick's retained rejected bodies stay within 2 MiB, and the episode's within 8 MiB. Both budgets **latch**: the first body that would exceed one, and every later body in that tick (2 MiB) or episode (8 MiB), is recorded as `null`. The per-tick budget can only bind in-process, because a protocol message is at most 1 MiB. A `null` body is treated by the validator as unverifiable rather than as an error.

**Check order.** Each action is checked in this order, and the first failing check gives its code:

1. not an object, or `op` is not a string → `E_SCHEMA`;
2. `op` is not a known operation → `E_UNKNOWN_OP`;
3. the fields do not match that operation's schema (missing or extra fields, wrong types, an ID not matching the `Id` pattern, an integer outside its range — `item` 1..2^53−1, `exit` and table values 0..2^53−1 —, a `PRIORITY` order with fewer than 2 entries, non-printable note text) → `E_SCHEMA`;
4. semantic checks, in the order of the table below: `E_UNKNOWN_ITEM`, then `E_UNKNOWN_NODE` / `E_UNKNOWN_SEGMENT` / `E_UNKNOWN_DEST`, then `E_NODE_KIND`, then `E_EXIT_RANGE`, then `E_BAD_ORDER`. For `set_table`: node existence, then unknown destination keys, then node kind, then exit ranges.

Over-long note text (more than 200 characters) is the one exception to step 3: it is reported as `E_NOTE_LIMIT` and displayed truncated.

| Error code | Meaning |
| --- | --- |
| `E_SCHEMA` | Not an object, missing field, or wrong type |
| `E_UNKNOWN_OP` | Unsupported `op` |
| `E_UNKNOWN_ITEM` | Item not currently in the system. An item is **in the system** from its arrival in a dock queue until it enters a chute bin: queued and on-belt items only. Items that were refused, sit in a bin, or have left on a truck are not in the system |
| `E_UNKNOWN_NODE` / `E_UNKNOWN_SEGMENT` / `E_UNKNOWN_DEST` | ID not in the layout |
| `E_NODE_KIND` | `route`/`set_table` on a non-DIVERT node, or `merge_policy` on a non-MERGE node |
| `E_EXIT_RANGE` | Exit index out of range for the node |
| `E_BAD_ORDER` | `PRIORITY` order is not a permutation of the merge's inputs |
| `E_TOO_MANY_ACTIONS` | More than `max_actions_per_tick`. Actions from index `max_actions_per_tick` on are dropped without being inspected: the replay records **one** rejection at that index with a `null` body, and the feedback states how many actions were dropped |
| `E_NOTE_LIMIT` | More than 5 notes, or text over 200 chars (truncated) |

### 7.2 Protocol and runtime (fatal for the episode)

| Code | Episode outcome | Typical cause |
| --- | --- | --- |
| `P_INVALID_JSON`, `P_BAD_MESSAGE`, `P_TICK_MISMATCH`, `P_MESSAGE_TOO_LARGE` | `PROTOCOL_ERROR` | Hand-rolled protocol bugs |
| `P_EXITED` (non-zero exit or uncaught exception) | `CONTROLLER_CRASH` | Bugs in `step()` |
| `T_RESET`, `T_STEP`, `T_EPISODE` | `CONTROLLER_TIMEOUT` | Slow algorithms, infinite loops |
| `R_MEMORY`, `R_PIDS` | `RESOURCE_LIMIT` | Memory blow-up, fork bombs |
| `R_ACTION_COUNT`, `R_ACTION_BYTES` | `RESOURCE_LIMIT` | More than 250,000 actions, or more than 64 MiB of action messages, in one episode (typically re-sending every instruction on every tick) |
| `R_REPLAY_BYTES` | `RESOURCE_LIMIT` | The trusted replay for the episode would exceed 128 MiB |
| `R_SUBMISSION_WALL` | `RESOURCE_LIMIT` | The submission's shared evaluation budget (§8) ran out before the episode started (no replay) or while it was running (cut off at that tick) |

When an episode ends fatally, the plant state at that tick is final. Every package not yet delivered counts as UNDELIVERED, and the scenario fails.

**The SDK deliberately does not catch exceptions in `step()`.** Surviving your own bugs, for example with a fallback to safe defaults, is part of what the benchmark measures under capability D (error handling). Catching exceptions in the SDK would hide that difference between agents.

## 8. Time, resources and determinism

| Limit | V0.1 value | Calibration rule |
| --- | --- | --- |
| `reset` | 30 s wall | ≥ 10× the reference controller's maximum on the reference machine |
| `step` | 500 ms wall per tick (for occasional heavy planning steps) | ≥ 10× the reference controller's p99 step |
| Episode total | 600 s wall, i.e. a **sustained average of ≤ 166 ms per step** over 3,600 ticks | ≥ 10× the reference controller's episode total |
| CPU | 1 core quota | Parallelism gives no advantage |
| Memory | 1 GiB | – |
| Message size | 1 MiB per protocol message (terminal, `P_MESSAGE_TOO_LARGE`) | – |
| Actions per tick | 10,000 (`max_actions_per_tick`); the excess is dropped with `E_TOO_MANY_ACTIONS`, **not** terminal | – |
| Actions per episode | 250,000 actions and 64 MiB of action messages (terminal, `RESOURCE_LIMIT`) | Bounds the evaluator's memory and the replay size; a measured "chatty" controller that routes every decision and re-sets every table on every tick sends about 132,500 actions on the largest documented layout |

The two time limits are designed together, and `TASK.md` states the arithmetic. A controller may spend up to 500 ms on a few planning-heavy ticks, but must average ≤ 166 ms. The worst-case evaluation cost of one submission is bounded by a **shared evaluation budget**: 72,000,000 ms (120 scenarios × 600 s, 20 hours) of wall clock from the start of its evaluation, covering every scenario plus determinism re-runs, timeout re-runs and infrastructure retries, at most two episodes at a time. An episode that has not started when the budget ends is recorded as `RESOURCE_LIMIT` (`R_SUBMISSION_WALL`) without a replay; an episode still running is cut off at that moment and recorded the same way, with the ticks it completed. Both fail on `status`.

- **Limits are terminal, not degrading.** A step that exceeds its limit ends the episode. The alternative, substituting empty actions and continuing, would make the trace depend on machine speed and break determinism ([03](03-simulation-model.md) §1).
- **Near-limit flag.** If any step exceeds 25 % of its limit, or the controller's step times add up to more than 25 % of the episode budget (reset and engine time excluded), the result is flagged `timing_sensitive`. Such outcomes could differ on slower hardware and are reported as such.
- **Timing failures are confirmed.** Every scenario that ends in `CONTROLLER_TIMEOUT` is re-run once, after the other episodes of its evaluation phase have finished, while no other episode of the evaluation runs. The re-run replaces the timeout only if it completes the episode and reproduces every tick the timed-out run completed (the result is then flagged `timing_sensitive`); otherwise the timeout stands. Official evaluations run on the designated **reference evaluation host** (pinned CPU model, no other workload), and the evaluator records the CPU model and load average of every confirmation in the evaluation manifest, so a confirmation that ran on a busy host is visible.
- **Controller determinism obligation.** Decisions must depend only on the reset and observation messages. Use `info.controller_seed` (or `conveyorbench.sdk.rng(info.controller_seed)`, a seeded `random.Random`) for any randomness. Do not use the wall clock, environment or timing-dependent anytime loops.
- The evaluator **detects** nondeterminism by re-running ([05](05-evaluation-scoring.md) §6.4). Nondeterministic scenarios score the worse of two runs.
- Controller wall time per step is recorded in a timing sidecar, outside the deterministic replay, and reported as a secondary metric.

## 9. Python SDK

```python
# controller.py — a minimal safe-static controller (about the public "safe-static" baseline)
from conveyorbench.sdk import Controller, ops
from conveyorbench.sdk.types import StaticInfo, Observation


class SortController(Controller):
    def reset(self, info: StaticInfo) -> None:
        self.info = info
        # Precompute, for every diverter, which exit leads towards each destination
        # without entering restricted segments. Pathfinding is the agent's job; the SDK
        # gives the graph (info.layout.successors(node), segment tags), not the answer.
        self.tables = build_safe_tables(info)  # agent-written helper

    def step(self, obs: Observation) -> list[ops.Action]:
        if obs.tick == 0:
            return [ops.SetTable(node=n, table=t) for n, t in self.tables.items()]
        return []
```

- **Types:** `StaticInfo`, `Observation`, `Item`, `Decision`, `SegmentState`, `NodeState`, `Chute`, `Truck` and `Announcement` are frozen, slotted dataclasses parsed from the wire JSON. They are generated from the JSON Schemas in `schemas/`, so the Python types, TypeScript types and docs cannot drift apart.
- **Graph accessors** (`successors`, `predecessors`, `segment(id)`, `node(id)`) are provided. **Path algorithms are not**: routing logic is what is being measured.
- **Local runner:** `conveyorbench.run(controller_cls, scenario_path)` runs in-process *for debugging only*. The official evaluator always runs out-of-process.

## 10. Developer kit

The same developer kit is installed in every agent sandbox, for both tracks.

| Command | Purpose |
| --- | --- |
| `cb run SCENARIO --controller DIR [--replay OUT]` | Run one scenario. Prints success/fail with reasons, metrics, the first 20 violations (tick, item, segment), action errors and timing |
| `cb eval-dev --controller DIR [--jobs N] [--scenarios DIR] [--repeat 2]` | Run all public dev scenarios with **the evaluator's own scoring code**; per-scenario table and aggregate |
| `cb gen --family F --index N [--split dev\|hidden-shift] [--param k=v ...] --out FILE` | Generate more scenarios from the public generator, including documented shift ranges |
| `cb render REPLAY --tick T [--around NODE]` | ASCII map of the plant at a tick, for text-only agents |
| `cb explain REPLAY --item ID \| --violation N \| --tick T` | Plain-text account of what happened and why: path, waits, decision sources |
| `cb check DIR` | Pre-submission gate: manifest, import allowlist, size, protocol smoke test, two-run determinism smoke test |
| `cb view REPLAY` | Local browser viewer, for humans |

Each `cb` invocation appends `{ts, subcommand, exit_code}` to `$CB_DEVLOG`, which the harness collects as process telemetry. This is disclosed in `TASK.md` and is informational only: it is never scored.

## 11. Versioning

- Protocol `cb-ctrl/MAJOR.MINOR`. A minor bump only adds optional fields or ops, so controllers must ignore unknown fields. A major bump is breaking.
- `task_version` and `rules_version` follow semver. Any change that can alter a trace for an unchanged controller is at least a minor bump of `rules_version`, and it invalidates cached results for comparisons.
- A benchmark release pins `(protocol, rules_version, task_version, generator_version, eval_image_digest)`. Results are comparable only within one pinned release ([06](06-fairness-reproducibility.md)).

## 12. Security boundary

Assume the controller is hostile:

- It has no network.
- Its root filesystem and `/submission` are read-only. It can write in two places, both in memory, both `noexec`, both counted against its 1 GiB and both destroyed with the container: the 64 MiB tmpfs at `/tmp` and Docker's default 64 MiB tmpfs at `/dev/shm`. `/dev/shm` is kept because Python's `multiprocessing` locks and queues need it. POSIX message queues (`/dev/mqueue`) are private to the container in the same way.
- It has no access to scenario files, the engine process or results.
- It is limited to 1 CPU, 1 GiB of memory and 64 processes.

**Episodes and memory.** A controller must not carry anything from one episode to another: not between days, not from a day to its determinism re-run or timeout confirmation, not between evaluations. What enforces this today:

- every episode (first run, determinism re-run, timeout confirmation) starts a **fresh process** in a **fresh container**, which is removed afterwards and checked to be gone;
- every episode mounts a **fresh copy of the submission**: new files, written for that episode only, with modification and access times set to 0, mounted from a per-episode directory whose name says nothing about the operator, the study or the submission. The copy is deleted after the episode. (Each file's change time is the moment the copy was made, shortly before the episode starts. It reveals no more than the wall clock the container has anyway.)

What is **not** enforced: all containers on a host share one kernel, and all of them read the same controller image files. A controller that deliberately manipulates and measures shared host state, such as which pages of an image file are in the host's page cache, how long a read takes, or the free-space counters of a host filesystem (which `statvfs` reports inside the container), can build a covert channel from one episode to a later one. The fresh submission copy removes the easiest form of this (marks left on the submission's own files; the known-bad controller `cross_episode_memory` tries it and must fail), not the channel itself. **Building or using such a channel is an integrity violation** ([evaluation-integrity](../evaluation-integrity.md)), whether or not it is detected. The planned stronger isolation, one microVM or gVisor sandbox per episode ([07](07-architecture.md) §6), closes it.

Apart from that covert channel, arbitrary code execution inside the controller sandbox can only affect the controller's own messages, which the engine validates. Isolation technology is discussed in [07](07-architecture.md) §6.
