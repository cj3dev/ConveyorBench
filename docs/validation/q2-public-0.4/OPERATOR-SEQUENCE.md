# q2 validation — exact operator sequence (prospective; root executes; nothing here was run)

`B=/home/hubadmin/Agenticwork/scratch/fb-q2-20261031`, `PY=/home/hubadmin/Agenticwork/FactoryBench/.venv/bin/python3`,
`W=/home/hubadmin/Agenticwork/scripts/agent-build-scope.sh`, `D=docs/validation/q2-public-0.4`, `OP=$B/q2-validation-operator`,
`PRIV=$B/q2-validation-private-r1`, `PUBP=$B/q2-validation-public-r1`.
Before step 8 nothing has been drawn. A routine, nonsemantic path or schema correction keeps the existing authorization: preserve the
superseded prospective commit, record that no draw happened, and recommit. The pair, key, cohort and gates stay fixed. From step 8 on,
any stop ends q2 and every stop path ends in a final record (step 13).

## Output routing (trusted root operators vs public tools)
- `launch_generation_q2.py` and `start_evaluation_q2.py` are trusted root operators. Run them in the foreground with
  `>$PRIV/<step>.stdout 2>$PRIV/<step>.stderr`. Argparse in the generation operator echoes bad arguments to stderr, and its outer
  handler writes a private traceback file. The starter parses arguments without echo. Root reads those files privately. Only the
  fixed JSON summary lines are copied to public notes.
- The generator's own stdout/stderr already go to `$PRIV/generation.{stdout,stderr}`. The launcher prints one fixed line, and its details stay in `private_out`.
- `attest_validation.py` and `final_record.py` are the public fixed-output tools: one JSON line on stdout, stderr silent,
  output written only complete (attestation) or nothing at all. The attestation authenticates the typed-pinned public inputs
  and checks the four evaluation paths against the committed allowlist **before** opening any of them.
- Stable, root-owned directories are a prerequisite. SIGKILL, power loss or a failed cleanup can leave a `.tmp` file or
  lose an unsynced directory entry; such outcomes are INCOMPLETE and are never retried.

## A. Freeze (before any key exists)
1. **Joint reference freeze** (after B10 final readiness): `mkdir -m 700 $B/q2-frozen-references`. Copy the A9 and B10 tars to
   the plan's names, `chmod 400`, and re-hash them. Record the joint freeze. No reference edits after this.
2. **Code commit X**: choose it, rerun `audit/abi_audit.py` at X (all checks must pass), then run
   `git -C $B/integration worktree add --detach $B/q2-validation-runtime X`. The worktree must be clean, with no untracked files under `packages/*/src`.
3. **Seed**: `mkdir -m 700 $PRIV`, then `$PY -I -B $B/q2-validation-runtime/tools/diagnostics/diag_generate.py mint-secret --out $PRIV/controller-seed.key`.
   Record the printed commitment. `$PRIV/evaluation` must not exist.
4. **Public key**: run `secrets.token_hex(12)` once. Fill the plan's head = X, the key and its sha. Re-hash the 13 gallery files.
   Run `mkdir -m 700 $PUBP`; `$PUBP/days` must not exist.
5. **Records and tools**: fill `run-record.TEMPLATE.json` (the ten launcher keys, unchanged format). Fill
   `verifier-inputs.TEMPLATE.json` with the plan/record hashes, X, and the reviewed `attest_validation.py`/`final_record.py` hashes.
   Run `audit/template_conformance.py`. Install into `$OP`: `launch_generation_q2.py` (RECORD_SHA),
   `start_evaluation_q2.py` (RECORD_SHA and VERIFIER_SHA), `attest_validation.py` and `final_record.py`. Hash all four.
6. **Prospective commit P** (a child of X; only `$D/*`): `plan.json`, `plan.md`, `run-record.json`, `verifier-inputs.json`,
   `served-replays.json`, `FREEZE.md`, `CHECKSUMS.sha256`. FREEZE.md has a typed section listing X, both references, the evaluator
   identity disclosure, the record, verifier-input and seed commitments, and the two operator hashes.
   Then run `git -C $B/integration worktree add --detach $B/q2-validation-protocol P`.
7. **Pre-draw checks**: `$PY -I -B $OP/launch_generation_q2.py --commit P --check-only` must print `PREFLIGHT_PASS`. Get an independent
   review of P (diff X..P, plan, records, the operator diff, the starter and the attestation/final-record tools) **before** the
   draw. Both heavy slots must be free.

## B. Draw once
8. Run `$W nice -n 10 $PY -I -B $OP/launch_generation_q2.py --commit P >$PRIV/op-generation.stdout 2>$PRIV/op-generation.stderr`.
   It continues only with exit 0, `COMPLETE`, `$PUBP/generation-receipt.json` and `GENERATION-RESULT.json`. Any other outcome is
   final record "generation stopped". Record the receipt sha from `GENERATION-RESULT.json`.

