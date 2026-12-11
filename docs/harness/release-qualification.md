# Qualifying an exam release

The [validation history](../validation/README.md) identifies the active protocol and every completed attempt. [Protocol 3](../validation/validity-3/RESULT.md) qualified the generator 0.6 exam. The candidate preparation instructions and earlier 0.4 qualification workflow below serve different stages and releases.

A generated set is an **unqualified candidate**, not a benchmark result. Fix
and test the generator on public data first, freeze its source and version,
then draw one private candidate. Never choose a replacement key because the
first draw produced inconvenient rejection rates or scores.

```sh
python -m cb_eval.release_candidate \
  --public-root /operator/ConveyorBench \
  --out /operator/ConveyorBench-private/candidates/RELEASE \
  --key-id RELEASE \
  --public-replay /operator/served-gallery/example.cbr.jsonl.gz
```

Use the same private `candidates/` parent for the release lineage. The utility
records both key commitments, generator version, source hash and candidate
name in its locked, append-only `CANDIDATE-LEDGER.tsv` before generating any
scenarios. Existing candidate commitment files are imported into the ledger.
A second candidate for that generator version is refused, including after a
failed gate. Preserve failed and incomplete candidates. A versioned generator
correction may produce a new candidate; document the correction and its public
validation first. The single exception below is the only other path.

The ledger is a private operator artifact. Each tab-separated row contains
generator, candidate name, source hash, generation-key commitment,
controller-key commitment, previous-row hash and current-row hash. Hashes detect
edits relative to retained evidence. They cannot prevent an operator replacing
the entire ledger or moving to a different parent. Public release commitments
and independent custody remain necessary for stronger operator accountability.

Preparation checks the exact scenario roster and public overlap: current and
retired practice JSON, repository replays, and each additional replay supplied
with `--public-replay`. Include the entire served gallery, including files
outside the checkout. The retired replay registry exempts only an old naming
warning; active content, ID and plant/truck-plan matches still fail.

## One-time reference-only revision 0.4-q2

CJ's decision 13 (2026-10-31) allows exactly one further private candidate for
generator `factorybench.scenarios/0.4`, after both references are revised from
public information and pass one fresh public validation. The generator version,
engine source and every numerical gate stay unchanged. The original candidate
keeps its recorded FAIL. This is not a new generator version, parent directory
or candidate rename, and it is not repeatable.

Admit it only with the operator-prepared receipt, pinned by a hash typed on the
command line:

```sh
python -m cb_eval.release_candidate \
  --public-root /operator/ConveyorBench \
  --out /operator/ConveyorBench-private/candidates/RELEASE-q2 \
  --key-id RELEASE-q2 \
  --revision-receipt /operator/q2-authorization.json \
  --revision-receipt-sha256 RECEIPT_HASH
```

The receipt is one strict ASCII JSON object (no duplicate keys, no extra or
missing fields, exact types, at most 16 KiB). Every `*_sha256` is 64 lowercase
hex digits:

| Field | Meaning |
|---|---|
| `format` | `fb-q2-revision-authorization/0.1` |
| `revision`, `decision` | `0.4-q2` and the integer `13` |
| `generator` | `factorybench.scenarios/0.4` |
| `engine_source_sha256` | engine source of the original candidate and of the running code |
| `original_candidate`, `original_row_sha256` | the original candidate's name and its ledger row hash |
| `parent_ledger_head_sha256` | ledger head immediately before admission (after any historical import) |
| `protocol_sha256`, `prior_protocol_sha256` | approved q2 protocol and the original 0.4 protocol |
| `reference_manifest_sha256`, `prior_reference_manifest_sha256` | revised and original reference-set commitments |
| `owner_decision_sha256` | hash of the recorded owner approval |
| `public_validation_verdict` | exactly `PASS`; `COMPLETE`, `pass` or anything else is refused |
| `public_validation_sha256` | commitment to the reviewed, frozen fresh public validation record |
| `revision_candidate` | the new candidate's name; must equal the `--out` folder name |

The two protocols, two reference manifests, owner decision, validation record and
engine source must be pairwise distinct, and the revision candidate must differ
from the original. The tool cannot verify that the "prior" values are the real
originals; the receipt author owns that check. It never reads the validation
record, only its commitment, so a missing or unreviewed validation cannot be
simulated by the tool, only by whoever writes the receipt.

Admission happens under the ledger lock and appends two typed rows to the same
hash chain; existing seven-column rows are never rewritten and the older tool
rejects typed rows (it fails closed). The `@revision-admission/1` row carries all
commitments above and is fsynced, together with the parent directory,
**before** any key exists. The parent sync makes a newly bootstrapped ledger's
directory entry durable; if it fails, preparation stops before key creation. The
`@revision-candidate/1` row binds the new candidate's key commitments to that
admission afterwards, like an ordinary registration. Refusals before the
admission row (malformed receipt, wrong generator or engine source, original
entry or ledger head mismatch, name collision, any second attempt) print a
fixed message and create no candidate, keys, draws or ledger rows. Opening the
ledger may create an empty file or normalize its permissions to `0600` even
when admission is refused. Once the admission row exists the
revision is consumed: an interruption, overlap failure, generator crash or
partial candidate does not return it, and a later invocation binds a complete
interrupted candidate rather than drawing again. There is no force, ignore,
reroll or allow flag. A refused revision imports nothing; the next ordinary
invocation performs the usual historical import.

