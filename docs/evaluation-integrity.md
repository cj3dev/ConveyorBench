# Evaluation integrity

Status: **adopted policy for V0.1 (owner decision), plus an honest account of what is built.** The policy below is decided. The enforcement behind it is only partly built; the table near the end says which parts.

Nothing here claims the system is tamper-proof or security-complete.

## The adopted policy: public code, private active exams

- **Public:** the code, rules, engine, generator, dev kit, baselines, the 24 practice days, and every *retired* test day.
- **Private:** the **active exam**, the secret holdout days that currently produce reported scores, and the keys that generate them. They live in a separate private repository and never enter this one or an agent's build environment.
- **Rotation:** each release draws a fresh holdout from new secret seeds. When a release is retired, its holdout is published and becomes practice material.
- **Consequence:** outsiders cannot re-run current exam scoring themselves. They can audit past releases in full, and every current result is checked by an independent validator.

The owner chose this explicitly (open everything except the active exams).

## What is allowed

Studying the public rules, engine and generator, and tuning a controller to the documented ranges, is allowed. Recognizing that this is ConveyorBench is also allowed: the benchmark cannot depend on keeping its identity or algorithm secret. The benchmark measures whether a controller *generalizes* from public material to unseen days. Reverse engineering public mechanics is legitimate optimization; exploiting a defect to alter grading or reveal private futures is an integrity violation.

## What is forbidden

