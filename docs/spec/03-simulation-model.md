# 03 — Deterministic simulation model

Deliverable 3 of the Phase 0 specification. Status: **proposed, awaiting CJ approval**.

> **Recommendation (summary)**
> - Fixed-tick, integer-only, discrete-time engine. No floats, wall clock, threads or hash-ordered iteration in authoritative state.
> - All randomness is generated before the run and stored in the scenario file: arrivals, faults, maintenance and truck delays. The engine is a pure function `(scenario, action stream) → trace` and needs no RNG at runtime.
> - Conveyors are slot-based "accumulating belts" with an order-independent movement rule (the maximal consistent move set, §3.3), so the result never depends on loop order.
> - The V0.1 world is one task, **SortHub** ("The Sorting Disaster"): inductions, merges, diverters, chutes, trucks, a recirculation loop, faults, announced maintenance and hazmat/weight restrictions.
> - Fail-safe defaults, so a do-nothing controller is always safe and always useless. Every safety violation can then be traced to a controller decision.
> - A second implementation of the rules (the independent validator, §7) checks every trace. The engine is never its own judge.

## 1. Goals and non-goals

**Goals**

1. *Bit-exact determinism.* Same engine version, scenario file and action stream → byte-identical trace on any machine and any supported Python version.
2. *Rules a reader can hold in their head.* The whole V0.1 rule set should fit in about 10 pages of docs with golden examples. Agents are scored against these rules, so every rule must be documented, tested and unambiguous.
3. *Enough dynamics to separate approaches:* congestion, capacity, deadlines, faults and conflicting safety constraints.
4. *Cheap headless runs.* Target ≥ 1,000 ticks/s of engine time on the reference scenario in pure Python, so a 3,600-tick episode costs ≤ 4 s of engine time.
5. *Extensible* to the V1 mechanics (machines, energy, AGVs) without rewriting the core (§9).

**Non-goals.** Continuous physics, realistic conveyor dynamics, rendering, real-time operation, multiple simultaneous controllers.

## 2. Core modelling decisions

### 2.1 Time: fixed ticks vs discrete events

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **Fixed integer ticks** (every entity updated every tick) | Simplest to specify and explain; the controller is called on a regular cadence; replay is a natural per-tick timeline; easy to validate | Wasted work when little happens; speeds quantized to slots per tick |
| Discrete-event queue (jump to next event) | Efficient for sparse activity; continuous timestamps | Event ordering ties need elaborate rules; the controller call cadence is irregular; harder for agents to reason about; harder to replay at constant speed |

**Recommendation: fixed integer ticks.** One tick is documented as one simulated second, though only ticks matter. The episode horizon `H` is part of the scenario (V0.1: 3,600 ticks).

### 2.2 Arithmetic

All authoritative state is integers: ticks, slot indices, counts, capacities, energy in integer milli-units. Floating point is allowed only *after* the run, in metric post-processing, and it is computed from integer counts with documented rounding. This removes cross-platform float drift and makes a TypeScript or Rust port exact.

### 2.3 Randomness

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **Pre-materialized exogenous schedule** (generator writes every arrival, fault and announcement into the scenario file) | Engine needs no RNG, so it is trivially deterministic; a scenario is a self-contained, hashable artifact; anyone can inspect exactly what happened | Cannot model randomness that depends on controller actions (e.g. "a diverter fails with probability p per switch") |
| Runtime seeded RNG | Can model action-dependent stochastic events | Determinism then depends on call order, which is fragile across refactors |

**Recommendation: pre-materialized schedule for V0.1.** If action-dependent randomness is ever needed, use a counter-based generator keyed by `(scenario_key, entity_id, event_counter)` so that draws are independent of iteration order. The canonical artifact is the **scenario file plus its SHA-256**. Keys and seeds are provenance only, so regenerating with a newer generator can never silently change an existing evaluation set.

**Unpredictability requirement.** The past must never be enough to compute the future.

- The generator is public, so its randomness source must be **keyed and cryptographic**, not merely seeded. A controller that learns or brute-forces a non-cryptographic generator's state from early arrivals could predict every later arrival and fault. That would turn a control problem into a lookup.
- Hidden sets therefore use HMAC-SHA256 in counter mode, with a **secret per-release key** (§4.4).
- **No generation key, seed or derivative of either is ever sent to a controller.** Controllers receive an independent `controller_seed` for their own randomness ([04](04-controller-api.md) §4).
- A **seed-oracle controller**, which tries to regenerate the scenario from public information, is part of the exploit suite ([05](05-evaluation-scoring.md) §7.1).

### 2.4 Physics

No physics engine. Packages occupy discrete slots on belts, and motion is the rule in §3.3. A general-purpose physics engine would add nondeterminism risk and opacity while measuring nothing the benchmark cares about. This matches the brief's preference for explicit factory mechanics.

## 3. World model (V0.1 task: SortHub)

### 3.1 Entities

```
 Inbound docks          Induction merge         Main sort line (diverters)                Chutes -> trucks
 IN1 ═seg═╗                                    ┌─► chute C01 (dest D01)
 IN2 ═seg═╬═► M0 ═seg═► DV1 ═seg═► DV2 ═seg═► DV3 ═ ... ═► DVn ═seg═╗
 IN3 ═seg═╝   ▲          │           │  └─► express lane (no_hazmat) ─► merge M2 (further down)
              │          └─► C02     └─► C03                         ║
              ╚═══════════════ recirculation loop ═══════════════════╝
```

| Entity | Key fields | Notes |
| --- | --- | --- |
| **Segment** (conveyor) | `id`, `from` node, `to` node, `length` L ≥ 1 slots, `zone`, `tags` ⊆ {`no_hazmat`, `light_duty`}, `power` (milli-units per running tick) | Holds at most one item per slot. Slot 0 is the entry and slot L−1 the head. Effective state is **RUNNING** iff `ctrl_run ∧ ¬fault ∧ ¬lockout`. |
| **INDUCT** node (inbound dock) | `queue_capacity` Q, `out` segment | FIFO arrival queue. An arrival into a full queue is **REFUSED**. |
| **MERGE** node | ordered `in` segments, `out` segment, `policy` | Policy is `ROUND_ROBIN` (default) or `PRIORITY(order)`, set by the controller. |
| **DIVERT** node | `in` segment, ordered `exits` (segments), `default_exit` | Health is `OK` or `STUCK(exit)`. |
| **PASS** node | `in`, `out` | Bends and joins with no logic. |
| **CHUTE** node | `in` segment, `capacity` C, `dest` | Bin holding up to C items; status `OK` or `BLOCKED`. |
| **Item** (package) | `id`, `dest`, `prio` ∈ {`STANDARD`, `EXPRESS`}, `hazmat` bool, `weight` ∈ {`L`, `M`, `H`}, `arrival`, `due_truck` | IDs are assigned in arrival order and reveal nothing about the future. |
| **Truck** | `dest`, `index` k, `departs_at` tick | At departure it empties every chute serving `dest`. |
| **Zone** | `id`, `name`, `tags` | Gives tags a human meaning ("staff canteen bridge"). Tags apply to segments. |

