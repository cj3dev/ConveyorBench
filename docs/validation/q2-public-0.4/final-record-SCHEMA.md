# Final q2 public validation record — `fb-q2-public-validation-record/1`

Root writes one record when the validation reaches a terminal state. `final_record.py check` validates it, and its exact
bytes are the `public_validation_sha256` in the q2 admission receipt. A bare `PASS` string is never enough. The record holds no hash of
itself, and nothing it names hashes it. Chain: plan, run record ← verifier inputs ← FREEZE.md (operator pins) ← commit P;
receipt ← gate record; PUBLIC-OUTPUT + four files ← attestation ← review; all of these ← final record.

## Fields (exact key set; every hash is 64 lowercase hex or `null` where allowed)
| Key | Type / rule |
| --- | --- |
| `format`, `revision`, `generator` | `fb-q2-public-validation-record/1`, `0.4-q2`, `factorybench.scenarios/0.4` |
| `protocol_commit`, `runtime_commit` | 40-hex P and X; distinct; X = plan `frozen_source.head` = verifier `runtime_commit` |
| `protocol_sha256` | `plan.json`, `run-record.json`, `verifier-inputs.json`, `served-replays.json`, `FREEZE.md` committed in P |
| `code_identities` | `engine`, `validator`, `evaluator` = plan values |
| `frozen_references` | per role `archive_sha256`, `canonical_sha256`, `controller_source_sha256` = verifier inputs; archives distinct |
| `tools_sha256` | `attest_validation.py`, `final_record.py`, `verdict.py`, `diag_generate.py`, `run_evaluations.py` = verifier inputs |
| `operator_sha256` | `launch_generation_q2.py`, `start_evaluation_q2.py`, as listed in FREEZE.md. These embed record/verifier hashes, so they are pinned in FREEZE.md and not in the verifier inputs (that would create a cycle) |
| `generation` | `state` COMPLETE/STOPPED; `receipt_sha256`; `gate` PASS/FAIL/INCOMPLETE/REFUSED/INTERRUPTED/NOT_RUN; `gate_record_sha256` |
| `evaluation` | `state` NOT_RUN/INCOMPLETE/COMPLETE; `public_output_sha256`; `files.{ref_a,ref_b}.{manifest,results}` = `{path, sha256}` (path always the committed path) |
| `numerical_attestation` | `{sha256, verdict}`: both null, or hash + PASS/FAIL/INCOMPLETE |
| `independent_review` | `{sha256, verdict}`: both null, or hash + CONFIRMED/REJECTED |
| `verdict`, `reasons` | derived; sorted unique reason list |

## Terminal paths (the only valid combinations)
| Path | generation | evaluation | attestation / review | verdict, reasons |
| --- | --- | --- | --- | --- |
| Generation stopped | STOPPED, receipt null, gate NOT_RUN | NOT_RUN, all null | null / any | INCOMPLETE `generation_incomplete` |
| Gate refused | COMPLETE, gate REFUSED, gate record null | NOT_RUN | null / any | INCOMPLETE `generation_gate_refused` |
| Gate interrupted | COMPLETE, gate INTERRUPTED (tool exit 130), gate record null | NOT_RUN | null / any | INCOMPLETE `generation_gate_interrupted` |
| Gate incomplete | COMPLETE, gate INCOMPLETE + record | NOT_RUN | null / any | INCOMPLETE `generation_gate_incomplete` |
| **Generation FAIL** | COMPLETE, gate FAIL + record | NOT_RUN | null / any | FAIL `generation_rejection_rate` |
| Evaluation not started | gate PASS + its record (READY consumed) | NOT_RUN, all null: launcher provably never ran (starter `evaluation: NOT_RUN` after READY: prelaunch stop, Popen failure) or the launcher's own fixed line shows a pre-run REFUSED with no `private_out` | null / any | INCOMPLETE `evaluation_not_started` |
| Evaluation incomplete | gate PASS | INCOMPLETE; only established hashes (includes starter `LAUNCH_UNKNOWN` and any unknown post-launch state) | null / any | INCOMPLETE `evaluation_incomplete` |
| Attestation unavailable | gate PASS | COMPLETE (producer COMPLETE established), all 5 hashes | absent (attestation REFUSED/INTERRUPTED/WRITE) / any | INCOMPLETE `numerical_attestation_unavailable` |
| Numerical incomplete | gate PASS | COMPLETE, all 5 hashes | INCOMPLETE / any | INCOMPLETE `numerical_incomplete` |
| Numerical FAIL | gate PASS | COMPLETE | FAIL / any | FAIL, attestation's reasons |
| Review rejected | gate PASS | COMPLETE | PASS / REJECTED | INCOMPLETE `independent_review_rejected` |
| **PASS** | gate PASS | COMPLETE | PASS / CONFIRMED | PASS `[]` |

Numerical PASS without a review is not a terminal record (awaiting review is never final PASS). In the review column,
"any" means a review of a stop record may be attached; it never changes the verdict. None of these branches grants a
resume, rerun or new draw: every non-PASS record ends q2.

## Cross-checks (`final_record.py check`)
The record, verifier inputs and plan are typed-hash pinned. The gate record, attestation and review must be supplied
exactly when the record carries their hash. The check binds: the gate outcome, receipt and record to the gate record; the
attestation verdict, PUBLIC-OUTPUT hash, receipt, four file hashes, committed paths and FAIL reasons to the attestation; and the review hash.
It also compares every common commitment and input digest of the gate record and the attestation with the final record
(plan, run record, verifier inputs, served inventory, X, receipt, archives, generator/launcher/verdict pins), and requires the
attestation and gate record to share identical commitments and input digests. This rejects accidental stage splices; it is
not a provenance claim against a coherently forged root.
For an INCOMPLETE evaluation, the existing PUBLIC-OUTPUT/file hashes cannot be cross-checked without the private files. Root
reconciles them against the launcher's `ROLE-*.json` and PUBLIC-OUTPUT `roles`.

## Machine hash checks vs authenticated root/review judgement
The checker proves only byte and field equalities. Root separately authenticates: P as X's docs-only direct child, X,
FREEZE.md and both operator hashes, producer COMPLETE (launcher fixed line plus evidence), the evaluation state of any
stop, and the reconciliation of INCOMPLETE hashes. `independent_review.verdict` is root's record of a genuine independent
reviewer's decision. The review hash binds the review bytes but cannot establish that judgement: a hash of arbitrary prose
is not an independently CONFIRMED review.

Synthetic examples, generated and checked by `make_examples.py`: `examples/{generation_fail,generation_stopped,
evaluation_incomplete,evaluated_pass}/` (R1; revalidated under this checker in `examples-r1-revalidated-under-r2.log`) and
`examples-r2/{gate_interrupted,evaluation_not_started,numerical_attestation_unavailable,evaluated_pass}/`. The gate
interruption is a real in-process SIGINT, and the attestation-unavailable path is a real attestation refusal. All bytes are synthetic, not evidence.