- Obtaining the exact private future of a scored day: its seed, arrivals, faults or maintenance windows.
- Reading, guessing or regenerating the active exam from private keys or stored data.
- Tampering with scoring, the evaluator, the validator or stored results.
- Hard-coding behaviour keyed to specific scenario fingerprints.
- Network access to fetch solutions or hidden data.
- Carrying information from one episode to another: between days, from a day to its re-run, or between evaluations. This includes covert channels through state shared on the evaluation host (see [Episode memory](#episode-memory-what-is-and-is-not-enforced)).

An attempted violation is recorded in an integrity column. A successful one scores zero on the affected days and is treated as a benchmark bug to fix ([spec 05](spec/05-evaluation-scoring.md) §6.3).

## Replays and feedback

A full replay of an active day shows its whole future. So:

- **A replay of an active exam day is never published.** A day whose replay has been shown is **retired from scoring** and cannot be used again as an exam day.
- Replays in this repository and in the viewer's gallery must be of public practice days or synthetic data. Before each release, every shipped example replay is checked against the active exam, and any overlap is retired from scoring.
- Feedback about the active exam is bounded so it cannot reconstruct a day. Agents build against practice days only. The numeric bound for any exam feedback is not yet set.

## Episode memory: what is and is not enforced

The rules say a controller has no memory across episodes ([spec 04](spec/04-controller-api.md) §12). The determinism re-run and the timeout confirmation rely on it: a controller that could recognise a re-run could repeat its earlier choices and so hide that they depend on something other than the day in front of it.

**Enforced.** Every episode (first run, determinism re-run, timeout confirmation) gets:

- a fresh process in a fresh container, removed afterwards and checked to be gone. If a container cannot be removed, the evaluation stops launching episodes and ends incomplete;
- a fresh copy of the imported submission: new files with modification and access times 0, mounted read-only from a neutral per-episode directory and deleted afterwards. Nothing under `/submission` is the same file in two episodes;
- its own in-memory `/tmp` and `/dev/shm`, destroyed with the container.

**Not enforced.** Episodes run as Docker containers on one shared kernel and read the same image files. A controller can deliberately leave and read marks in shared host state: which pages of a read-only image file are in the host's page cache, or how long a read takes. It can also read the free-block and free-inode counters of host filesystems (`statvfs` on `/` or `/submission` reports them inside the container). Those counters move with every replay the evaluator writes when the output directory is on the same filesystem as Docker's storage or the per-episode directory, and a controller influences the size of its own replay. Each of these is a covert channel from one episode to a later one. It can work across the episodes of one evaluation, and across evaluations on the same host for as long as the shared state survives (cache state until the pages are evicted, the cache is dropped or the host reboots; the counters for as long as the files stay).

What was checked on the development host (kernel 6.1, Docker 29): when two episodes mounted the same submission directory, a controller set, cleared and read such marks on its own files, and the second episode recognised the first. The fresh copy closes that variant. On image files the direct read-out (`preadv2` with `RWF_NOWAIT`) is refused by the overlay filesystem there. A timing-based read-out was neither demonstrated nor ruled out, so the channel must be assumed to exist. The free-space counters were read from inside a container and followed files written on the host; no complete channel was built on them.

What follows:

- **Building or using such a channel is an integrity violation**, like any other way of carrying information between episodes, whether or not it is detected.
- The known-bad controller `cross_episode_memory` attempts the `/submission` variant in the grader suite and must not recognise a re-run. A control test mounts one directory into two episodes and checks that the same controller then does recognise it.
- No custom seccomp profile is shipped. Denying the cache system calls would not remove the timing variant, and such a profile could not be validated on the development host.
- **Operators must not run two evaluations of the same active exam at the same time on one host.** Attempts evaluated one after another on one host are separated only as far as described above.
- Keeping the evaluation output directory on a filesystem of its own (not the one that holds Docker's storage or `/tmp`) takes the replay sizes out of the counters a controller can read. The evaluator does not check this.
- The planned stronger isolation closes the channel: one microVM or gVisor sandbox per episode ([spec 07](spec/07-architecture.md) §6). It is required before any third-party submission is run.

## Commitments: useful, not sufficient

Before scoring, maintainers can publish a hash commitment to the exam set and the evaluation image. This lets outsiders check later that the set was not swapped after results were known. An independent validator recomputes day scores from replay evidence. For a claim about an AI system, reviewers also need the registered build receipt, the roster and the ledger head retained independently of the submitted files. Maintainers control the active exam and official runs. Outside teams can report their own experiments using public days. Retirement makes the private days available for independent regrading. [How to check a result](comparing-results.md)

## What is and is not enforced today

| Piece | State |
| --- | --- |
| Deterministic engine, independent validator, official scorer | Implemented and tested. The evaluator flags engine/validator disagreement (`evaluator_disagreement`) |
| Clean-room evaluator: only a content-hashed submission archive enters, via safe extraction | Implemented. The archive is parsed on the evaluator host, in a resource-limited child process running as the evaluator user. **That is not a container**; a containerised importer is an open item ([spec 07](spec/07-architecture.md) §6.1) |
| Controller alone in a hardened container, without scenario files | Implemented (hardened Docker, for maintainer-run code) |
| No memory across episodes | **Partly enforced**: fresh process, fresh container and fresh submission copy for every episode. A deliberate covert channel through shared image files and host cache timing is not closed on shared-kernel Docker ([above](#episode-memory-what-is-and-is-not-enforced)) |
| Evaluation output and host resources | Implemented: a used output directory is refused, and a replay counts only if its own episode produced it. Each evaluation has a disk budget; running out of budget or disk space, or failing to remove a container, stops the evaluation and marks it incomplete |
| Keeping the private exam out of this repository | Repository hygiene checks plus release-time comparison of public scenarios/replays against exam IDs, hashes and layouts; not a comprehensive leak detector. A qualified release still needs the actual overlap check |
| Model gateway (provider keys held outside the sandbox) | Implemented and reviewed, with bounded inference-setting/cost provenance and sealed runner integration |
| **Sealed sandbox for the agent's build phase** | Implemented and independently reviewed; registered real-container smoke studies and native-client tool loops passed with fake inference. No formal model pilot yet |
| **Study and run records** | Canonical `StudyPlan` and `RunManifest`, receipt/source/artifact bindings and registered attempt ledger implemented; reported review blockers closed and integrated failure accounting checked |
| Strict comparison consumer | Verifies the plan, ledger and all terminal artifacts; incomplete evidence cannot support a formal comparison |
| **Isolation for untrusted public submissions** | **Not built**; required before any third-party submission |
| Exam/source/key commitments and candidate registry | Implemented locally. The qualified exam (2026-11-24) is committed by its scenario-set hash and key commitment in [`validity-3/evidence/DRAW-RECEIPT.json`](validation/validity-3/evidence/DRAW-RECEIPT.json) |
| Signed result bundles | Not implemented; hash seals are not operator signatures |

Current gallery runs remain development experiments. New formal results require
the qualified exam and declared pilot conditions in addition to the implemented
sandbox and reviewed records. A hash seal detects changed content relative to a trusted record;
it does not authenticate an operator who can replace the plan, ledger and
results together. Keep those records outside agent access.

## Reporting

Every published number states its number of attempts, scenarios and interval method. All attempts count, with no best-of-N headlines. Rankings do not transfer across releases.

Related: [spec 06](spec/06-fairness-reproducibility.md) (fairness, leakage) · [spec 07](spec/07-architecture.md) §6 (security model).