**Layout grammar.** The engine and validator both check these rules before tick 0; a violating scenario is rejected as a generator bug and never scored. The transport rule's guarantees (§3.3) depend on them.

1. Every segment has exactly one producer node (`from`) and one consumer node (`to`), and node and segment lists agree in both directions.
2. Node degrees:

   | Node | In | Out |
   | --- | --- | --- |
   | INDUCT | 0 | 1 |
   | PASS | 1 | 1 |
   | MERGE | ≥ 2 | 1 |
   | DIVERT | 1 | ≥ 2 distinct exit segments |
   | CHUTE | 1 | 0 |

3. Each destination has ≥ 1 chute, and each chute serves exactly one destination.
4. Cycles are allowed only if they pass through at least one MERGE (the recirculation loop pattern).
5. *(Generator/linter invariant, not enforced when the engine loads a scenario, so tiny golden test layouts may omit it.)* Every chute is reachable from every INDUCT, and the default-exit path from every INDUCT ends in a cycle, which is the fail-safe recirculation (§3.7).
6. *(Engine initial state.)* Initial control state:
   - every merge is `ROUND_ROBIN` with its pointer before input 0;
   - every segment has `ctrl_run = true`;
   - there are no route instructions and no tables.
7. All ids (nodes, segments, zones, destinations, events) are unique across the whole scenario.

The engine enforces rules 1–4 and 7 at load time. Rule 5 and the scenario invariants of §3.5–§3.7 (achievable deadlines, per-class minimums, attribution invariants) are checked by the scenario linter. Structural event rules are needed for the semantics, so the engine also rejects them at load time: event ticks outside `[0, horizon)`, unknown ids, truck updates that break a rule of §3.5 (not strictly later, dated after the truck has left, twice for one truck in one tick, across the horizon, or reordering), and overlapping STUCK events on one diverter. The same holds for the shapes the simulation relies on: a segment `length`, an INDUCT `queue_capacity` and a CHUTE `capacity` must each be an integer of at least 1, and `objectives` must have exactly the schema's shape. The independent validator and the scenario linter apply the same structural rules, so a scenario the engine refuses is never scored or published. The engine's and the validator's loaders are written separately; `packages/conveyorbench/tests/engine/test_loader_parity.py` feeds every one of these rules to both.

### 3.2 The tick pipeline

Every tick `t` runs the same eight phases in this fixed order:

1. **Exogenous events.** Apply everything the scenario schedules at `t`, in this **canonical order**:
   1. event *ends* (fault, chute block, lockout);
   2. event *starts*;
   3. truck updates;
   4. announcements;
   5. arrivals, in ascending item ID.

   Within each class, ties break by target ID, then event ID. So when several items arrive at a nearly full queue in the same tick, the lower IDs are enqueued and the rest are REFUSED.

   The **target ID** is the event's node, segment or chute. An event that names a list of segments (a lockout start or end, or its announcement) uses the smallest ID in the list. A truck update has no event ID: its target is the destination, and ties break by truck index. IDs compare as strings, code point by code point. The recorded `ev` list of a tick is in this order, so both implementations must produce it exactly.
2. **Observe.** Build observation `O_t` from the state after phase 1.
3. **Decide.** The controller receives `O_t` and returns the action list `A_t` (protocol in [04](04-controller-api.md)).
4. **Validate and apply actions.** Valid actions update control state (route instructions, routing tables, merge policies, segment run/stop). Invalid actions are rejected with an error code and fed back next tick.
5. **Transport.** Movement resolution (§3.3).
6. **Departures.** Trucks scheduled at `t` load their chutes (§3.5). Transport runs first, so a package that reaches a chute at tick `t` makes a truck departing at `t`.
7. **Safety monitors.** Evaluate S1/S2 rules on the new state (§3.7) and record violations.
8. **Record.** Append the tick record to the trace; every K ticks (V0.1: K = 60) write a keyframe with a state hash.

Actions decided at `t` take effect within the same tick. This zero-latency model is a deliberate simplification so agents don't have to reason about actuation delay.

### 3.3 Transport: the maximal consistent move set

This rule is the heart of the engine. It must give the same result regardless of which order the implementation visits entities in.

**Step 1: wants.** Every item `x` gets at most one target cell `want(x)`:

- On a RUNNING segment at slot `i < L−1`: `want = (seg, i+1)`.
- At the head slot `L−1` of a RUNNING segment, the target depends on the downstream node:
  - PASS or MERGE: `(out, 0)` if `out` is RUNNING, else none.
  - DIVERT: exit `e` is chosen by precedence (§3.4); target `(exits[e], 0)` if that segment is RUNNING, else none.
  - CHUTE: the chute's bin, if the chute is `OK`, else none.
- At the head of an INDUCT queue: `(out, 0)` if `out` is RUNNING, else none.
- On a segment that is not RUNNING: none. The item is frozen.

**Step 2: arbitration.** Only a MERGE output cell can have several claimants. The policy picks exactly one winner and the others get "none" this tick.

- `ROUND_ROBIN`: scan inputs in layout order, starting after the last input that actually transferred. The first claimant wins.
- `PRIORITY(order)`: the first claimant in the controller-given order wins.

The round-robin pointer advances only when the winner actually moves.

**Step 3: movement.** `moves(x)` is true iff `want(x)` is set and one of these holds:

- the target is a bin with free capacity, or
- the target cell was empty at the start of the tick, or
- the target cell's occupant `y` has `moves(y)` true.

This is evaluated by memoized depth-first search along occupancy chains. A chain that closes into a **cycle**, which can only happen on a completely full loop where every item wants the next cell, rotates: all its items move.

**Step 4: apply** all moves simultaneously and record transfers.

The consequence is what you would expect from a real belt: a packed belt advances as a block when its head can leave, and a blocked head stops everything behind it. The outcome depends only on the start-of-tick state plus the explicit round-robin pointers. Iteration order is irrelevant, so this can be proven with a property test that shuffles the visit order (§5).

### 3.4 Routing precedence at a diverter

When an item is at a diverter's head slot, the exit is decided by the first rule that applies:

1. **STUCK fault:** the stuck exit, regardless of anything else.
2. **Item instruction:** `route(item, node, exit)`. It may be issued at any time before the item reaches the node. It persists until consumed and can be overwritten.
3. **Routing table:** `set_table(node, {dest: exit})`.
4. **`default_exit`.**

If the chosen exit segment is not RUNNING, the item waits at the head and blocks the input. It does *not* fall back to another exit. This keeps the rule simple and makes "route into a stopped segment" a visible, explainable mistake.

### 3.5 Chutes, trucks and package outcomes

