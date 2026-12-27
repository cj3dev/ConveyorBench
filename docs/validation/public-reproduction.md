# Can another machine get the same score?

This is a small, public check of the [evaluation reproducibility rule](../spec/06-fairness-reproducibility.md#7-reproducibility-levels).
It tests two hand-written programs on three practice days. You can run it from a checkout without an AI account or the private exam.

**Result on 2026-12-27** · Both fresh Linux runners matched all six local results. Each runner evaluated
each case twice, for 24 hosted episodes in total. Every trace fingerprint matched. Neither runner reported a
timing warning. The private exam stayed on its original host.

## Repeat it

From a clean checkout, use Linux, Docker, uv and Python 3.12. Make sure Docker is running.

```sh
uv sync --frozen --all-packages --python 3.12
docker/controller-py312/build.sh conveyorbench/controller-py312:reproduction
CB_EVAL_IMAGE=conveyorbench/controller-py312:reproduction CB_REQUIRE_DOCKER=1 \
  uv run --frozen pytest -s -v packages/cb-eval/tests/test_public_reproduction.py
```

Look for **2 passed**, one test for each program. Each test runs all three days twice in fresh containers.
A passing test means the program reproduced its recorded results. A program can fail a day and still reproduce it exactly.
A missing Docker image or unavailable Docker daemon fails this command instead of silently skipping the check.

| Program | Normal day 001 | Surge day 001 | Breakdown day 001 |
| --- | --- | --- | --- |
| `safe_static` | Pass | Fail | Fail |
| `naive` | Fail | Fail | Fail |

The [reference results](../../packages/cb-eval/tests/fixtures/public-reproduction.json) were recorded on 2026-12-27
using the [protocol 3](../../tools/validity/protocols/validity-3.json) program hashes, controller image and limits,
the public practice seed and the [frozen day list](../../scenarios/dev/SCENARIO-HASHES.sha256).
The [test](../../packages/cb-eval/tests/test_public_reproduction.py) checks all counts, metrics, errors,
failed goals, pass or fail decisions and scenario hashes. Both runs must match the saved trace fingerprint
for each day. The only permitted difference in a result row is the `timing_sensitive` flag, which the test prints.
Wall-clock measurements depend on the machine.

The [workflow](../../.github/workflows/reproduce.yml) builds the public controller image once and gives the same
image to two separate Linux runners. Each checks the image ID before evaluating the six cases. A fresh build
can have a different image ID from the one used to record the reference results.

| Recorded input | SHA-256 |
| --- | --- |
| Reference results file | `df197668ce40bcd194f6baa8c99434809857627b7bcb1680ac796e74ecc85ab5` |
| Local controller image | `163c830054ae1bd89ad03d893007afc572bcdfc49e141cedc44fa68cc7e7f9ac` |
| Controller image shared by both hosted runners | `08f2049c6acf84aafbfde8417b120c4347f021ed014087652ee22a438cc3b76d` |

This check covers those six public cases. It does not repeat the private exam or predict how often an AI will
write the same program.
