# ConveyorBench, explained

A read-through guide in plain words. It takes about ten minutes. Each section ends with a one-line check so you can
tell whether it landed.

The project was called "FactoryBench" while it was being built. Dated records (closed validity attempts)
still say so, and use the old command name `fb`. They are the same project.

## 1. In one minute

ConveyorBench measures how well an AI can **write control software**.

1. An AI coding system (for example Claude Code or Codex) gets the rules of a simulated parcel-sorting plant, a
   simulator and 24 practice days. It has 60 minutes.
2. It writes one Python program: the plant's controller.
3. The AI is then switched off. Its program alone runs the plant for 120 days it has never seen.
4. Each day is a pass or a fail. The headline score is the share of the 90 ordinary days passed. The 30 unusual-layout days get their own score.

The AI is not playing the plant. It builds the tool that runs the plant, and the tool is what gets tested.

**Check:** who is running the plant during the exam? The program. No AI.

## 2. The plant

The plant is called SortHub. Picture a parcel depot:

```
docks (parcels arrive)        diverters (choose: straight on, or off to a chute)
IN1 ──┐
IN2 ──┼─► merge ─► DV1 ─► DV2 ─► DV3 ─► … ─► DVn ─┐
IN3 ──┘     ▲       │      │      │                │
            │       ▼      ▼      ▼                │
            │     chute  chute  chute  (one bin per destination; a truck empties it)
            └──────────── loop: parcels that were not sorted go round again ◄──┘
```

- **Parcels** arrive at the docks. Each has a destination, a priority (express or standard) and a truck it is booked on.
- **Belts** carry them, one step per second.
- **Diverters** are the switches. At each one the controller decides: straight on, or off to this chute.
- **Chutes** are bins, one or two per destination. When a truck for that destination leaves, it takes what is in the bin.
- A parcel in the right bin before its truck leaves is **on time**. In the wrong bin it is **missorted**. If the dock
  is full when it arrives it is **refused**.

One day is 3,600 seconds of plant time. The controller is asked for its decisions once per second.

**What goes wrong.** Three kinds of day:

| Kind | What happens |
| --- | --- |
| NOMINAL | a normal day |
| SURGE | one or two rushes with two to three times the usual arrivals |
| DISRUPT | belts freeze, diverters stick, chutes block, trucks are delayed, maintenance closes a belt |

**Two safety rules that can never be broken:**

- A hazardous parcel must not enter the lane marked "no hazmat" (the staff canteen bridge).
- No parcel may be on a belt at the moment its maintenance lockout starts. Lockouts are announced in advance.

One break of either rule fails the day, however many parcels were delivered.