## C. Mandatory generation gate, then evaluate once (A, then B)
9-10. Run `$W nice -n 10 $PY -I -B $OP/start_evaluation_q2.py --commit P --generation-receipt-sha256 <receipt sha>
   >$PRIV/op-evaluation.stdout 2>$PRIV/op-evaluation.stderr` in the foreground. The starter verifies P and the pinned files,
   then runs `attest_validation.py generation`, which writes `$PUBP/GENERATION-GATE.json` exclusively:
   - a coherent cell with `5*rejected > accepted+rejected` gives gate `FAIL` (`generation_rejection_rate`), evaluation NOT_RUN, exit 1;
   - incoherent evidence gives gate `INCOMPLETE`, exit 2; a binding/pin refusal gives `REFUSED`, no record, exit 3; a signal during the gate
     gives `INTERRUPTED`, no record, exit 130 (a distinct state, never relabelled REFUSED);
   - `READY_FOR_EVALUATION` (not validation PASS): only then does the starter start the unchanged launcher once.
   The starter's final line separates the stages. `gate` and `gate_exit` stay recorded. `launch` is:
   - `NOT_ENTERED`: a prelaunch stop, so evaluation NOT_RUN is proven;
   - `NOT_STARTED`: Popen raised, the launcher program never ran, so evaluation NOT_RUN;
   - `EXITED` with `launcher_exit`: `wait_error`/`late_signal` flags are kept, and evaluation is UNKNOWN until root reads the launcher's own
     fixed line and evidence (`late_signal`: an INT/TERM reached the starter while shielded and was recorded, not acted on);
   - `UNKNOWN`: the child was created and its end was not observed, so evaluation UNKNOWN.
   Entering or finishing the launcher is not proof that either reference ran. The starter never signals any process, does no
   Docker cleanup, and never retries or resumes. A second call is refused because the gate record exists.
   Starter signal lifetime: before launch (once `main` has installed its TERM handler), INT or TERM gives a controlled `STOPPED/INTERRUPT` line, evaluation NOT_RUN; during the gate itself it is reported as gate `INTERRUPTED`. From
   just before the launcher starts until the final line is written, INT and TERM reaching the starter are only recorded, so a late
   TERM cannot erase the observed launcher exit. As a process, the starter keeps that shield until exit, so its exit code
   is the reported one. SIGKILL or power loss can still lose the final line. Ctrl-C to the foreground group reaches the launcher,
   which reaps its managed CLI process group. Separate Docker
   sessions/containers can survive an interruption, so **root removes this run's labelled containers** after any interrupted or
   unknown launch. Never invoke `run_evaluations.py` directly.

## D. Numerical attestation and review (only after launcher COMPLETE)
11. Copy `$PRIV/evaluation/PUBLIC-OUTPUT.json` byte-for-byte to `$PUBP/PUBLIC-OUTPUT.json` and compare hashes. Run
    `$PY -I -B $OP/attest_validation.py evaluation` with the files and typed pins named in `verifier-inputs.json`.
    The four evaluation paths must be exactly the committed ones. Use a new `--out`, for example `$PUBP/NUMERICAL-ATTESTATION.json`.
12. The independent reviewer reruns the same command on the same bytes and pins with **their own new --out**, then compares the
    bytes. They may locally hash only the four committed evaluation files; those bytes stay out of model context and output.
    They get no original private input, key, secret, log, replay or controller access, and no browsing of `private_out`. They also review the
    launcher COMPLETE output and the attestation trust boundary, and write a review report (CONFIRMED/REJECTED).

## E. Terminal record (every path)
13. Root maps the actual stop to exactly one terminal path. The new reachable ones are:
    - starter `gate: INTERRUPTED` gives `generation_gate_interrupted`;
    - READY gate with launch `NOT_ENTERED`/`NOT_STARTED`, or a launcher fixed line `REFUSED` with no `private_out`, gives
      `evaluation_not_started`;
    - `LAUNCH_UNKNOWN`, or a launcher `INCOMPLETE`/`INTERRUPT`, gives `evaluation_incomplete`, with only established hashes;
    - launcher `COMPLETE` but attestation REFUSED/INTERRUPTED/WRITE gives `numerical_attestation_unavailable`, keeping all five
      evidence hashes, with no attestation and no invented numerical result.
    Root writes `fb-q2-public-validation-record/1` (`final-record-SCHEMA.md`) with absent stages as `null`, and runs
    `final_record.py check` with the record, verifier inputs, plan and whichever gate record, attestation and review exist. The
    record's exact bytes are `public_validation_sha256`. Only verdict PASS (numerical PASS plus CONFIRMED review) permits the single
    private q2 admission. That admission is a root action already authorized by decision 13.

Preserve every failed or incomplete directory and version unchanged. After an interruption, remove only containers labelled for
this run. Never retry or reroll.


Root preparation addendum: steps 1–6 are fulfilled by this prospective commit; no draw has occurred. The exact pair, public key and seed commitment are fixed. Only steps 7 onward remain. Reference directories are outside the repository, owner-only. The signal shield protects ordinary INT/TERM during its documented lifetime, not output durability: output I/O failures may lose a line, and missing evidence cannot establish COMPLETE/PASS. late_signal is a snapshot before serialization and cannot include later delivery. Human/source-vendor provenance remains a separate release requirement.
