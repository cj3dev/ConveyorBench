# Generator 0.2 release candidate

Historical candidate: current development generation is described in
[`generator-0.3.md`](generator-0.3.md), including its committed public holdout
protocol. The 0.2 candidate and its rejection evidence remain unqualified.

Generator 0.2 incorporates the reviewed `fix/hard-families-r6` corrections:
rush-hour demand is bounded by queue capacity and booking slack, hot docks
change between surge windows, and disruption halts stay within stated delay
bounds. Necessary feasibility checks and separate design guards reject draws;
the design guards may also reject solvable days. They do not prove that
every generated day is solvable. Reference-controller qualification remains a
separate release gate.

The 0.2 random stream namespace stayed `factorybench/0.1` so its version bump
did not add unrelated random changes. Its provenance generator became
`factorybench.scenarios/0.2`. Every practice scenario regenerated for 0.2 gained
a new canonical content hash, including normal days whose operating inputs
were unchanged. A scenario ID is a label, never a sufficient comparison key.
Study plans must freeze the full scenario roster and content hashes.

The checked-in gallery retains its original generator 0.1 practice days in
[`scenarios/retired/`](../scenarios/retired/README.md). They are visibly labelled
historical, and the scorer resolves them by exact ID **and** content hash.
They are excluded from active exam eligibility. This preserves the meaning of
the recorded examples without rewriting their outcomes.

Previous public-key calibration is historical evidence: reference A passed
88/90 development and 89/90 shifted days; reference B passed 89/90 and 87/90.
Reference B's shifted rush-hour subset was **27/30**, not 29/30. CJ accepted
the 87/90 overall exception; it does not establish a pass for a future hidden
release. A freshly frozen private exam must be qualified and its aggregate
limitations disclosed before any formal model comparison is published.

The current candidate is **unqualified**. An expanded public audit found internal
SURGE rejection rates of 23–45% across two public keys and both parameter ranges,
mostly from the return-storage design guard. Historical reference-filter rates
did not describe these internal retries. The private candidate is preserved;
qualification is paused while the generator and rejection accounting are reviewed.