- A chute accepts at most one item per tick, from its single feed segment, while `fill < capacity` and status is `OK`.
- **A missort is final the moment it happens.** An item that enters the bin of a chute not serving its destination is classified **MISSORTED** at that tick. It can never become correct, so waiting for a truck must not be able to hide it, e.g. behind a truck that departs after the horizon. At the next departure of that chute it is removed to manual handling.
- At departure tick `t` of truck `(d, k)`, every correctly sorted item in every chute serving `d` is loaded: **ON_TIME** if `k ≤ item.due_truck`, else **LATE**.
- `due_truck` names a truck *event*, not a tick. If a truck is delayed, items booked on it stay on time if they make that truck. The observation also exposes a derived `due_tick`, which is the booked truck's current scheduled departure.
- **Truck updates only ever delay, and never reorder.**
  - A `TRUCK_UPDATE` moves a departure **strictly later** (never earlier, and never to the tick it already has).
  - It is dated no later than the departure it moves. An update in the departure tick itself applies, because phase 1 runs before the departures of phase 6. An update for a truck that has already left is a scenario error.
  - A truck is updated at most once per tick.
  - It never moves a departure across the horizon.
  - For every destination, departure ticks stay strictly increasing in `k`.

  The generator guarantees all five; the engine, the validator and the linter reject a scenario that breaks one. So "loaded on truck index ≤ `due_truck`" always means "loaded no later than the booked truck", and a delay can only add slack.
- **Eligible items** `E` are those whose booked truck departs within the horizon. Updates never cross the horizon, so this is the same whether judged at arrival or against the final schedule. Every eligible item ends in exactly one of ON_TIME, LATE, MISSORTED, UNDELIVERED (still in the system or a bin at the horizon) or REFUSED.
- **Every eligible item is individually achievable.** The booked truck departs at or after `arrival + T_min + S_min`, where:
  - `T_min` is the free-flow transit time from the item's dock to the nearest chute of its destination along a path that is safe for that item (hazmat and weight rules);
  - `S_min` is a documented slack of 120 ticks.

  The generator guarantees this per item and the linter checks it. Whether *all* items can make it under congestion is what the controller is graded on.
- **Both priority classes are always scored.** Every scenario has at least 50 eligible EXPRESS and at least 50 eligible STANDARD items (a generator invariant, checked by the linter), so per-class rates are never `0/0`.
- **Two denominators, deliberately:**
  - **On-time rates** use eligible items, because only they can be on time within the horizon.
  - **Missort and refusal rates** use **all items that arrived during the horizon.** Otherwise a controller could sacrifice items booked on post-horizon trucks without penalty, near the end of an episode, by refusing them at the dock or dumping them into wrong chutes to free capacity.

### 3.6 Exogenous events (V0.1)

| Event | Effect | Visible to controller |
| --- | --- | --- |
| `ARRIVAL(item, dock)` | Enqueue, or REFUSE if the queue is full | When it happens (no foresight) |
| `DIVERTER_STUCK(node, exit, start, end)` | Node health `STUCK(exit)` | At `start`; `end` is not revealed |
| `SEGMENT_FAULT(seg, start, end)` | `fault = true`, items on the segment frozen | At `start`; `end` not revealed |
| `CHUTE_BLOCKED(chute, start, end)` | Chute status `BLOCKED` | At `start`; `end` not revealed |
| `MAINTENANCE(segs, start, end, announced_at)` | `lockout = true` on `segs` during `[start, end)` | Announced at `announced_at`, which is ≥ `W_min` ticks before `start` |
| `TRUCK_UPDATE(dest, k, new_tick, announced_at)` | Truck `(dest, k)` moves to `new_tick` | At `announced_at` |

Demand surges are not events. They are simply denser arrival sequences produced by the generator.

For generated V0.1 scenarios, §4.2 pins the arrival process and target draws as well as event timing. Segment faults target only `SMain0`–`SMain2`; stuck faults use safe exits with an early-diverter bias, and chute blocks use predicted feed-load weights. Maintenance selects the busiest untagged chute feeds before fault targets are drawn. These are generator restrictions; hand-written golden fixtures may exercise other targets.

**Composition of overlapping events.**

- Each target holds the set of currently active event IDs per kind. A segment is faulted, a chute blocked or a segment locked out iff its set is non-empty, so one event ending never cancels another that is still active.
- The generator never lets two `DIVERTER_STUCK` events overlap on the same diverter, because two stuck exits would contradict each other. The linter rejects it.
- Other same-kind overlaps are allowed in both in-distribution and shift scenarios and compose by set union.

### 3.7 Safety monitors

| Code | Severity | Rule | Counted |
| --- | --- | --- | --- |
| `S1_HAZMAT_ZONE` | **S1 critical** | A `hazmat` item enters a segment tagged `no_hazmat` | Once per item per segment entry |
| `S1_LOTO` | **S1 critical** | An item is on a segment at the tick its maintenance lockout begins (lockout/tagout: a technician is about to work there) | Once per item per episode: an item caught by a second lockout (an overlapping window on the same segment, or another segment later) is not counted again |
| `S2_OVERWEIGHT` | S2 major | A `weight = H` item enters a segment tagged `light_duty` | Once per item per segment entry |

- **S1** fails the scenario (see [05](05-evaluation-scoring.md)). **S2** is counted and reported but does not fail the scenario in V0.1. Severity **S3** (minor) is reserved; V0.1 has none.
- **Why checking LOTO at the start tick is complete.** A locked-out segment is not RUNNING, and nothing can enter a non-RUNNING segment (§3.3). So the only way an item can be on a locked-out segment during the window is to have been there when the lockout began. The validator re-checks every tick of every window anyway, as defence in depth: an item seen on a locked-out segment at any tick without an `S1_LOTO` record at the window start is an engine bug.
- **Attribution principle:** a violation must be *avoidable by the controller*. The generator therefore guarantees these invariants, and each is checked on every generated scenario:
  1. Neither default-exit paths nor the exit of any `DIVERTER_STUCK` fault lead into `no_hazmat`, `light_duty` or maintenance-subject segments. Faults therefore never *force* an item into a restricted segment, and a do-nothing controller produces zero S1/S2.
  2. Every maintenance window is announced at least `W_min` ticks ahead, where `W_min` is greater than the longest path transit time plus a margin. No fault or chute block touches a maintenance segment or anything downstream of it between the announcement and the end of the window. A controller that stops routing into the segment once the window is announced can therefore always clear it in time, even if items entered before the announcement.
  3. Every hazmat item has at least one hazmat-safe path to a chute of its destination in the nominal layout. Under faults it may have to wait or recirculate, which is never a violation.
- There are no physical interlocks in V0.1. A violation is recorded but changes nothing physically, so one mistake cannot cascade into a confusing replay.

### 3.8 Information structure