The chain detects torn rows and broken internal links. Removing a complete
suffix leaves a valid prefix; detecting that rollback requires comparison with
a separately retained head or admission commitment, which this module does
not consult. It does not prevent an operator replacing the whole ledger and
removing the q2 folder. Signatures are not claimed. Record the admission row
hash publicly with the q2 result. A reserved q2 candidate must register through
its typed row; an ordinary row cannot substitute for that admission link.

Following CJ's 2026-10-29 ruling, preparation requires generator-stage rejection
at most 20% for each family and split, measured as rejected divided by all
candidate draws. Report
necessary-bound, design-guard and reference-filter rejections separately, plus
the combined pipeline rate on the same cohort when available. The generator
and reference-filter gates are separate; there is no combined 20% gate.
Preserve a failed holdout or candidate and improve the generator under a new
declared protocol instead of replacing its key.

Reference and trivial-baseline qualification, retained safety evidence,
repeatability checks and a useful model pilot remain separate gates. The
preparation command never marks a candidate qualified. Keep all scenarios,
keys, detailed scores and reference-controller files outside the public repo
and model workspaces. Its CLI suppresses private generator error details.

## Consume the binding evaluations

`cb_eval.qualify` evaluates the evidence for one candidate. Its PASS means the
candidate meets the frozen feasibility and difficulty rules; model discrimination
and the remaining release checks are still pending for that workflow. Its population and thresholds belong to the [historical 0.4 protocol](../qualification-0.4.md).

Freeze these private inputs in order:

1. Before drawing the candidate, commit `protocol.json`: generator/source
   identities, rules, immutable image digest, limits, evaluation policy, nine
   controller hashes, rejection-audit driver hash and the exact `GATES` object.
   `image_tag` is a descriptive label; evaluated image fields must equal the digest.
2. After preparation, before any evaluation, commit `binding.json`: the protocol
   file hash, candidate file hashes, all 120 scenario identities and strata, a
   trusted hazmat flag, and one distinct folder per controller. A hazmat day has
   at least one ARRIVAL containing a parcel whose `hazmat` value is true.
3. Register and execute those nine runs once under the frozen conditions. Record
   their exact manifest/result byte hashes in `runs.json`. Retain the registration
   ledger separately; the consumer does not authenticate or replace that ledger.

The reviewed [batch driver](../../tools/qualification/README.md) implements step 3.
Its runtime is included byte for byte from the reviewed artifact, with synthetic
tests included in CI. It validates extracted controller files before and after
each role, keeps output namespaces separate, and preserves failed runs. The
repository integration passed all 100 driver tests; no private evaluation has
run yet. Independent review closed the tree-identity, ledger-collision and
ordinary error-output findings. Repeated interrupt signals during error handling
remain a documented limit; such interruptions do not count as completed evidence.

The three exact input formats live in the canonical schema's
`QualificationProtocol`, `QualificationBinding` and `QualificationRuns` definitions.
`scenario_set_sha256` hashes the exact `SCENARIO-HASHES.sha256` file; there is no
second hash field for the same file. The consumer checks roster and role coverage,
file hashes, source/image/submission identity, policy, result artifacts and safety
evidence before computing a gate. It adds the controller-seed commitment from
`KEY-COMMITMENTS.sha256`; it never reads key material.

```sh
python -m cb_eval.qualify \
  --protocol /private/protocol.json --protocol-sha256 PROTOCOL_HASH \
  --binding /private/binding.json --binding-sha256 BINDING_HASH \
  --runs /private/runs.json --candidate /private/candidate \
  --evaluations /private/evaluations --out /private/new-qualification \
  --rejection-receipt-sha256 AUDIT_RECEIPT_HASH
```

The audit receipt has a fixed location: `candidate/rejection-audit/receipt.json`.
Absent audit evidence blocks PASS. Incomplete, disagreeing or mismatched run
evidence is rejected. Complete scored wall failures stay in the denominator;
this command neither selects among runs nor retries them. Each selected result
must match a retained run's status, fingerprint and observed S1 counts. Completed
runs require S1 observations, and observations from superseded timeout runs still
count. S2 can establish the no-op condition only when every run has the selected
result's valid, nonzero replay fingerprint; otherwise it stays unknown.

The consumer checks unique, stratified determinism-sample IDs and actual repeat
run coverage, including the full rerun required after nondeterminism. Missing
comparisons require recorded shared-wall exhaustion and matching declarations.
Timeout flags must be booleans. A timeout cannot conceal disagreement between
completed runs; agreement within only the completed subset cannot disprove a
timeout-prefix disagreement.
Timeout-prefix agreement needs the replays and remains the evaluator's check;
the consumer does not infer that agreement from fingerprints or reselect days.

The exclusive private output directory contains the report, anchors, raw and
kept rosters, an aggregate `public-summary.json`, and a receipt binding all those
bytes. Only the aggregate summary is intended for publication. Argument errors
print a fixed usage message, and interrupts never report success. Error details
are saved only in a newly created private output directory; if saving fails,
the CLI prints `Diagnostic unavailable.` Receipts detect edits
relative to retained commitments and do not authenticate an operator's history.

Focused synthetic verification covers gate boundaries, missing/changed evidence,
scored failures, retained safety, private-output suppression and exact JSON
identity. The optional real public-output drift check uses
`CB_QUALIFY_PUBLIC_SMOKE=/path/to/trivial-public-smoke-r1`; its absence skips only
that check. No test fixture establishes private-candidate qualification.
