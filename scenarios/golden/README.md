# Golden micro-scenarios

Hand-derived ground truth for the SortHub rules (`docs/spec/03-simulation-model.md`). Both the engine and the
independent validator are tested against these files; they were written from the spec and the schema only,
before any engine code existed. [`DERIVATIONS.md`](DERIVATIONS.md) holds the per-tick derivation of every checkpoint, the
ambiguity decisions and the known gaps.

## Files

- `G-0NN-<slug>.json`: a schema-valid `Scenario` (`provenance.split = "golden"`), tiny layout, short horizon.
- `G-0NN-<slug>.expect.json`: `{"scenario", "rules", "description", "script", "checkpoints"}`.
  - `script`: `{"<tick>": [Action, ...]}`, the controller's action list for that tick (absent tick = `[]`).
    Actions are schema-valid `Action` objects; the engine's semantic validation decides acceptance.
  - `checkpoints`: assertions about the state **after all eight phases** of `after_tick`:
    - `{"after_tick", "item", "at"}` with `at` one of `{"seg","slot"}`, `{"queue","pos"}`, `{"bin"}`, `{"gone": true}`;
    - `{"after_tick", "tx": [item, from, to, detail]}`: a node transfer recorded in that tick (`from` is the dock id for `INDUCT`);
    - `{"after_tick", "violation": [code, item, seg]}`: a violation recorded in that tick;
    - `{"after_tick", "outcome": [item, ON_TIME|LATE|MISSORTED|REFUSED]}`: classified during that tick;
    - `{"after_tick", "feedback": [index, code]}`: rejection of the action at `index` submitted at that tick;
    - `{"end": true, "counters": {...}}`: `Observation.counters` after the last tick.
  - `description` names the rule under test and the trap (the most likely wrong implementation) that at
    least one checkpoint would catch.

## Coverage

| Golden | Rule | Trap |
| --- | --- | --- |
| G-001 merge-rr-pointer | round-robin scan and pointer | pointer advancing on a blocked winner; strict turn-taking |
| G-002 merge-priority | PRIORITY(order) | treating PRIORITY as round-robin |
| G-003 merge-chain | spec 03 s10 worked example | sequential movement blocking the chain |
| G-004 loop-rotation | full-loop cycle rotation | cycle treated as blocked |
| G-005 blocked-head | blocked head stops the belt | advancing behind a stuck head |
| G-006 chain-block | 5-cell chain queue->merge->bin | ascending-slot visiting order |
| G-007 divert-precedence | STUCK > ITEM > TABLE > DEFAULT | item beating STUCK, table beating item |
| G-008 stopped-exit | chosen exit stopped: wait, no fallback | fallback to the default exit |
| G-009 stuck-fault | STUCK start/end in phase 1 | end applied after transport |
| G-010 segment-faults | fault freeze, overlapping faults | boolean flag cleared by the first end |
| G-011 chute-capacity | fill <= capacity, BLOCKED, departure after transport | departure before transport |
| G-012 truck-loading | ON_TIME/LATE by truck index, delayed truck | loading at the original tick |
| G-013 missort-manual | missort at bin entry, MANUAL removal | classifying at departure |
| G-014 refused-order | REFUSED in phase 1 by ascending id | draining the queue before arrivals |
| G-015 hazmat-s1 | S1 once per item per segment entry | counting per tick |
| G-016 loto-s1 | S1_LOTO at lockout start only, clearance | counting per tick; lockout after transport |
| G-017 overweight-s2 | S2 counted, not critical | S2 treated as S1; wrong tag |
| G-018 action-errors | action error codes, list order | aborting the list; renumbering indices |
| G-019 noop-safe | do-nothing run: zero violations, zero deliveries | automatic routing |
| G-020 loop-livelock | full loop + external claimant under round-robin | pointer advancing on a blocked winner |
| G-021 ctrl-run-fault | ctrl_run persists through a fault | fault end resetting ctrl_run |
| G-022 loto-twice | S1_LOTO once per item per episode; overlapping lockout windows | counting per lockout start; first LOCKOUT_END reopening the segment |

## Test

```
.venv/bin/python -m pytest packages/conveyorbench/tests/golden -q
```

checks schema validity, the engine-enforced layout and event rules, and that every checkpoint uses only the
documented keys and references ids that exist (`test_golden_files.py`), then runs every script on the engine
(`test_golden_engine.py`). The independent validator runs the same files on its own simulator in
`packages/cb-validator/tests/test_fbv_golden.py`, so one golden pins both implementations.
