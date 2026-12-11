# Generator 0.5: maintenance ids follow announcement order

> Superseded by [generator 0.6](generator-0.6.md) (2026-11-23): normal days no longer book a truck beyond its bins.

Generator identity: `conveyorbench.scenarios/0.5` (2026-11-22). It replaces 0.4 as the current version.
No exam was ever qualified under 0.4, so no scored result depends on the old numbering.

## What changed from 0.4

One thing: the ids of maintenance events.

- **0.4:** a maintenance window was named `Maint1`, `Maint2` by the rank of its chute feed's predicted
  load (`Maint1` = the busiest untagged feed), independent of time.
- **0.5:** the windows are named `Maint1`, `Maint2`, ... in the order they are **announced**. Ties (same
  announcement tick) are broken by start tick, then end tick, then segment id.

Nothing else moves. The renumbering is a relabelling applied after the day is complete
(`scenarios/disruptions.py`, `number_maintenance_by_announcement`): every random draw, target, time,
fault id and truck update of a day is what 0.4 produced for the same key, split, family and index. The
key-derivation stream names (`factorybench/0.1/{split}/{family}/{index}`) and the public practice key
are unchanged. Because the generator string is part of every scenario, every scenario hash changes.

## Why

The id is sent to the controller with the announcement (`Announcement.event`, `task/docs/api.md`). Under
0.4, a day whose less busy feed was serviced first announced `Maint2` before `Maint1`. A controller
could read from that id, before any second announcement, that another window existed, that it came
later, and that it would lock a busier feed. The rules promise that a controller knows only the windows
already announced (spec 03 section 3.8, `task/TASK.md` section 1). On public indices 9 to 39 of the
DISRUPT family, 23 days have two windows and 9 of them announced `Maint2` first. It was the only
future-information leak the 2026-11 audit found (finding F2); the gain was small, because every window
is still announced `W_min` ticks ahead, so the leak helped throughput planning and not safety.

Under 0.5 an id says only how many windows have been announced so far.

## The 24 practice days

They are the same days. Each file in `scenarios/dev/` differs from its 0.4 form only in the generator
string: in these 24 days the load rank happened to agree with the announcement order, so not one id
moved. `packages/conveyorbench/tests/scenarios/test_generator_05.py` proves it on every run: each
practice day, with `provenance.generator` set back to 0.4, has exactly the canonical hash it had under
0.4 (the 0.4 hash list is kept beside the test). Replays and results recorded on the 0.4 files name the
old scenario hashes and do not carry over.

## Checks

- `scenarios/generated_checks.py` accepts 0.1 to 0.5. A 0.5 scenario whose maintenance ids are not
  `Maint1..MaintN` in announcement order is refused; 0.4 and older scenarios keep their own contract,
  so retired sets still load and lint.
- The regression test generates DISRUPT days with the public key and with a throwaway key on both
  hidden-style splits and asserts that the first-announced window always has the lowest number. Its
  sample must contain days where the busier feed is serviced second, the case 0.4 got wrong.

## Key policy introduced with 0.5

`generate` now checks the key against the split (audit findings IN-03 and IN-07):

- no key longer than 64 bytes: HMAC-SHA256 replaces a longer key by its SHA-256, which is exactly the
  published key commitment;
- a hidden split needs a key of at least 32 bytes;
- the public practice key generates the `dev` split only. The one stated exception is the public
  shift-column practice day of `cb gen --split hidden-shift` (`public_practice=True`), which carries
  the public key id in its provenance and is never an exam day.

None of this changes what a valid key generates.
