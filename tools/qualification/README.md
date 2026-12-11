# Qualification batch execution

This operator driver runs the nine predeclared controllers against one frozen
private candidate. It uses the public evaluator, scorer and runner. Follow the
[release procedure](../../docs/harness/release-qualification.md) and freeze the
[candidate protocol](../../docs/qualification-0.4.md) before drawing any days.

The independently reviewed `run_batch.py` bytes had SHA-256
`18413b6d943447e3701390170d1fa84032991bb7b426f33c037a14f2518b9551`.
**This repository copy is no longer those bytes.** On 2026-11-22 `read_secret`
was changed after an audit finding (IN-03): the controller-seed key file must
hold exactly the key bytes, 16 to 64 of them, with no leading or trailing
whitespace; before, "raw or stripped" was accepted and a key over 64 bytes
(which HMAC replaces by its SHA-256, the published commitment) passed. Review
that diff, then record the new hash here (`sha256sum
tools/qualification/run_batch.py`) before any qualification run. The driver
retains its original review-artifact header. No private inputs are included
here.

```sh
python -I tools/qualification/run_batch.py \
  --repo /operator/ConveyorBench \
  --protocol /private/protocol.json --protocol-sha256 PROTOCOL_HASH \
  --binding /private/binding.json --binding-sha256 BINDING_HASH \
  --candidate /private/candidate --controls /private/frozen-controls \
  --controls-sha256 CONTROLLERS_JSON_HASH --driver-sha256 DRIVER_HASH \
  --evaluations /private/new-evaluations --ledger /private/new-ledger.jsonl \
  --private-dir /private/new-working-files --runs-out /private/new-runs.json
```

Use the workspace build-scope wrapper on the development host. The driver needs
Python 3.12 or 3.13 and loads packages from the explicit repository. Each output
must be new, with an existing parent. Output roots cannot contain one another
or overlap the source, candidate or control directories.

All nine archives are validated before execution and all folders are registered
in the fsynced hash-chain ledger before the first evaluator call. Each actual
extracted controller tree is verified before and after its role. Controllers
run in a fixed order with two evaluator workers, the immutable image digest,
standard limits, hidden seed commitment and frozen determinism/wall policy.
Scored controller failures remain failures; infrastructure or incomplete evidence
halts the batch and keeps the partial artifacts. There is no automatic resume,
replacement run or best-result selection.

Only after nine completed roles does it write the final `runs.json` consumed by
`cb_eval.qualify`. The working directory's partial record uses a different format
and cannot pass the consumer. Preserve the ledger as a separate registration
record; a standalone final runs file does not prove ledger completion.

Normal public output contains fixed roles, counts and codes. Error details stay
in private files when they can be saved; a failed save reports the fixed text
`Diagnostic unavailable.` Existing output directories are never reused for
diagnostics. Repeated interrupt signals during error formatting or final output,
and SIGTERM/SIGKILL, remain signal-timing limits; they can interrupt error
handling or leave incomplete evidence. Do not treat an interrupted batch as a
completed run. Hashes do not authenticate a wholly replaced operator history,
and boundary checks cannot detect host edits restored between those checks.

The tests use synthetic data, a recording evaluator and the real public archive
importer. They cover tampering, output collisions, failure accounting, CLI
privacy and shared input contracts with the consumer. The consumer source pin
in `test_batch.py` must be updated only after its changes are reviewed. Run:

```sh
python -m pytest tools/qualification -q
```

Passing these tests does not qualify a private candidate or establish model
discrimination. The batch driver itself does not decide the qualification gates.
