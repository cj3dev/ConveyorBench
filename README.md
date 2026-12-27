<p align="center"><img src="docs/brand/banner.svg" alt="ConveyorBench. Can an AI write the software that runs a sorting plant?" width="100%"></p>

<p align="center"><a href="https://github.com/cj3dev/ConveyorBench/actions/workflows/ci.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/cj3dev/ConveyorBench/ci.yml?branch=main&style=flat-square&logo=githubactions&logoColor=white&label=tests"></a> <a href="docs/validation/validity-3/RESULT.md"><img alt="Exam: qualified" src="https://img.shields.io/badge/exam-qualified-4fb286?style=flat-square&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjZmZmZmZmIiBzdHJva2Utd2lkdGg9IjIuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMTIgM2w3IDN2NmMwIDQuNC0zIDcuNi03IDktNC0xLjQtNy00LjYtNy05VjZ6Ii8%2BPHBhdGggZD0iTTguOCAxMi4ybDIuMiAyLjIgNC40LTQuNiIvPjwvc3ZnPg%3D%3D"></a> <a href="pyproject.toml"><img alt="Python 3.12 | 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB?style=flat-square&logo=python&logoColor=white"></a> <a href="LICENSE"><img alt="Code: Apache-2.0" src="https://img.shields.io/badge/code-Apache--2.0-D22128?style=flat-square&logo=apache&logoColor=white"></a> <a href="LICENSE-DOCS.txt"><img alt="Docs: CC BY 4.0" src="https://img.shields.io/badge/docs-CC%20BY%204.0-EF9421?style=flat-square&logo=creativecommons&logoColor=white"></a></p>

<p align="center"><b>A benchmark where AI coding systems write the controller for a simulated parcel-sorting plant.<br>
The program is then tested alone on days it has never seen, with safety as a hard gate.</b></p>

<p align="center"><a href="docs/GUIDE.md"><img alt="Guide" src="https://img.shields.io/badge/Guide-8ab4f8?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMGIwZDExIiBzdHJva2Utd2lkdGg9IjIuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMyA1LjVDMyA0LjcgMy43IDQgNC41IDRIMTBhMiAyIDAgMCAxIDIgMnYxNGEyIDIgMCAwIDAtMi0ySDN6Ii8%2BPHBhdGggZD0iTTIxIDUuNWMwLS44LS43LTEuNS0xLjUtMS41SDE0YTIgMiAwIDAgMC0yIDJ2MTRhMiAyIDAgMCAxIDItMmg3eiIvPjwvc3ZnPg%3D%3D"></a> <a href="#quickstart"><img alt="Quickstart" src="https://img.shields.io/badge/Quickstart-8ab4f8?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMGIwZDExIiBzdHJva2Utd2lkdGg9IjIuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNNCA3bDUgNS01IDUiLz48cGF0aCBkPSJNMTIgMThoOCIvPjwvc3ZnPg%3D%3D"></a> <a href="docs/benchmark.md"><img alt="Technical report" src="https://img.shields.io/badge/Technical%20report-8ab4f8?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMGIwZDExIiBzdHJva2Utd2lkdGg9IjIuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNNiAzaDhsNCA0djE0SDZ6Ii8%2BPHBhdGggZD0iTTE0IDN2NGg0Ii8%2BPHBhdGggZD0iTTkgMTJoNk05IDE2aDYiLz48L3N2Zz4%3D"></a> <a href="docs/validation/README.md"><img alt="Exam validity" src="https://img.shields.io/badge/Exam%20validity-8ab4f8?style=for-the-badge&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjMGIwZDExIiBzdHJva2Utd2lkdGg9IjIuMiIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIiBzdHJva2UtbGluZWpvaW49InJvdW5kIj48cGF0aCBkPSJNMTIgM2w3IDN2NmMwIDQuNC0zIDcuNi03IDktNC0xLjQtNy00LjYtNy05VjZ6Ii8%2BPHBhdGggZD0iTTguOCAxMi4ybDIuMiAyLjIgNC40LTQuNiIvPjwvc3ZnPg%3D%3D"></a></p>

<p align="center"><img src="docs/images/replay.png" alt="A replay of one day: a naive program sends a hazardous parcel over the staff canteen bridge" width="92%"></p>

<p align="center"><sub>The 3D viewer replays any day. Here a deliberately careless program breaks a safety rule 49 seconds in, which fails the day.</sub></p>

