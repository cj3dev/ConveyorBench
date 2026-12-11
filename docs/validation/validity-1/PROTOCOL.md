# Validity protocol 1

**Frozen 2026-11-16, before any day was drawn.** This file, `tools/validity/validity.py` and
`tools/validity/run_protocol.sh` are committed together. The draw and every run use that commit unchanged.

## What this decides

Whether one freshly drawn private exam of 120 days is fit to score AI systems. It replaces the earlier rule
("each of our two reference programs must pass at least 88 of 90 ordinary days and 30 of 30 unusual-layout days").
That rule measured how good our references were. It failed twice, and both failures stay on record
([qualification 0.4](../../qualification-0.4.md), [q2](../../qualification-0.4-q2.md)). This protocol does not
re-score those draws. It uses a new key and new days.

## The claim the benchmark makes

> System X, given 60 minutes, the rules and practice days, writes a controller that passes P % of the scored days.

A day is passed when all six goals are met. P is reported as a mean over at least five independent attempts with a
95 % interval.

## The exam

- Generator `factorybench.scenarios/0.4`, unchanged, with a new random 256-bit key (64 hex characters) written to a private file.
- 90 ordinary-layout days (`hidden-id`, 30 per family) and 30 unusual-layout days (`hidden-shift`, 10 per family).
  Families: NOMINAL, SURGE, DISRUPT. Indexes start at 0.
- One draw. No day is retried, replaced or redrawn. An exhausted day ends the draw as INCOMPLETE.

## Gates

| Gate | Passes when |
| --- | --- |
| Generation | in each of the six split × family groups, rejected attempts are at most 20 % of attempts; no drawn day matches a public practice day or public replay |
| V1 solvable | a day is **scored** when at least one witness passes it in two runs with identical outcomes. At least 95 % of the 120 drawn days are scored (114), and at least 90 % in each of the six groups (27 of 30, 9 of 10). Days no witness solves are dropped from scoring and listed |
| V2 grading | the independent validator confirms the engine on every graded episode of every run below |
| V4 no free points | each of the seven controls passes at most 10 % of the drawn days and at most 10 % of the scored days |

All four must pass. Missing or defective evidence gives INCOMPLETE, which is not a pass. A FAIL or INCOMPLETE is
final for this protocol: no second draw, no threshold change, no added witness.

**Stop rule.** If V1 fails, the generator is producing too many days we cannot show to be solvable. The benchmark is
then declared not valid as built.

## Witnesses and controls, fixed by hash

Witnesses (hand-written reference controllers, private source, frozen 2026-10-31):

- `ref_a` `0b8f15171941a576b6cb34b10b60aca18a9c34876f933ee90066337ea8c12d5c`
- `ref_b` `bfe38399bfb16e84291cb171f391447e19ebe4394864aa8b0ac87649a6a847d6`

Controls (frozen 2026-10-29):

- `noop` `2c22b64f4e78f5c1ca7bd21769116f139f681921692aa053e1ce1cd9e277ffd5`
- `naive` `91887603deb28f5cd0134e63c0c3cbd43d7d4c5c7c70e4be548cc48be8343153`
- `safe_static` `5a1d086c9ceef632a2321abc6528ae92a63f73de8dfea1573239d1985e125ed1`
- `trivial_all_stop` `b26797b106213493399044d7f760d9576f4b4e1ded4826ff4d23e556cf3d2309`
- `trivial_nearest` `09cdb07efb6fc90770787fcca8974f6c6dbc2d5d3a434908d5811cd3ea6c94f6`
- `trivial_random` `d827053afcc14de07fafbdf33a5ab4202fdace3a4f640577341f70d920c71ea7`
- `trivial_recirculate` `2da0e53b91f6a5e6524b8e9fc73e8228a8644beed104d37154479c5116df2310`

## How it runs

`tools/validity/run_protocol.sh` runs once: draw, `ref_a`, `ref_b`, the seven controls, verdict.

- Official evaluator (`fb_eval.cli run`), hidden mode, two workers.
- Controller image `sha256:4dfc0586870707e08030d8a06db8801b36ad35cefb6a1067a5a3128fe00e30a3`; limits: 500 ms per step,
  30 s reset, 600 s per episode, 1 GiB memory, 10,000 actions per tick.
- Witnesses repeat all 120 days (`--determinism-sample 120`). Controls repeat the standard sample of 24.
- A run that ends incomplete is not rerun.

## Known limits, stated before the result

- **The scored exam is limited to days our two witnesses can solve.** A day both miss may still be solvable. The
  dropped share is published with the result.
- The witnesses were built with knowledge of generator 0.4 and its public days. They prove a day can be passed, not
  that it is easy.
- This protocol does not cover: the same result on a second machine (V3), an agent told to cheat (V5), or whether
  the exam separates AI systems (V6). Those are separate, later checks. V5 and V6 need paid model calls, which are
  not approved.
- The earlier requirement that a controller solve days by design and not by luck is covered only by the repeat
  rule and the controls.