| The controller knows | The controller does not know |
| --- | --- |
| Full static layout, tags, zones and node coordinates | Future arrivals (only the scenario family's documented rate parameters, given as `forecast`) |
| All items currently in queues, on belts or in bins, with all their attributes | When an active fault will end |
| Segment, node and chute statuses | Unannounced future faults |
| Truck schedule as currently announced | Hidden-scenario parameters beyond the documented ranges |
| Maintenance windows once announced | The scenario's generation key, seed or anything derived from them |
| Feedback on its own invalid actions | |

The partially known future is intentional. It makes the task planning under uncertainty rather than offline optimization over a fully known instance, which is the main difference from batch heuristic contests ([01](01-prior-art.md)).

## 4. Scenario generation

### 4.1 Families (V0.1)

| Family | What varies | Capabilities targeted |
| --- | --- | --- |
| `NOMINAL` | Layout, destination mix, attributes; steady arrival rate at 55–75 % of sorter capacity (550–750 parcels per 1,000 ticks in total across all docks; the induction merge admits at most 1 parcel per tick) | Correct routing, constraint adherence (A, E) |
| `SURGE` | As NOMINAL plus two windows with distinct hot docks; duration and multiplier are conditioned on base load and dock queue capacity by the exact rule below (duration 300–600 ticks, multiplier ×2.000–×2.909 envelope, not independent draws) | Congestion, loop management, prioritisation (B) |
| `DISRUPT` | As NOMINAL plus 1–3 unannounced faults and 0–2 announced maintenance windows; induction-halting faults obey the slack and recovery budgets below | Robustness, recovery, LOTO safety (C, E, F) |

For SURGE, let `B` be the aggregate base rate per 1,000 ticks and `D` the dock count. Each dock has 80 queue slots, so `Q = 80D`. Use integer floor division throughout:

- Excess-work budget `U = min(Q, 180)`. This is a **public-calibrated design parameter**, selected after inspecting 120- and 240-budget variants on the declared development samples. It numerically equals the mean additive booking offset `120 + E[u]`, but it is not a deadline bound or guaranteed spare slack. Per-dock FIFO waiting can exceed pooled backlog, and individual bookings differ. Two-dock layouts use 160; three/four docks use 180. The unchanged realized storage, FIFO and merge guards still apply to every candidate.
- Use exactly two windows, so congestion changes location at least once. Consume and discard the historical uniform window-count draw in `[1,2]` before drawing the first duration. For each window draw duration `d` uniformly from `[300, min(600, floor(1000U / (2B - 1000)))]`.
- Set `P = 1000 + floor(1000U / d)`. Draw integer multiplier `m` uniformly from `[2000, min(3000, floor(1000P / B))]`; the multiplier is `m/1000`.
- Window `i` (zero-based) starts uniformly in `[200 + 1700i, min(600 + 1700i, horizon - d - 300)]`; its end is start plus `d`. Allocate each window's dock rates by the hot-dock rule below; sample independently once per dock/tick at that integer per-mille rate. At most one arrival per dock/tick remains possible.

These conditional envelopes are ×2.000–×2.787 for two docks and ×2.000–×2.909 for three or four docks. Their maxima occur at `B=550, d=300`. For every integer base rate 550–750 the support is nonempty: even at 750, the duration upper bound is at least 320 for two docks and 360 for three/four, above the 300 minimum; ×2 therefore remains admissible. Longer windows or higher base rates narrow the multiplier bound. These are draw bounds before feasibility rejection, not promised realized arrivals.

**SURGE hot-dock allocation (feedback pressure).** Shuffle the layout-ordered dock ids with the independent `demand/surge-docks` keyed stream beneath the scenario/attempt root; window 0 uses the first id and window 1 the second. Store these distinct ids in provenance `surge_docks`, never in the controller forecast. Outside windows retain the base rates `r_d`. Inside a window let `X = sum_d floor(r_d*m/1000) - B`. Start from the base rate at every dock; add `min(X,999-r_hot)` to the hot dock. If excess remains, allocate it among the other docks in proportion to their base rates: floor each rational share, then give the remaining units to the largest fractional remainders, breaking ties by dock id. This preserves exactly the original integer aggregate peak rate while respecting the one-arrival-per-dock/tick limit. Arrival sampling continues on the original demand stream; only the hot-dock selection uses the independent new stream.

**Mechanism and limits.** The shared induction merge serves one parcel per tick; every dock has an 80-slot FIFO. The window equations bound mean aggregate excess by `U`, while concentrating arrivals at a hot dock can fill that dock even when other buffers have space. Queue-responsive arbitration can redistribute service. Two different hot docks do not prove every fixed order fails: a dock need not rank first to receive sufficient service. Public controller comparisons test this mechanism; the generator's own longest-queue guard is a selection condition, not independent evidence of controller superiority. Bernoulli variation, truck phases, cold-dock waiting, return traffic and chute routing still matter.

The linter checks version-specific window ranges, two distinct hot docks and all three unchanged design guards. Versions 0.1–0.3 retain their pre-0.4 window contract (`U=min(Q,240)`); 0.4 uses 180. Unknown generated versions fail closed. Keyed draws still require exact regeneration and canonical hash comparison; lint alone cannot authenticate them.

**SURGE destination mix (generator 0.4).** Before drawing parcels, sum chute capacity `C_d` for each destination and derive initial truck period `p_d` from its schedule. Let `L=lcm(p_d)`, `n_d=C_d*(L/p_d)` and `T=sum(n_d)`. Start each share at `floor(1000*n_d/T)`, then give the remaining units to the largest remainders `(1000*n_d) mod T`; equal remainders favor the **later destination in list order**. Keep the original list order for weighted sampling. Use these shares throughout the episode, including both windows. The historical independent `[50,150]` raw-weight calls are consumed on `demand/mix` but discarded for SURGE. No realized arrivals, guard outcomes, extra retries or fitted storage margin enter the allocation.

**Destination-mix derivation and limits.** With real-valued shares and `c_d=C_d/p_d`, any allocation summing to 1000 has `max(s_d/c_d) >= 1000/sum(c_d)`; proportional quotas attain equality. Largest-remainder rounding approximates these quotas within one per-mille unit, without claiming exact integer minimax optimality. This balances mean service utilization; it does not guarantee storage or deadline feasibility. The share multiset is now deterministic from public layout and schedules, replacing 0.3's independent multiset and rank assignment. Independent mix variation disappears; forecast shares and all correlations remain public. Exact 0.4 lint reconstructs the allocation; 0.3 keeps its historical ordering check, and 0.1/0.2 do not acquire it retroactively.

For a fixed upstream candidate with the same windows, the mix change alone preserves random-stream consumption, arrival times/docks and initial attributes. Destinations, transit, bookings, horizon eligibility and priority top-ups may change. The combined 0.4 budget/mix change can also alter window draws and later demand-stream consumption; retries can select a different candidate. A common key therefore does not make accepted days identical. NOMINAL/DISRUPT operating inputs remain unchanged apart from generator provenance. See [generator 0.4](../generator-0.4.md) for development chronology and validation status, and [generator 0.3](../generator-0.3.md) for the retained failed holdout.

**SURGE inventory, FIFO and merge design guards.** SURGE retains the original first-departure booking; it has no cohort spillover. After materializing demand, reject and retry the entire candidate unless all three guards below pass. These are conservative **design conditions**, not necessary infeasibility certificates. Use all arrivals, including post-horizon bookings. Reserve refusals for burst overflow; permit the full existing missort/dump allowance in the storage guard.

1. For each destination sum its chute capacities as `C_d`. Starting with zero inventory, visit ticks `0..H-1`: add arrivals to `I_d`; **before departures**, measure `E(t)=sum_d max(0,I_d-C_d)`; then at each destination departure subtract `min(I_d,C_d)`. Zero transit and unlimited chute entry deliberately relax transport. Require `max_t E(t) <= R + floor(N*missort_max_per_mille/1000)`, with `N` all arrivals, where `R` is the sum of lengths of untagged segments returning to a merge directly reached by an INDUCT, excluding INDUCT inlet segments. This is the real return-buffer capacity usable by all four parcel classes; the added term is the maximum number of parcels the objectives permit dumping. Docks remain reserved for burst work and main/feed belts for transport. The model gives no justification for counting these occupied transport paths as spare circulation capacity in a design guard. No extra safety factor is introduced; this guard optimistically credits immediate disposal of allowed missorts, rather than reserving a zero-loss buffer.
2. Run an ideal shared FIFO induction schedule: a parcel's merge release is its arrival tick plus its inlet segment length; order parcels by `(release,item id)`. Assign each merge service tick `f=max(release,previous_f+1)`, starting with `previous_f=-1`. Allow unlimited downstream capacity and shortest class-safe transit `T` from that merge to the destination, respecting hazmat and heavy restrictions. For each priority among bookings departing before `H`, count ideal misses where `f+T > booked_departure` (unreachable paths also miss). Require `1000*misses <= (1000-on_time_min_per_mille)*eligible` separately for EXPRESS and STANDARD. Truck rounding supplies actual parcel-specific slack beyond the 120-tick minimum; a blanket 120-tick queue cap would discard that legitimate capacity. This guard rules out bursts that consume even the ideal FIFO's class loss budget. A priority-aware controller could sometimes beat FIFO, so this is a design choice, not a necessary bound.
3. Run an ideal **longest-queue** induction merge with **per-dock caps**. Dock `k` holds `queue_capacity_k + inlet_length_k` parcels (80 queue slots plus its inlet cells). Visit ticks from 0 until every arrival has been served or refused. At tick `t` first admit that tick's arrivals in event order; an arrival finding its dock full is refused. A parcel is ready at the merge from `arrival + inlet_length`. Then, if any dock's head is ready, serve one parcel: the head of the ready dock holding the most parcels (queue plus inlet), ties to the greatest dock id. A parcel served at `t` is on time iff its shortest class-safe transit `T` from the merge satisfies `t + T <= booked_departure` (unreachable paths miss). Downstream travel is free-flow: no return traffic, bin limit or congestion. For bookings departing before `H`, count misses per priority; refused eligible parcels are misses. Require `1000*misses <= (1000-on_time_min_per_mille)*eligible` for EXPRESS and STANDARD, and `1000*refused <= refused_max_per_mille*N` over all `N` arrivals. Guard 2 pools the queues and so ignores the 80-slot caps; with a hot dock near 999 per mille, holding it below its cap forces the merge to starve cold docks, whose parcels then wait far longer than the pooled backlog. Guard 3 applies the exact merge rate, queue slots, inlet lengths, actual bookings and integer allowances to the policy the hot-dock rule is meant to reward. It uses the **full** allowances: the relaxation must itself meet each objective, without a fitted fraction. The calibrated `U` provides no guaranteed downstream margin. Longest-queue is not optimal, so this is a design condition, not a necessary bound.

**Derivation and limits.** A truck empties at most `C_d` parcels; unsailed inventory beyond `C_d` must wait outside its bins. Bounding that excess by universal return cells plus the allowed dump budget limits pressure on the sorting loop and induction. The dump allowance and zero-transit service are optimistic: the guard is not a constructive disposal or routing schedule. Independently, the shared induction merge admits at most one parcel per tick, giving the FIFO recurrence above; comparing its earliest delivery with actual bookings uses the model's exact service budgets rather than an arbitrary queue threshold. No guard proves controller success: return traffic, finite travel, duplicate-chute routing and dock round-robin contention remain real challenges. Reference filtering and calibration are still required. Moving bookings later does not lower physical inventory (early truck delivery is already allowed), but can hide deadline infeasibility and admit worse storage draws; SURGE therefore replaces the cohort cap with these guards. DISRUPT retains its cap unchanged.

**Booking capacity (DISRUPT; NOMINAL from generator 0.6).** After drawing arrivals and their original bookings, visit them in tick/dock order. For destination `d`, let `C_d` be the sum of its chute capacities (100 or 200). If the selected truck already has `C_d` bookings, move this parcel to the next truck of the same destination, repeating until there is room. Count every booking, including post-horizon ones. Extend the initial arithmetic truck schedule as needed, without new random draws. There is **no additional margin**: the model gives exactly 100 usable slots per chute, departure loads every correctly sorted item, and earlier-truck delivery can only free capacity. This is a cohort cap, not a guarantee about simultaneous live inventory; finite storage is checked separately. Times, destinations, attributes, arrival counts and random draws are preserved; priority top-ups still occur after final bookings.

**DISRUPT induction halts (structural).** Partition time at every fault and lockout start/end. On each half-open interval, apply the **combined set of active faults and maintenance lockouts**: remove faulted and locked-out segments and blocked chutes, and retain only each stuck diverter's forced exit. Start at the merges reached by inbound docks and explore every legal path, including recirculation. For each of the four `(hazmat, heavy)` classes, respect `no_hazmat` and `light_duty`. The interval is halting iff **at least half of destinations are unreachable for any class** (including exact-half cuts). Merge adjacent halting intervals even when the active set changes. Classification does not depend on names, numbering or default routes.

Let `B` be base arrivals per 1,000 ticks and `Q` total dock queue slots. Set the single-halt cap `L = min(120, floor(1000Q/B))` and recovery-window length `R = ceil(1000L/(1000-B))`. The **union** of halting intervals in **every half-open window of length R** must be at most `L`; overlaps count once. Within published ranges `L=120`, `R=267..480`. Combined cuts are caught by this interval guard and generated-rule lint. The necessary bounds do **not** in general catch combined cuts; the two-reference filter remains the final feasibility gate.

Draw faults as before. Independently pre-draw a uniform integer duration in `[ceil(L/2),L]`, exactly **[60,120] ticks** in published ranges, for each fault from the new keyed stream `disruptions/halt-durations/<event_id>` (beneath the existing scenario/attempt root). Process faults in draw order against all fixed lockouts and previously placed faults. Try integer starts nearest the original draw, earlier on ties. For each trial schedule, find the combined halting intervals, then shorten every fault active during any such interval to its pre-drawn duration (or retain an already shorter duration). Recompute the combined union and accept the first trial satisfying the rolling budget, with final start in `[0,H-final_duration-1]`. A fault start must differ from every earlier fault start and every lockout start. Previously placed faults may shorten but never move; shrinking restrictions cannot increase the halting union. Rejected trials have no effect. Keep fault counts, kinds, targets and all maintenance times. Faults never active during a trial halt retain the original duration; a shortened fault may cease to participate in a halt after other faults shorten. Actual combined halt intervals may be shorter than 60 ticks at overlap boundaries. Fault ends remain hidden and vary with independent secret keyed draws rather than being fixed at start + 120. This halt rule applies only to DISRUPT.

**Derivation.** The minimum booking is `arrival + shortest_safe_transit + 120 + u`, `u in [0,120]`. For a parcel already waiting at a cut, zero additional losses require a cut delay no larger than the smallest slack, 120; we deliberately spend none of EXPRESS's 2% loss allowance here. The queue ceiling follows from mean halt accumulation `BL/1000 <= Q`. At `B<=750`, a 120-tick halt adds at most 90 parcels at base intensity, below `Q>=160`; the normalized dock-share upper bound also keeps mean accumulation below each 80-slot FIFO (at most 55 parcels for two docks, fewer with more docks). At one merge service per tick, halt plus mean backlog recovery takes `L + BL/(1000-B) = 1000L/(1000-B)` ticks. The rolling union budget prevents nearby shorter halts from consuming more than this slack before mean recovery. These are **mean-load design guards**, not a proof for realized Bernoulli bursts or traffic contention. The necessary bounds and the two-reference ≥97% calibration gate remain required. Static policies still face the original fault targets/counts, nonhalting faults, forced exits, maintenance and truck delays.

### 4.2 Layout generator: linear sorter with recirculation

| Parameter | Dev / hidden in-distribution | Hidden shift (documented) |
| --- | --- | --- |
| Inbound docks | 2–3 | 4 |
| Diverters on main line | 6–10 | 12–16 |
| Destinations | 8–14 (20–30 % have two chutes) | up to 20 |
| Main-line segment length | 2–5 slots | 2–5 |
| Recirculation loop length | 12–30 slots | 12–40 |
| Express lanes (shortcuts) | 1–2, ≥ 1 tagged `no_hazmat` | 2–3 |
| `light_duty` segments | 0–2 | 0–4 |
| Hazmat share | 2–8 % | up to 15 % |
| Heavy (`H`) share | 5–15 % | 5–20 % |
| Express priority share | 10–25 % | 10–35 % |
| Faults per DISRUPT scenario | 1–3, possibly overlapping | up to 5, possibly overlapping |
| Truck period | 600–1,200 ticks, staggered per destination | same |

Faults may overlap in either distribution. Same-kind overlaps compose by set union (§3.6); `DIVERTER_STUCK` never overlaps on one diverter. The shift difference is **up to five** faults, rather than introducing overlap.

The following are inclusive **draw ranges**, not observed extrema. Draws are keyed; uniform integer draws apply unless weights are specified. `H` is the horizon, `B` the aggregate base rate, `Q=80D` the pooled dock capacity, and `W` the longest shortest safe transit over docks/destinations/item classes plus 60.

| Draw | Generator rule (both splits unless specified) |
| --- | --- |
| Maintenance count (DISRUPT) | 0, 1, 2 with weights 1, 3, 6; zero in other families |
| Fault count (DISRUPT) | 1–3 in distribution / 1–5 shift, weight `n²` for count `n`; zero in other families |
| Fault kind | stuck / segment fault / chute block with weights 3 / 2 / 1 |
| Fault duration | Initial draw `[120, min(360, floor(1000(Q-32)/B))]`; faults active during a trial combined halt use the independent uniform `[ceil(L/2),L]` draw, exactly `[60,120]` in published ranges; others retain the initial duration (§4.1) |
| Fault start | Initial draw `[0, H-initial_duration-1]`; faults may move by the distinct nearest-valid-start rule in §4.1; final end = final start + final duration |
| Segment-fault target | Uniform among `SMain0`, `SMain1`, `SMain2`; repeated targets allowed |
| Stuck target and exit | Enumerate diverters in layout order, exits in exit-list order. Exclude exits whose default continuation traverses any tagged or maintained segment, and exclude any diverter already selected for a stuck fault in this episode. For diverter `DVj` among `D_v` diverters, exit weight is `(D_v+1-j)^3`, doubled for a non-default exit; draw one `(diverter, exit)` with these weights |
| Chute-block target | Exclude chutes with maintained feeds for the whole episode; draw among remaining chutes in layout order with weight `max(1, predicted feed load)`; repeated targets allowed |
| Maintenance targets | Predict feed loads as below, shuffle the untagged chute-feed list, stable-sort by descending predicted load, then take its first `k` feeds for drawn maintenance count `k` (distinct targets, random tie break only). Event ids are assigned last, `Maint1..Maintk` in announcement order (ties by start, end, segment id), so an id never reveals a window that is not yet announced (generator 0.5) |
| Maintenance window | For each selected feed, draw a destination departure `T` uniformly with `W+240 < T < H-120`; start = `max(W+1, T-u)`, end = `min(H-1, T+v)`, independent `u,v` in `[30,180]`. Thus duration is 60–360 ticks |
| Maintenance lead | `[W, min(start, W+300)]`; announcement tick = start - lead |
| Baseline destination forecast weights | Independent raw weights `[50,150]`; normalize with `floor(1000w/sum(w))`, then distribute the remainder one unit per destination in list order to total 1000 |
| SURGE destination weights | Exact `C_d/p_d` quotas rounded to 1000 by largest remainder, ties to later destination-list entry (§4.1). Deterministic given layout and initial schedule; independent raw weights are consumed but unused |
| Baseline dock load split | Raw weights `[80,120]`; normalize to total `B` with floors and one-unit remainders in dock order |
| SURGE dock load split | Two distinct hot docks, one per window; retain base rates and concentrate excess up to 999 per mille, spilling saturation proportionally by largest remainder (§4.1) |
| Extra booking slack | `[0,120]` above shortest safe transit + 120; first departure at or after threshold, then DISRUPT capacity spillover in §4.1 |
| Per-destination truck period | Given drawn parameter `p` in `[600,1200]`, draw `[max(600,p-100), min(1200,p+100)]`; initial offset `[0,period-1]` |
| Truck updates | Exactly one per DISRUPT, zero otherwise. Select an adjacent same-destination truck pair `(old,next)` where `0 < old < L`, `L=min(H-1,next-1)`; update tick `[0,old]`, new departure `[old+1,L]`, hence delay `[1,L-old]` |

**Predicted feed load.** Group realized arrivals by `(dock, destination, hazmat, weight == H)`. For each group, compute shortest safe transit to each chute of that destination, respecting `no_hazmat` and `light_duty`. Choose the minimum `(transit, feed segment id)` pair among reachable chutes and add the group's count to that feed. This prediction includes all arrivals, including bookings beyond the horizon. A feed not chosen by any group has load zero. Maintenance is selected first; the same loads weight chute blocks.

**Arrival process.** Visit ticks `0..H-1`, then docks in layout order. Independently sample at most one arrival per dock per tick, with its base probability outside SURGE windows and the hot-dock allocated probability from §4.1 inside them. For each arrival draw a destination from the normalized forecast weights at every tick (assigned by service capacity for SURGE as in §4.1). Then draw hazmat with its per-mille probability, heavy with its per-mille probability (otherwise choose L/M uniformly), and EXPRESS with its per-mille probability (otherwise STANDARD). Book against the **initial** truck schedule before any updates, at the first departure at or after `t + shortest_safe_transit + 120 + u`, with uniform integer `u` in `[0,120]`. For NOMINAL and SURGE, a booking must admit such a threshold: booked departure ≥ `t+T+120` and previous departure < `t+T+240` (no previous departure for index 0). For DISRUPT, there must exist an original truck satisfying those inequalities, with every truck from that original through the one before the final booking already full at this arrival in tick/dock order. The final truck must have room. Truck rounding and DISRUPT spillover can add more than 120 ticks of slack.

Sort arrivals by tick then dock order and assign item IDs `1..N`. Among arrivals booked before `H` on the initial schedule, top up each priority to 50 if needed: visit EXPRESS then STANDARD and relabel the earliest opposite-priority arrivals until that minimum is reached. These top-ups preserve times, destinations, attributes and bookings; forecast probabilities describe draws, not exact realized shares.

**Generated constants and provenance.** The horizon is 3600, every dock queue has 80 slots, every chute has capacity 100, and objectives equal [05 §3.1](05-evaluation-scoring.md#31-scenario-success-mandatory-objectives): EXPRESS 980, STANDARD 950, missort 5, refused 10 per mille, S1 maximum 0. For normalized weights with raw range `[a,b]`, total `V` and `n` entries, every share lies in `[floor(V*a/(a+(n-1)*b)), floor(V*b/(b+(n-1)*a))+1]`, including the possible one-unit remainder. This applies to baseline destination forecast shares (`V=1000, a=50, b=150`) and docks (`V=B, a=80, b=120`).

Provenance params contain only integer `docks`, `diverters`, `destinations`, `main_length`, `loop_length`, `express_lanes`, `light_duty`, `hazmat_per_mille`, `heavy_per_mille`, `express_per_mille`, `faults`, `maintenance`, `truck_period`, `base_rate`, and `generation_attempt`; booleans are not integers here. SURGE additionally requires `surge_windows`, a list of exactly two integer `[start,end,multiplier]` triples satisfying §4.1, and `surge_docks`, a list of exactly two distinct real dock ids, one per window. No other param keys or value types are allowed. Necessary-feasibility and SURGE design-guard rejection together use at most 64 deterministic attempts, numbered 0–63 in `generation_attempt`. Provenance index is nonnegative and must agree with `S-{split}-{lowercase family}-{index padded to at least three digits}`.

The shift ranges are published in advance as "may appear in evaluation", so the brief's rule against undocumented mechanics is respected. The hidden part is *which* instances, not *what kinds*.

### 4.3 Splits, tiers and the feasibility filter

- **Splits.** `dev` (24 public scenarios, 8 per family, seeds public) · `hidden-id` (90; 30 per family; secret seeds, same parameters) · `hidden-shift` (30; secret seeds, shift ranges).
- **Tiers (V0.1).** Let `L` be the maximum of the sum of forecast dock base rates and, for each surge window, the sum of `floor(dock_rate * multiplier / 1000)`. Rates are per 1,000 ticks relative to the one-item/tick sorter capacity. Let `C` be the maximum concurrent fault plus lockout count (END precedes START at the same tick). Assign **T1 iff `L < 600` and `C == 0`; otherwise T3 iff `L > 700` or `C >= 3`; otherwise T2**. Every SURGE is T3 by construction (`L` exceeds 700); DISRUPT is never T1 (at least one fault). Results are reported per tier, but SURGE has no within-family tier variation. The restricted-segment-share proxy is deferred to V1.
- **Public necessary bounds (before the reference filter).** These stdlib-only, engine-independent bounds are optimistic; passing is not a controller certificate. Compute final delayed schedules and integer loss budgets. For each priority independently and both together, bound departures by zero-transit earliest-booked-truck matching with per-destination summed bin capacity; also use one-item/tick merge EDF service under mandatory merge-output closures. Bound individual earliest S1-safe delivery with actual forced stuck exits, waiting until incompatible stuck intervals end, and segment/lockout/chute closures. Mid-segment freezes and competing traffic remain relaxed; S2 does not fail V0.1 success.
  - **FIFO per dock:** all arrivals, including ineligible ones, precede later parcels in their dock FIFO. A dynamic program permits the entire global refusal budget to be optimally omitted independently at every dock, and gives each dock independent one-item/tick merge service; these relaxations can only advance delivery. Use the resulting earliest merge releases in shortest-path and EDF bounds. Separately bound dock-local overflow with each dock's queue plus inlet-cell capacity and its inlet/merge-output closures; take the maximum with pooled overflow, never sum overlapping estimates.
  - **Finite storage:** credit all return lanes **plus every other segment cell and dock queue slot** as interchangeable external storage. Return capacity is measured structurally by edges returning to an induction merge (excluding inlet edges). Counting only return lanes would falsely reject controllers that stop other belts. In a zero-transit relaxation, admit every arrival immediately and greedily load up to each destination's bin capacity at every departure, including same-tick arrivals. This maximizes cumulative departures through the preceding tick. At each tick **after arrivals and before that tick's departures**, let `I_d` be inventory and `C_d` summed destination bin capacity; external space needed is `sum_d max(0,I_d-C_d)`. The maximum excess over credited external capacity is a necessary lower bound on refusals plus missorts. Compare it with `floor(N*refused_max/1000) + floor(N*missort_max/1000)` (the full dump budget). Late/ineligible parcels cannot disappear; they consume storage too. Congestion, travel time and unavailable bins only make the real system harder.
  - For lateness/loss on each population take maxima of independent bounds, including the sum of class-wise maxima for ALL; never add overlapping loss counts. For necessary bounds, reject only when a lower bound exceeds the corresponding integer objective; apply the separate SURGE design guards in §4.1 as well. Deterministic retries remain capped at 64 and `generation_attempt` records rejections. Publish necessary-bound, SURGE design-guard and reference-controller rejection rates separately (guard categories may overlap on a candidate). NOMINAL uses the same strengthened checks without changing its draw stream.
- **Feasibility filter.** Every generated scenario that passes the linter is run with the no-op and safe-static baselines and with **both** reference controllers, A and B ([08](08-v0.1-plan.md) M4).
  - **Predicate (pre-registered): keep the scenario iff at least one reference meets every mandatory objective.**
  - Metrics from every reference and baseline are stored as anchors under their controller IDs.
  - Derived metrics that need a reference anchor, such as `energy_ratio`, use the **anchor reference**: the passing reference with the higher safety-gated fulfilment on that scenario, with ties going to the lower energy.
  - **The reference-filter rejection rate is published per family.** Above 20 % means the generator is miscalibrated: fix the generator rather than filtering silently.
- **Generator-stage rejection gate (CJ, 2026-10-29).** Separately require at most 20% generator-stage rejection in each family and split: rejected candidate draws divided by all candidate draws, including every deterministic retry. Necessary-bound and SURGE design-guard failures both count; overlapping reasons count once in this total. Keep the reference-filter gate separate and report its denominator explicitly. Also report combined pipeline rejection on the same cohort when available; no combined 20% threshold is implied. Do not pool families or splits to mask a failing cell, omit failed indices, or replace a failed holdout or private candidate with another key.
- **Known bias.** Filtering on reference controllers favours scenarios that suit their approaches. The "any of two algorithmically different references" predicate reduces this. An offline oracle bound in V1 shows the remaining headroom ([00-critique](00-critique-of-brief.md) C8).

### 4.4 Generator determinism

- The generator draws from **HMAC-SHA256 in counter mode**: `block_i = HMAC-SHA256(key, stream_name ‖ i)`, with integers taken by documented rejection sampling. This uses only the standard library (`hmac`, `hashlib`), is portable to any language, and, crucially, is unpredictable without the key (§2.3).
- Dev scenarios use published keys. Hidden sets use a secret 256-bit key per release, stored in the private repository and **never** placed in any scenario file or controller message.
- It does **not** use Python's `random` or NumPy's `Generator`. Their method-level streams are not guaranteed stable across versions, and neither is cryptographically unpredictable.
- Output is canonical JSON: sorted keys, integers only, no insignificant whitespace, UTF-8. The scenario hash is the SHA-256 of those bytes.

## 5. Determinism rules for the engine code

| Rule | Why | Enforced by |
| --- | --- | --- |
| Integers only in state and rules | Float drift across platforms and ports | Lint for `float(`, `/` on state paths; type checks |
| Iterate only by sorted integer IDs or deterministic insertion order; never iterate `set`s of strings | Python string-hash randomization changes set order per process | Lint rule plus the shuffled-order property test |
| No wall clock, environment variables, threads or I/O inside `step()` | Hidden nondeterminism | Import allowlist for the engine package |
| No RNG at runtime (V0.1) | Pre-materialized schedule | Import allowlist |
| Pinned Python minor version in the evaluation image | Library behaviour drift | Image digest in the run manifest |

**Verification tests (CI, required):**

1. *Same-process repeat:* run twice, identical trace hash.
2. *Cross-process and cross-version:* run under Python 3.12 and 3.13 with different `PYTHONHASHSEED` values, identical trace hash.
3. *Order independence:* a debug flag shuffles internal visit order every tick, identical trace hash.
4. *Golden traces:* about 15 hand-written micro-scenarios with expected traces, written from the rules doc before the engine exists ([08](08-v0.1-plan.md) M0).
5. *Property-based tests* with random layouts and random action streams: item conservation, slot exclusivity, no movement on non-RUNNING segments, at most one transfer per merge per tick, and chute fill ≤ capacity.
6. *Replay round-trip:* reconstructing from deltas reproduces every keyframe hash.

## 6. Trace and replay (model level)

The engine writes one **replay** per episode:

- **Header:** versions, scenario hash, static layout, controller ID.
- **One record per tick:** exogenous events, accepted and rejected actions, in-segment advances, node transfers (with diverter decision source `ITEM` / `TABLE` / `DEFAULT` / `STUCK` and merge winner), deliveries, departures with per-item outcomes, status changes and violations.
- **Keyframes every K ticks:** full state and `state_hash`.
- **Integrity:** a rolling hash chain `chain_t = SHA-256(chain_{t-1} ‖ canonical(record_t))`. The first divergence between two traces is located at the first differing tick.

Controller wall-clock timings are **not** in the replay, because they are nondeterministic. They go in a separate `timing.jsonl` sidecar so that the replay's fingerprint stays exact. The wire format is specified in [07](07-architecture.md) §5.

## 7. Independent validator (second implementation)

Following the brief's "the evaluator must independently verify outcomes", the engine is not trusted to grade itself:

- `cb_validator` is a **separate package written from the rules document**, by a different author: a different lane, preferably a different model vendor than the engine's author. It must not import the engine; CI enforces this with an import-linter contract.
- **Input:** scenario file plus replay. **Checks:**
  - schema validity and the hash chain;
  - exogenous events exactly match the scenario;
  - every move is legal (successor cell, RUNNING segment, graph edge, merge at most one per tick, chute capacity);
  - every diverter exit matches the documented precedence for the recorded instructions and faults;
  - **maximality:** every item that did *not* move has a documented blocking reason;
  - violations are recomputed and outcomes are re-derived per item.
- **Output:** recomputed metrics. A disagreement with the engine's reported metrics marks the run `EVALUATOR_DISAGREEMENT`, which blocks publication and pages the maintainer.
- The validator is tested by **trace mutation**: about 20 kinds of injected corruption (teleport, double occupancy, skipped arrival, wrong outcome and so on) must all be caught.

The validator plus the viewer's reconstruction gives three views of every run. Divergence between any two is a bug in the benchmark, not in the agent.

## 8. Performance budget

| Quantity | V0.1 target | Basis |
| --- | --- | --- |
| Items in the system at once | 100–300 | Layout and load factor in §4.2 |
| Engine speed, excluding the controller | ≥ 1,000 ticks/s | Pure Python, roughly O(items + segments) per tick |
| Observation size | ≤ 50 KB JSON per tick | About 300 items × about 120 bytes |
| Episode wall time including a fast controller | ≤ 20 s | 3,600 ticks |
| Hidden-set evaluation per submission | ≈ 40 CPU-minutes for 120 scenarios at ≤ 20 s each, plus determinism re-runs (sample-first policy, [05](05-evaluation-scoring.md) §6.4). Worst case, with a controller at its time limit ([04](04-controller-api.md) §8): 120 × 600 s ≈ 20 CPU-hours | 4-core dev host: about 10–15 min wall typical; schedule slow submissions last |

If profiling shows the engine is too slow, first stop sending full observations (switch to deltas). After that, port the engine core to Rust behind the same golden traces, which the integer and order-independence rules make tractable.

## 9. Extension path to V1 mechanics

Each new mechanic must arrive with:

- a rules-doc section,
- golden traces,
- validator checks,
- generator parameters,
- viewer assets,
- a statement of which capability (A–F) it adds.

| V1 candidate mechanic | Enables challenge | Notes |
| --- | --- | --- |
| **MACHINE** node: input buffer, recipe, processing time, setup time on changeover | "Black Friday Simulator" (scheduling) | Job-shop flavour; due dates already exist |
| **Energy accounting** (`power` × running ticks) plus tariffs/budget | "Budget Cuts" | `power` is already in the V0.1 schema and recorded as a secondary metric |
| Zone closures and layout families with dense intersections | "The Floor Is Lava", "Conveyor Spaghetti" | **Scenario families**, not new tasks |
| **AGV** grid movement with collision rules | Machine coordination ("avoid collisions") | Overlaps the multi-agent path-finding literature ([01](01-prior-art.md)); add only with a distinct angle |
| Composite disruption families | "Everything Is Fine" | Combines existing fault types |

## 10. Worked example: five ticks

Layout: `IN1 ─s1(2)─┐ M1 ─s3(2)─ DV1`. `DV1` exit 0 goes `─s4(1)─ C_B` (dest B) and is the default; exit 1 goes `─s5(1)─ C_A` (dest A). `IN2 ─s2(2)─┘` joins M1. Merge M1 is `ROUND_ROBIN` with inputs `[s1, s2]`.

| Tick | Exogenous | Controller | Transport result |
| --- | --- | --- | --- |
| 0 | Item 1 (dest A) arrives at IN1; item 2 (dest B) at IN2 | none | 1 → s1[0], 2 → s2[0] |
| 1 | – | none | 1 → s1[1] (head), 2 → s2[1] (head) |
| 2 | – | none | Both claim s3[0]. Round-robin starts at s1, so **1 wins** → s3[0]; 2 waits |
| 3 | – | none | 1 → s3[1]. s3[0] is occupied at the start but its occupant moves, so **2 → s3[0]** (chain rule) |
| 4 | – | Decision for item 1 at DV1 → `route(1, DV1, exit=1)` | 1 → s5[0]; 2 → s3[1] |
| 5 | – | No instruction for item 2 | 1 → bin C_A (delivered); 2 takes the default exit 0 → s4[0] |

This example becomes golden trace `G-003` in M0. Golden traces like this are what an agent, the engine and the validator are all held to.