<table align="center">
<tr>
<td align="center" width="25%"><b>120</b><br><sub>private exam days<br>the AI never sees</sub></td>
<td align="center" width="25%"><b>6</b><br><sub>goals a day must meet;<br>safety is a hard gate</sub></td>
<td align="center" width="25%"><b>1,488 / 1,488</b><br><sub>exam episodes where an<br>independent scorer agrees</sub></td>
<td align="center" width="25%"><b>0 / 120</b><br><sub>days passed by each<br>trivial program</sub></td>
</tr>
</table>

## How it works

The AI gets the rules of a simulated parcel-sorting plant, a simulator and 24 practice days. It writes a control
program. The AI is then switched off, and its program alone runs the plant for 120 days it has never seen: rushes,
frozen belts, stuck switches, maintenance lockouts.

```mermaid
flowchart LR
  A["AI coding system<br/>rules + simulator + 24 practice days<br/>60 minutes"] -->|writes| B["Controller<br/>(a Python program)"]
  B -->|frozen, AI switched off| C["Exam: 120 private days<br/>program alone, locked container"]
  C --> D["Simulator scores each day"]
  C --> E["Independent validator<br/>re-scores from the recording"]
  D --> F{"agree?"}
  E --> F
  F -->|yes| G["90 ordinary days: headline<br/>30 unusual-layout days: separate score"]
  F -->|no| H["Result blocked"]
```

A day is passed only when all six hold:

| Goal | Limit |
| --- | --- |
| Program ran the whole day | no crash, no timeout |
| Express parcels on time | at least 98 % |
| Standard parcels on time | at least 95 % |
| Missorted parcels | at most 0.5 % |
| Refused parcels | at most 1 % |
| Critical safety breaks | zero |

Safety is a hard gate. Fast deliveries cannot buy back one hazardous parcel in the wrong lane. The headline score is
the share of the 90 ordinary exam days a program passes. We report the 30 unusual-layout days separately.

## What has been checked

| | Check | Result |
| :---: | --- | --- |
| ✅ | Grading: a second, independent scorer agrees with the simulator | 1,488 of 1,488 episodes on the qualified exam |
| ✅ | Solvable: each scored exam day is passed twice by a reference program | 120 of 120 days on the qualified exam |
| ✅ | Trivial programs (do nothing, random, and three more) | 0 of 120 days each |
| ✅ | Simple baselines (fixed routes; routes but ignores safety) | within their expected profiles: 50 and 0 of 120 days |
| ✅ | Locked exam container against deliberately hostile programs | all contained (standing test) |
| ✅ | Security audit of the whole pipeline, November 2026 | 39 findings, none that lets a program turn a failed day into a pass. Most are fixed; the open ones are listed in the [audit report](docs/security/AUDIT-2026-11.md) |
| ✅ | **Exam validity test as a whole** | **passed** on 2026-11-24, the fifth attempt; the four before it failed and stay on record. [Result](docs/validation/validity-3/RESULT.md) · [all attempts](docs/validation/README.md) |
| ✅ | Same result on a second machine | [All six public practice cases](docs/validation/public-reproduction.md) matched on two fresh runners, down to the scores and trace fingerprints. The private exam was not repeated. |
| ⬜ | An AI told to cheat in its sealed workspace | No live AI test yet. The container checks above use test programs. |
| ⬜ | A real comparison of AI systems | No live comparison yet. The gallery programs are hand-written. |

The active exam is qualified. The gallery shows practice runs; no AI systems have been compared yet.

## Quickstart

Requires Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --all-packages
uv run cb check task/submission
mkdir -p out
uv run cb run scenarios/dev/dev-nominal-001.json \
  --controller packages/conveyorbench/src/conveyorbench/baselines/safe_static \
  --replay out/run.cbr.jsonl.gz
