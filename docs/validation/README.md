# Exam validity: every attempt, including the failed ones

**Current state:** the exam drawn for [protocol 3](validity-3/RESULT.md) on 2026-11-23 is qualified and is the active exam.

An exam must be shown to be sound before it scores anything. This page lists every attempt to do that, in order.
Failed attempts are kept. None of them was re-scored or re-drawn.

| Date | Attempt | Rule | Result |
| --- | --- | --- | --- |
| 2026-10-30 | [Qualification 0.4](../qualification-0.4.md), private exam | each of two reference programs passes at least 88 of 90 ordinary days and 30 of 30 unusual-layout days | **FAIL.** A: 85/90 and 29/30. B: 86/90 and 28/30. Every other gate passed |
| 2026-10-31 | [Revision q2](../qualification-0.4-q2.md), improved references, [fresh public panel](q2-public-0.4/plan.md) first | same rule, on a public panel before any private exam | **FAIL.** A: 88/90 and 30/30. B: 88/90 and 29/30. Stopped before a private exam, as the rule required |
| 2026-11-17 | [Validity protocol 1](validity-1/PROTOCOL.md), new private exam | each scored day passed twice by a reference; grading agrees; seven controls each pass at most 10 % | **FAIL.** [Result](validity-1/RESULT.md): 116 of 120 days scored, grading agreed on 1,080 of 1,080 final result rows, six trivial controls passed 0 days. The gate wrongly held the simple baseline `safe_static` to the same 10 % limit; it passed 45 of 120 |
| 2026-11-23 | [Validity protocol 2](validity-2/PROTOCOL.md), new private exam, audited code (generator 0.5) | protocol 1's solvability and grading gates; five trivial programs pass zero days; two simple baselines judged by the profile written on 2026-10-31 | **Not passed.** [Result](validity-2/RESULT.md): both references missed the same 4 of 30 ordinary normal days (26 where 27 were needed). Stopped after the references; formal verdict INCOMPLETE |
| 2026-11-23 | [Validity protocol 3](validity-3/PROTOCOL.md), new private exam, generator 0.6 (normal days never book a truck beyond its bins) | protocol 2 unchanged | **PASS.** [Result](validity-3/RESULT.md): 120 of 120 days scored, 1,488 of 1,488 episodes graded without disagreement, five trivial programs 0 days each, both baselines within their profiles (`safe_static` exactly at its breakdown-day limit) |

## Why the rule changed

The first rule asked both reference programs to be nearly perfect. One missed day by one of them failed the whole
exam, twice. That measures the references. It says little about the exam: in the first attempt the two references
together passed 116 of the 120 days.

[Validity protocol 1](validity-1/PROTOCOL.md) asks the question that matters for an exam: can each scored day be
passed at all, is grading consistent, and do weak programs score near zero? Days that no reference program passes
are removed from scoring and counted in public.

Changing a rule after seeing results is exactly how benchmarks fool themselves. So the new rule was applied only to
a new exam, drawn after the rule was frozen, with thresholds, reference programs and controls fixed beforehand.
The two earlier results stand as failures of the earlier rule.

Protocol 1 then failed too, on a gate that was written wrongly: it treated a simple working controller as if it
were a do-nothing one. The solvability, grading and trivial-strategy checks all passed. A written mistake is still
a failed gate, so that exam is not qualified either.

## After the result: the verdict tool was audited (2026-11-22)

An audit in November 2026 found that the tool which judged protocol 1 trusted its input files too much. It did not
tie a results file to its run record, did not check the run conditions, counted a crashed control as "scored
nothing", enforced "one draw" only by a directory name, read missing fields as "nothing to report", and exited
with the wrong status on malformed files. Its "1,080 episodes" was a count of final result rows.

None of these was used to reach the protocol 1 result: each could only have let a bad exam pass, and that exam
failed. Its evidence is unchanged; the hashes are in the [result](validity-1/RESULT.md), which also lists the
weaknesses one by one and what they mean for its numbers. No verdict above changes.

Protocols 2 and 3 used the hardened tool and their own frozen definitions. [Protocol 2](validity-2/RESULT.md) stopped after the reference programs. [Protocol 3](validity-3/RESULT.md) passed and qualified the active exam.

## Repeatability on other machines

On 2026-12-27 two fresh runners reproduced all six public practice results, including the full scores
and trace fingerprints. [Run the same check](public-reproduction.md) with Docker and the two example programs.
This is a separate check from the exam qualification above.

## What these checks do not cover

- Repeating the entire private exam on a second machine.
- An AI told to cheat inside its sealed workspace.
- Whether the exam separates AI systems from one another. Only a real comparison can show that.