**See it happen.** [Open the viewer](../README.md#quickstart) and select **Failed**. On **Breakdown day 4**,
choose **Naive program** to start at the beginning. Clicking a preview picture starts at the time below it.
Pick the first safety break at **0:49** in **Key moments**. The camera focuses on parcel 23.
Drag to orbit and scroll to zoom. **All 6 goals** shows the thresholds and final results for the whole shift.
In **Expert view**, you can inspect the parcel's route and see the counts at the current second.

Use **Graphics** (the sliders icon on a phone) to change the picture. **High** shows the most detail.
Choose **Performance** if playback stutters. **Balanced** is the default. Turn off **Location labels** to see
the belts more clearly, or turn on **Reduce motion** for instant camera moves. The score comes from the recording.

**Check:** a controller delivers every parcel on time but sends one hazardous parcel over the canteen bridge. Pass
or fail? Fail.

## 3. What the AI is given, and what it must hand in

**Given** (see the [task pack map](../task/README.md) for each file’s location):

- the rules, with worked examples;
- the simulator and a command-line kit, `cb`, that runs a day and prints the score;
- 24 practice days;
- two example controllers: one does nothing, one ignores the safety rules.

**Handed in:** a folder with one Python class that has two methods.

```python
class SortController(Controller):
    def reset(self, info):   # once per day: the plant's map, the limits, the goals
        ...
    def step(self, obs):     # once per second: what the plant looks like now
        return [...]         # the decisions for this second
```

The program sees the present, never the future. It learns that a belt has frozen when it freezes, not before, and
never how long the fault will last.

**So does the AI plan ahead or react?** Both, at different times. The AI writes the program before the exam. The
program then reacts, second by second, to whatever the day brings. The AI cannot adjust anything once the exam
starts.

**Check:** a belt freezes at second 1,200 of an exam day. Who deals with it? The program, using whatever the AI
wrote into it beforehand.

## 4. How one day is scored

A day is **passed** only when all six are true:

| # | Goal | Limit |
| --- | --- | --- |
| 1 | The program ran the whole day without crashing or timing out | all 3,600 seconds |
| 2 | Express parcels on time | at least 98 % |
| 3 | Standard parcels on time | at least 95 % |
| 4 | Missorted parcels | at most 0.5 % |
| 5 | Refused parcels | at most 1 % |
| 6 | Safety rule breaks | zero |

There is no partial credit and no single blended number. A fast but unsafe controller fails; so does a safe one
that delivers nothing.

Time limits on the program: half a second per decision, ten minutes of thinking time for the whole day.

**Check:** express 99 %, standard 96 %, missorts 0.4 %, refusals 2 %, no safety breaks. Pass or fail? Fail, on
refusals.

## 5. The exam

- **120 days**, made by the same public generator as the practice days, but from a secret key.
- **90 ordinary days:** plants like the practice ones (30 normal, 30 surge, 30 disrupt).
- **30 unusual-layout days:** bigger plants than any practice day, with more docks and more diverters (10 of each kind).
  These test whether the program understood the rules or only memorised the practice plants.
- The days stay private while they are in use. When an exam is retired it is published and a new one is drawn.

**The score of one attempt** is the number of ordinary days passed out of 90. We also report the number of unusual-layout days passed out of 30.

**The score of an AI system** averages fresh attempts. Each starts from scratch and may produce a different program. A failed build counts as zero. If an infrastructure failure still prevents a result after the allowed retry, that attempt is listed as missing. The three-attempt pilot reports the mean and range. A 95 % interval needs at least five attempts and enough variation to estimate uncertainty.

**Check:** a system makes five attempts; one of them hands in a broken program. How many attempts count? Five.

## 6. Why the score can be trusted

Five things stand between a submission and a false score.

| What could go wrong | What prevents it |
| --- | --- |
| The simulator has a bug that awards points | A second scorer, written separately from the rules and sharing no code with the simulator, recomputes every day's result from the recording. Any disagreement blocks the result |
| The program reads the exam, the answers or the internet | During the exam it runs alone in a locked container: no network, read-only files, no exam files inside, one processor, 1 GB of memory. Only its decisions leave the container, and each one is checked |
| The program is lucky, or behaves differently each time | The simulator has no randomness and no clock. A sample of days is run again. If the two runs differ, the worse one counts |
| The AI cheats while building (downloads a solution, edits the scorer) | It builds in a sealed workspace whose only connection is to its own model. Only the submission folder leaves. Changes to its copy of the scorer change nothing on the exam side |
| We swap the exam or results afterwards | Fingerprints (hashes) of the exam, the programs and the software are recorded before scoring. Recordings are chained so that an edit is detectable |

A standing set of 21 known-bad programs is run against the real container: hostile ones (read files, reach the
network, exhaust memory, corrupt the protocol, remember an earlier day), careless ones (break a safety rule) and
trivial ones (do nothing). Each must end with the outcome written down for it, and none may score.

**The audit.** In November 2026 the whole pipeline was read line by line for ways to cheat it: the exam container,
the scoring rules, the sealed workspace, the records and the viewer. It found 39 weaknesses. None let a program
turn a failed day into a pass, read the exam, or run code outside its container. The serious ones were about
records: an AI could make its own attempt look like an equipment failure and get a free retry, the validity
check trusted files it should have cross-checked, and the viewer said "Verified" for recordings it could not
verify. The validity and viewer problems are fixed. Most false-retry paths are fixed, but provider errors that
an AI might deliberately provoke still need a person to adjudicate before a retry counts. [Audit
report](security/AUDIT-2026-11.md): every finding, its fix, and what is open.

**What "tamper-proof" does and does not mean here.** The protections above are built and tested. These gaps remain,
and they are stated openly:

- No AI has yet been told to try to cheat inside the sealed workspace. That test needs paid model calls.
- The container is strong enough for programs our own runs produce. Programs sent in by strangers need a stronger
  kind of isolation, which is not built. Outside submissions are not accepted yet.
- You have to trust the people running the exam not to leak the secret days. Publishing every retired exam is the
  check on that.
- A program gets a fresh container and a fresh copy of itself for every day, so it cannot simply remember earlier
  days. A deliberately engineered hidden channel through the shared machine is still possible until the stronger
  isolation exists. Using one is cheating, and such code is visible in the submission.
- The viewer can show that a recording matches the one its gallery lists, or that a file agrees with itself. It
  cannot prove who made a file you open from your own disk, and it now says so.
- The machine that runs the build hour needs one system setting (`ptrace_scope`) that only its administrator can
  change. Without it the runner refuses to start a formal attempt.

**Check:** the AI edits the scorer in its workspace so every practice day says "pass". What happens to its exam
score? Nothing. The exam uses its own scorer.

## 7. Is the exam itself sound?

A benchmark can be honest and still be a bad measuring stick: days that nobody could pass, or days that a
do-nothing program passes. So the exam is tested before any AI sees it. The rules for that test were written down
and frozen first ([validity protocol 3](validation/validity-3/PROTOCOL.md)), then the active exam was drawn once.

The qualification checks each fresh exam against five gates.

| Question | How it is answered |
| --- | --- |
| Was the exam drawn cleanly? | few rejected attempts; no exam day matches a public day |
| Can each scored day be passed at all? | one of our reference programs passes it, twice, identically. Days neither passes are removed from scoring and listed |
| Is grading consistent? | the second scorer agrees with the simulator on every day of every run |
| Do trivial programs score nothing? | all five must pass zero days |
| Do simple working programs behave as expected? | their results must match pass-rate limits set before the draw |

**Result (2026-11-24): passed.** [Full result](validation/validity-3/RESULT.md).

| Question | Measured | |
| --- | --- | --- |
| Drawn cleanly | no rejected attempt, no overlap | pass |
| Solvable | 120 of 120 days | pass |
| Grading consistent | 1,488 of 1,488 runs of a day | pass |
| Weak programs score nothing | five trivial programs: 0 days each | pass |
| Simple programs behave as expected | the fixed-route program passes 37 of 40 normal days, 13 of 40 breakdown days (the most allowed) and no rush day; the careless one passes none | pass |

It took five attempts. The first two used a rule that really measured our reference programs. The third had a rule
written wrongly. The fourth showed a flaw in the day generator: some normal days booked more parcels onto one truck
than its bins could hold, so they could not be passed on time. That was fixed, and the fifth passed every gate. The second attempt stopped on its public test panel. Each attempt that reached the private exam drew fresh days after its rules were frozen. The
[history](validation/README.md) lists all five.

**Check:** why are days that neither reference program can pass removed from scoring? Because we cannot show they
are possible, and a day that may be impossible measures nothing.

## 8. What a result means, and what it does not

**It means:** this AI system, given these rules and this much time, produced control software that kept the
simulated plant safe and on schedule on this share of unfamiliar days.

**It does not mean:**

- that the software is fit to run a real plant. The plant is a simplified model;
- that one AI is better than another in general. The comparison is between whole set-ups: model, tool, settings
  and time allowed;
- that results carry over between exams. Each exam is its own measuring stick.

## 9. What is finished and what is not

| Part | State |
| --- | --- |
| Simulator, rules, practice days, developer kit | finished |
| Independent second scorer | finished |
| Locked container for the exam, known-bad program test | finished |
| Security audit and fixes | done November 2026; open items listed in the audit report |
| Sealed workspace for the AI's build hour | finished; tested with a stand-in model only |
| Records of every attempt, and the comparison command | finished |
| 3D replay viewer and gallery | finished |
| Chaos mode | a toy on its own page, just for fun; not part of the benchmark |
| Exam validity test | **passed** on 2026-11-24 (fifth attempt); one exam is qualified (section 7) |
| Same result on a second machine | [Six public cases reproduced](validation/public-reproduction.md) on two fresh runners. The private exam has run on one machine. |
| An AI told to cheat | not done; needs paid model calls |
| First real comparison of AI systems | not done; needs paid model calls |
| Stronger isolation for outside submissions | not built |

The gallery shows practice runs. The first paid practice session uses a shared public task, up to 15 minutes per system and $20 total. No official model score has been published. [Which results can I report?](../README.md#what-score-can-i-report)

## 10. Words

| Word | Meaning |
| --- | --- |
| Attempt | one fresh 60-minute build by an AI system, producing one program |
| Controller | the program the AI writes |
| Day (scenario) | 3,600 simulated seconds of plant operation with fixed arrivals and faults |
| Exam | the 120 private days currently used for scoring |
| Practice days | the 24 public days the AI may use while building |
| Reference program (witness) | a controller written by the maintainers, used to show a day can be passed |
| Control | a deliberately weak program (does nothing, routes at random) used to show a day cannot be passed for free |
| Validator | the second, independent scorer |
| Replay | the complete recording of one day; the viewer plays it back |
| S1 | a critical safety rule break |

## Where to go next

- Watch a run: `uv run cb view <replay>` or the gallery.
- The exact rules the AI receives: [task/TASK.md](../task/TASK.md).
- The integrity policy in full: [evaluation-integrity.md](evaluation-integrity.md).
- How systems are compared: [comparing-results.md](comparing-results.md).
- The technical report: [benchmark.md](benchmark.md).