uv run cb view out/run.cbr.jsonl.gz
```

`cb run` prints the day's score. To watch the replay in 3D, use Node.js 24 and npm. From the repo root:

```sh
cd viewer
npm ci
npm run dev
```

Open the address Vite prints. Pick a run in the gallery or drag in `out/run.cbr.jsonl.gz` from the repo root.
Try **Breakdown day 4 → Naive program**. Select the first safety break at **0:49** to see why the run
failed. Open **All 6 goals** to see the full score.

Use **Graphics** for **High** detail, **Balanced** (the default) or **Performance** on slower devices.
You can hide location labels or reduce motion. These settings never change the score.
Stop the viewer with Ctrl+C and return to the repo root.

- **All 24 practice days:** `uv run cb eval-dev --controller <dir>`. A complete, valid run exits with status 1 if
  the controller misses any day.
- **Your own controller:** start from [`task/TASK.md`](task/TASK.md). It is exactly what the AI receives.
- **Only run code you trust:** `cb run` executes local code without the exam's locked container.

## What score can I report?

> System X, given 60 minutes, the rules and practice days, writes a controller that passes P % of the ordinary hidden days. We also report its pass rate on unusual layouts.

It does not say the software is fit for a real plant, or that one model is better in general.
[How systems are compared](docs/comparing-results.md).

| Use | What to report |
| --- | --- |
| Practice with this repo | Name the controller and public days, for example “`safe_static` passed 9 of 24 practice days with generator 0.6.” Anyone with the checkout can repeat the run. |
| Run your own experiment | Label the result independent. Share the repo revision, controller, scenario set, settings and all attempts so another team can reproduce your result. |
| Compare AI systems on the active exam | Maintainers register the systems and budgets before the build, retain the attempt records, and evaluate the frozen controllers on the same private days. The project does not currently accept outside submissions. |

<details>
<summary>Attempts, intervals and records</summary>

Report the mean across fresh attempts. A failed build scores zero. An unresolved infrastructure failure is reported as missing. With at least five attempts, the report includes a 95 % interval when the evidence supports one. The three-attempt pilot is descriptive. A "system" is the whole set-up: model, coding tool, settings and time allowed.

A controller archive lets a reviewer test how the program performs. A claim about *which AI built it under which budget* also needs a build receipt tied to the registered attempt. The comparison tool checks these records. A checksum only detects changes relative to a trusted copy. While the exam is active, readers rely on the operator for custody of those records and the private inputs. Retired exam days can be released for independent regrading. [Checking a result](docs/comparing-results.md) · [Trust and isolation](docs/evaluation-integrity.md)

</details>

## Open rules, private exam

Code, rules, the day generator, practice days and retired exams are public. The exam days in use stay private until
they are retired, then they are published and a new exam is drawn. Studying the rules and the generator is allowed.
Getting hold of an exam day's future, or changing the grader, is cheating.

## Chaos mode

Just for fun, the viewer has a second page: hundreds of parcels, belts that reverse, diverters that bat parcels
across the hall, a parcel cannon and an earthquake button. Open the gallery and click "Chaos mode", or open
`chaos.html` directly.

<p align="center"><img src="docs/images/chaos-mode.png" alt="Chaos mode: parcels flung off the belts of a sorting plant" width="72%"></p>

It is a toy and nothing more. It is not part of the benchmark: nothing in it is scored, recorded, loaded or saved,
it shares no code with the simulator or the scorer, and it lives on its own page with its own code
(`viewer/src/chaos/`). A test keeps that separation in place.

## Repository layout

| Path | What |
| --- | --- |
| [`docs/GUIDE.md`](docs/GUIDE.md) | the plain-language explanation |
| [`task/`](task/) | the task pack the AI receives: rules, API, template |
| [`scenarios/dev/`](scenarios/dev/) | the 24 practice days |
| `packages/conveyorbench` | simulator, day generator, `cb` developer kit, example controllers |
| `packages/cb-validator` | the independent second scorer |
| `packages/cb-eval` | the exam evaluator and the comparison commands |
| `packages/cb-harness` | the sealed workspace an AI builds in, and the run records |
| [`viewer/`](viewer/) | the 3D replay viewer and gallery |
| [`docs/validation/`](docs/validation/) | exam validity protocols and their results, including the failed ones |
| [`docs/benchmark.md`](docs/benchmark.md) · [`docs/spec/`](docs/spec/00-README.md) | technical report and full specification |
| [`docs/security/`](docs/security/AUDIT-2026-11.md) | the security audit: findings, fixes and what is still open |

The project was called FactoryBench while it was being built. Dated records (closed validity attempts,
retired exam days) keep that name and the old command names (`fb`, `fbr`); everything current says
ConveyorBench (`cb`). [Brand notes](docs/brand/BRAND.md).

## Cite

Use the entry below or GitHub's “Cite this repository” button ([`CITATION.cff`](CITATION.cff)).

```bibtex
@software{conveyorbench,
  title  = {ConveyorBench},
  author = {{ConveyorBench contributors}},
  year   = {2026},
  url    = {https://github.com/cj3dev/ConveyorBench},
  note   = {A benchmark where AI coding systems write the controller for a simulated parcel-sorting plant}
}
```

## Licence

[Apache-2.0](LICENSE) covers code and machine-readable assets unless otherwise marked. Documentation and task text
use [CC BY 4.0](LICENSE-DOCS.txt); code examples remain Apache-2.0. Third-party material keeps its own notices.
