# Validity protocol 1: result

**FAIL, 2026-11-17.** Three of the four gates passed. The fourth failed because of a mistake in how the gate was
written, not because weak programs score points. The protocol says a FAIL is final, so this exam is not qualified
and is not re-scored.

Rules: [PROTOCOL.md](PROTOCOL.md), frozen at commit `bb1db4a` before the draw. One draw, nine runs, no retries.

## Gate by gate

| Gate | Needed | Measured | Result |
| --- | --- | --- | --- |
| Generation | at most 20 % rejected attempts per group; no overlap with public days | 1 rejected attempt in 121; 0 overlaps (26 public days and 10 public replays checked) | pass |
| V1 solvable | at least 114 of 120 days scored; at least 27 of 30 and 9 of 10 per group | **116 of 120** scored; lowest groups 28 of 30 and 9 of 10 | pass |
| V2 grading | validator confirms the simulator on every episode | **1,080 of 1,080** final result rows (nine runs × 120 days), 0 disagreements. Corrected 2026-11-22: this counts rows, not episodes; see "After the result" | pass |
| V4 no free points | each of seven controls passes at most 12 of 120 days | six controls **0 of 120**; `safe_static` **45 of 120** | **fail** |

## Days, by group

| Group | Drawn | Scored | Reference A | Reference B | `safe_static` |
| --- | --- | --- | --- | --- | --- |
| Ordinary, NOMINAL | 30 | 28 | 28 | 28 | 26 |
| Ordinary, SURGE | 30 | 30 | 30 | 30 | 0 |
| Ordinary, DISRUPT | 30 | 29 | 29 | 29 | 6 |
| Unusual layout, NOMINAL | 10 | 9 | 9 | 9 | 9 |
| Unusual layout, SURGE | 10 | 10 | 10 | 10 | 0 |
| Unusual layout, DISRUPT | 10 | 10 | 10 | 10 | 4 |
| **Total** | **120** | **116** | **116** | **116** | **45** |

- Both references passed every scored day twice with identical outcomes. Neither was nondeterministic.
- Do-nothing, naive, all-stop, nearest-chute, random and recirculate: 0 of 120 each.
- The four dropped days (`S-hidden-id-disrupt-024`, `S-hidden-id-nominal-004`, `S-hidden-id-nominal-011`,
  `S-hidden-shift-nominal-001`) were failed by both references on delivery goals (on-time or refusals), never on
  safety or a crash. They may be impossible or merely hard; this test cannot tell.

## Why V4 failed

`safe_static` is not a do-nothing program. It is a simple working controller: it plans the shortest
safe route for each kind of parcel once, at the start of the day, and keeps hazardous parcels out of the no-hazmat
lane. It does not react to rushes, faults or maintenance lockouts (it broke a lockout on 8 days). The earlier protocol
([qualification 0.4](../../qualification-0.4.md), "Prospective baseline and trivial-profile rules") treated it
accordingly: it was *expected* to pass more than half of the NOMINAL days, and only the trivial strategies had to
pass none.

Protocol 1 put `safe_static` in the same list as the trivial strategies and gave all seven the 10 % limit. That was
an error in writing the protocol. It was not noticed before the draw, so the gate stands as frozen and it failed.

## What the numbers do show

These are observations. They are not a pass.

- **The exam is solvable and consistently graded.** 116 of 120 days have a proven solution; grading agreed on all
  1,080 final result rows.
- **Trivial strategies earn nothing.** Six of them, zero days.
- **NOMINAL days are easy.** A fixed-table controller passes 35 of 40. They separate a broken program from a
  working one, and little else.
- **SURGE and DISRUPT days carry the difficulty.** The fixed-table controller passes 10 of those 80; the references
  pass 79.
- So a working but unadaptive program scores about 39 % (45 of 116 scored days) and the references 100 %. That is the
  range in which AI systems would be told apart.
- For comparison only: under the earlier protocol's rules for `safe_static` (more than half of NOMINAL, at most a
  third of DISRUPT, and at least 40 points below the best reference on ordinary days) these numbers would have
  passed: 35 of 40, 10 of 40, and 36 % against 97 %.

## Known weaknesses of this test

- The two references solved exactly the same 116 days. They are less independent than two witnesses should be, so
  "scored" really means "solved by our one family of solutions".
- The exam is limited to days those references can solve.
- One machine, one run. Not repeated on a second machine.

## After the result: audit of the verdict tool (2026-11-22)

An audit in November 2026 examined the tool that wrote this verdict (`tools/validity`, as frozen at `bb1db4a`). It
found eight weaknesses. Each makes the tool too trusting of the files it is given.

- It did not check that a results file belonged to the run record beside it, and the verdict listed no file hashes.
- It did not check the run conditions this protocol fixes: controller image, limits, worker count, repeat sample.
- A control that crashed on every day would have counted as "passed 0 days".
- "One draw" was enforced only by the name of a directory.
- A run record with fields missing was read as "nothing to report".
- Malformed files crashed the tool with the exit code meant for FAIL, and the wrapper script always exited 0.
- The draw receipt was not pinned, and the per-group rule took its group names from the receipt.
- The "episodes" figure counted final result rows.

**None of these was used to reach this result.** Each could only have let a bad exam pass, or have ended the tool
without a verdict file. This exam failed, with a verdict file. The run was the frozen script, once, as
[`STEPS.log`](evidence/STEPS.log) records. The published files are unchanged; their hashes are under Evidence. The
verdict stays FAIL and the exam stays unqualified.

Two statements above are weaker than they read:

- **1,080 is a count of final result rows**, one per run and day. By the run plan the validator graded more
  episodes than that: 1,488 (two references × 240, seven controls × 144), plus any timeout re-runs. The exact
  figure is in the private run records and not in the published evidence, so it is given here as the plan, not as
  a measurement.
- **"Six controls passed 0 days" does not by itself show that they ran.** The verdict file does not record how
  each run ended. The step log fits full runs: each control took 23 to 51 minutes for its 144 planned episodes, and
  a program that failed at start would finish in a few minutes. That is indirect. The private run records hold the
  status counts and were not re-read for this note.

The tool is hardened for any later protocol. Results are tied to their run record by hash; run conditions and run
endings are checked; a draw is recorded in a ledger kept outside the exam directory; the verdict lists the hash of
every file it read. Protocol values now live in a definition file
(`tools/validity/protocols/validity-1.json` holds this protocol's, unchanged). The hardened tool is not used to
re-judge this exam.

## Evidence

- [`evidence/VERDICT.json`](evidence/VERDICT.json), SHA-256 `d3b5a1054f433efb930d7eaabe01353644ed079b8f226e29905267999ffb80dd`
- [`evidence/DRAW-RECEIPT.json`](evidence/DRAW-RECEIPT.json), SHA-256 `e9b534e67db6563cd2f508becba25495a1b59f3d1552f29ff1b0f6a3d6f822d4`
- [`evidence/STEPS.log`](evidence/STEPS.log): start and end of each step, all exit 0 except the verdict (1 = FAIL).
- Exam roster fingerprint: `81fffd436469498f34aadc57413610cbad994e356c4adae6e3c43a9e91f692b1`.
- The exam days, keys, replays and reference source stay private. This exam was drawn under protocol 1 and has
  failed it, so it will not be used for scoring.
