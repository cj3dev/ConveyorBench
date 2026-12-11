# Sealed attempt runner

`python -m cb_harness.attempt run` executes **one agent attempt** (spec 06 §3, spec 07 §3.3–3.4)
under host control and writes a typed **build receipt** (`cb-build/0.1`) that the run-records
lane turns into the sealed run manifest. Stdlib only; never imports the engine, the
evaluator or the records package. No provider call is made by anything in this document:
the smoke runs use the fake upstream.

```mermaid
flowchart LR
    R[runner, host uid 1000] -->|child process| G[gateway: unix socket, 0600, in a 0700 dir]
    R -->|docker run --network none| C[agent container]
    C -->|/run/cb read-only mount| G
    subgraph C [agent container, tmpfs /work, read-only root, no caps]
        I[PID 1: init + loopback relay 127.0.0.1:8080] --> H[harness via docker exec]
    end
    G -->|HTTPS, real key| P[provider]
    R -->|docker pause, then read /proc/init/root with O_NOFOLLOW| E[export: regular files only]
    E --> K[cb check in a throwaway container]
    R --> B[build-receipt.json]
```

## What is sealed, and how

| Property | Mechanism | Verified by |
| --- | --- | --- |
| No egress except inference | `--network none`; the only path out is the loopback relay in PID 1 → one AF_UNIX socket mounted **read-only** at `/run/cb` → the gateway | fake agent probes: TCP to 1.1.1.1/tailnet/RFC1918 fail, DNS fails, the socket cannot be unlinked (EROFS) (`test_attempt_smoke.py`) |
| No credentials in the sandbox | the gateway resolves provider keys from its own environment; the sandbox gets a per-attempt token in a 0600 env file consumed by `docker exec --env-file`, never argv | probe: no key-shaped env values, upstream key name absent; gateway logs/receipt contain neither key nor token |
| Key scrubbing | gateway replaces the upstream credential in bodies/headers with `[REDACTED]` | the fake upstream echoes its key in every reply; the agent-side body shows `[REDACTED]` |
| Bounded resources | `--cpus`, `--memory`/`--memory-swap`, `--pids-limit`, tmpfs sizes for `/work`, `/home/agent`, `/tmp` (all charged to the container cgroup), bounded captured logs and export | receipt `config`, `disk_bytes` = sum of tmpfs capacities |
| Trusted clock | host watchdog (`wall_clock_s`), not a `timeout` inside the container | cutoff test: 60 s budget, `BUDGET_EXHAUSTED/wall_clock`, `killed_by_runner` |
| Cutoff is a host freeze | token revoked in the flock'd ledger, then `docker pause` (cgroup freezer) verified through `docker inspect` (`Paused`, init `Pid`); nothing inside the container runs again until cleanup, so there is no cooperative step and no "cutoff not honoured" outcome | smoke: `container_paused_for_export` and `container_paused_throughout_export` checks; a detached `sleep 3600` is simply frozen |
| Sandbox is what was asked for | right after `docker run`, before anything of the agent exists, the runner reads `docker inspect` and compares network mode, read-only root, dropped capabilities (none added, not privileged), security options, the one read-only bind mount and the tmpfs set, user and image id with the expected values; one integrity check per property (`network_none`, `sandbox_*`). A difference stops the attempt before the harness starts (exit 2, no receipt) | `test_audit_2026_11.py::test_s6_*` with injected inspect results that differ; the Docker smoke passes every check against the real daemon |
| Frozen, host-controlled export | the host opens `/proc/<init pid>/root` (`O_PATH`) **right after the container starts, before the harness**, and keeps that handle; while paused it walks `work/submission` from it with directory fds and `O_NOFOLLOW` only: symlinks (ELOOP), fifos, devices, `..`, absolute names, bad extensions, >2000 files, >5 MiB rejected; `__pycache__`/`.pyc` dropped; no process is executed in the container; the container is re-verified paused after the read; canonical tar byte-identical to the clean-room importer's (`<sha>.tar`) | hostile test: a symlink in `submission/` → `NO_SUBMISSION/export_rejected:symlink`, nothing extracted; probe 2026-10-29: same-uid host read of a paused container's tmpfs works, symlink open refused with errno 40 |
| No host git on untrusted trees | the host never runs `git` in `/work`; the diff comes from `docker diff` | code review |
| `cb check` never on the host | runs in a named, labelled `--network none` container from the same image with a read-only export mount and bounded host output capture. A checker timeout is `NO_SUBMISSION/cb_check_failed`, with a null exit code; cleanup remains an integrity check | receipt `outcome.cb_check`, check `checker_container_removed`; combined records publication/counting regression |
| Identical inputs | `/work` populated by PID 1 from the image's read-only template, budget substituted, one git commit with fixed author/date, no remotes; template hash is an image label and is **recomputed inside a throwaway container** and compared | receipt `task_pack.verified_in_image` |
| In-flight requests at shutdown | sticky cancellation, a stable upstream socket reference and terminal accounting for cancelled requests; details and limits below | receipt `gateway.cancelled_at_shutdown` counts this attempt's unique `gateway_shutdown` terminal rows in the hashed log; raw connection count is diagnostic only; `test_runner_review_r1.py` |
| Freeze race | a failed `docker pause` is always followed by a re-inspection: a container that exited meanwhile (PID 1 shares the agent's uid and may be killed by it) is the agent's own ending; only a still-running, unpausable container is a Docker failure | `test_runner_review_r1.py` state-machine tests |
| Resource exhaustion is the agent's | OOM, PID limit, unhonoured cutoff → `AGENT_ERROR`; only gateway death, Docker failure, telemetry loss or throttle over 20 % of the budget (exact integer rule `throttle_ms * 5 > wall_clock_s * 1000`, shared with the records lane) → `INFRA_ERROR` | `test_attempt_units.py::test_outcome_table`, outage smoke (a provider that answers `429` to a client that keeps retrying → `INFRA_ERROR/throttle_over_20pct`; two `529` replies followed by idle time → `BUDGET_EXHAUSTED`) |
| The agent cannot choose `INFRA_ERROR` | see "Who decides the outcome class" below | `test_audit_2026_11.py` |

Container identity: everything inside runs as uid 1000 (the socket owner on this host), including
PID 1 (template copy, git init, loopback relay, orphan reaping). Once the harness starts, PID 1 and
the relay are **untrusted** like everything else in the container and are never a security
boundary: the cutoff and the export rely only on the daemon (`pause`, `inspect`, `diff`) and on the
host kernel (`/proc/<pid>/root`, `O_NOFOLLOW`). `docker cp` cannot read a tmpfs and `docker exec`
cannot run on a paused container (probed 2026-10-29), which is why the read goes through procfs.
A running container that cannot be paused is a Docker failure (`INFRA_ERROR`), not the agent's.

## Who decides the outcome class

`INFRA_ERROR` is retried up to twice and does not count (spec 05 §6.1). An agent that could
produce it on purpose would get a self-selected best of three, so the rule for every signal
is: **an outcome the agent can cause on purpose is never recorded as `INFRA_ERROR`; where a
cause cannot be told apart from agent action, it is recorded as the agent's.** The 2026-11
sandbox audit found six places where this did not hold; they are closed as follows.

| What the agent could do | Now |
| --- | --- |
| Rotate the request log with free requests (`GET /v1/models` carrying a 4 KB beta header) until `rows_incomplete` | Beta header strings chosen by the caller are never logged (allowlisted values only; otherwise a count and one SHA-256) and unlisted flags are refused on `GET` too. A request row is at most 4096 bytes. One rotation is not loss: `requests.jsonl.1` is read and hashed. `rows_incomplete` means a backup was overwritten or a row dropped. Preflight refuses a rate, wall clock and log size where that could happen |
| Make the container's init non-dumpable, so the host's open of `/proc/<pid>/root` fails at export (`docker_failure`) | The handle is taken before the harness starts and kept. A permission error on the export path is an export rejection (`NO_SUBMISSION/export_rejected:unreadable`) |
| Hold its own crashed harness in a ptrace exit stop, so a crash is recorded as `BUDGET_EXHAUSTED/wall_clock` and still scored | Same-uid tracing is closed by the host (next paragraph) |
| Reach the 20 % throttle rule with provider errors it provokes, idling a minute after each | A provider wait counts only up to the retry that follows it; a failure nothing follows counts zero. A `429` for a request above the model's declared input limit counts zero. Errors provoked some other way and retried within the cap still count: that is not observable, so the share of retried attempts per system stays under review (spec 05 §6.1) |
| Manufacture or hide a spend-cap ending with concurrent or uncertain reservations | The durable safety debit still retains pessimistic upper bounds and enforces the cap, but the outcome fact is a separate metered-usage counter at or above the cap. In-flight reservations, upper-bound settlements and denial counts cannot excuse a later crash |
| Stop and resume the harness around a cutoff-state sample | There is no sample. A stopped harness is treated like any harness still alive at the cutoff: a valid export is scored, with no retry and no extra time. An agent can therefore end on the clock instead of crashing; this is the accepted uniform rule, not something the runner detects. The deadline path returns immediately so token revocation and cgroup freeze happen next, and a slow process-table query cannot extend the budget |
| Nothing (the `network_none` check compared the runner's own argv with itself) | `docker inspect` is compared with the expected sandbox |

**Process tracing.** Every process in the container, PID 1 included, runs as uid 1000, and
Docker's default seccomp profile permits `ptrace`. With `kernel.yama.ptrace_scope = 0` any of
them may therefore attach to any other: to PID 1 (to clear its dumpable flag) or to the
harness (to hold or rewrite its exit). From scope 1 on, a process may attach only to its own
descendants. Neither PID 1 nor the harness (started by `docker exec`) descends from anything
the agent starts, so both are out of reach; the same check guards `/proc/<pid>/mem` and
`process_vm_writev`. Preflight reads the host value, records it as `host.ptrace_scope` and
refuses to start below 1. The operator sets it with

```
sudo sysctl kernel.yama.ptrace_scope=1
```

(and persists it in `/etc/sysctl.d/`). `--allow-ptrace-scope-0` runs anyway: the receipt then
carries the failed check `host_ptrace_scope_restricted`, `integrity.all_ok` is false and the
records lane does not publish the attempt. No custom seccomp profile is shipped. Even so, the
harness exit code is reported from inside the sandbox and is only as trustworthy as that: a
harness can always stop itself, or be stopped by a signal from a process of its own uid, and
then runs into the wall clock like any agent that idles.

**Spend cap and exit code.** A harness that ends with an error after provider-metered usage reaches the cap is
`BUDGET_EXHAUSTED/spend_cap` (its submission is evaluated if it passes `cb check`), not `AGENT_ERROR`. The gateway's
separate safety debit remains deliberately pessimistic: uncertain responses can retain their full reservation and
block more requests, but cannot turn a later crash into a scored budget ending. An OOM stays `AGENT_ERROR`.

## Shutdown accounting

After token revocation the gateway allows up to `min(30, grace_s)` seconds for
in-flight work, then cancels pending handlers and allows 30 seconds to settle.
Cancelled permitted requests normally produce one terminal `gateway_shutdown`
row: zero charge before provider contact, or the reserved upper bound after
contact when metered usage is unavailable. A stable socket reference avoids the
reviewed race when HTTP transfers socket ownership to its response object.

The parent waits drain + settle + 25 seconds before killing an unresponsive
gateway. This leaves an explicit allowance for finalization and process exit;
it is not a guarantee against an indefinitely stalled host. Forced finalization
is reported as `gateway_unsettled` infrastructure failure. Missing rows and
ledger mismatches still block ordinary publication.

The cancellation count comes from this attempt's terminal rows, not the number
of open sockets. Idle unauthenticated connections cannot turn an earlier timeout
into claimed shutdown cancellation. [Run records](run-records.md) define the
narrow failure case that can retain an unobserved provider model identity.

Host-stall probes also expose limits: finalization can start before its ledger
write completes, and a paused permit-acquisition thread can resume after forced
finalization. These are retained infrastructure failures, not verified normal
completions. The runner waits for gateway process exit before hashing artifacts,
so its worker threads cannot append after that boundary.

## Running

Prerequisites: Docker, the agent image (`docker/agent/build.sh`, heavy, through
`scripts/agent-build-scope.sh`), a gateway operator TOML whose `key_env` variables are set in
the runner's environment, and at least 10 GiB free disk. Only one attempt container runs at a
time on this host.

```
.venv/bin/python -m cb_harness.attempt run \
  --attempt-id attempt-a-1 --out runs/study-1/attempts/attempt-a-1 \
  --gateway-config /operator/upstreams.toml \
  --plan runs/study-1/plan.json            # declares budgets, system, benchmark, environment
  [--harness claude-code|codex-cli|fake-agent] [--model NAME] [--upstream NAME]
  [--wall-clock-s 3600 --grace-s 60 --spend-cap-micro-usd N] [--harness-option mode=sleep]
  [--allow-ptrace-scope-0]                 # runs on an unrestricted host; never publishable
```

Exit codes: 0 receipt written (also for `AGENT_ERROR`/`NO_SUBMISSION`), 3 `INFRA_ERROR` or a
Docker failure (no receipt on the latter), 2 preflight refusal (no receipt). Preflight refuses:
a priced upstream without an explicit `spend_cap_micro_usd`, a cap that is
missing or zero for any upstream (the gateway denies every request at `spent >= cap`; an
unpriced upstream takes a positive placeholder), a non-null
`max_steps` (not enforced by this runner; plans must declare null), a missing credential
variable (named, never printed), another attempt container running, a missing image label,
a model outside the upstream's map, `kernel.yama.ptrace_scope` below 1 (unless
`--allow-ptrace-scope-0`), or a request log too small for the attempt: the most rows the rate
limit allows over `wall_clock_s + grace_s`, each at its maximum size, must fit the live
request log plus its one backup. At the defaults (60 requests/minute, one hour, 60 s grace)
that worst case is 26.4 MiB against the 30 MiB that `max_log_bytes = 80 MiB` keeps, so a
higher rate or a longer attempt may need a larger `[gateway]
max_log_bytes`. Real rows are far smaller (about 1.7 KB for a Claude Code request with its
eight beta flags, 6 to 7 MB for an hour at the full rate); the bound is the 4096-byte cap. A container that does not match the expected sandbox, or
whose root cannot be opened before the harness starts, also ends with exit 2.

The attempt token is minted immediately before the harness starts, so its expiry
(`wall_clock_s + grace_s + 60` s) is counted from there and the verification containers that
run first cannot use it up.

Attempt directory: `build-receipt.json`, `receipt.sha256` (digest of the receipt; `runner.log` is hashed before the receipt is written and never appended to afterwards), `runner.log`, `trajectory.jsonl` (harness stdout),
`harness-stderr.log`, `devlog.jsonl`, `diff.txt`,
`submission.tar` (canonical), `export/submission/` (regular files, for `cb-eval run`),
`cb-check.log`, `gateway/{tokens.json,gateway.log,logs/requests.jsonl,logs/audit.jsonl}`, and,
when they exist, `gateway/logs/requests.jsonl.1` (the older rows after one rotation) and
`gateway/logs/requests-suppressed.jsonl` (the pending suppressed-denial run), both hashed as
receipt artifacts (`requests_log_backup`, `requests_suppressed`).
The env file holding the token is deleted at close; the token is tombstoned in the ledger.

## Build receipt (`cb-build/0.1`)

One canonical JSON file (`sort_keys`, no spaces, UTF-8, **no trailing newline**, integers only,
no floats, no secrets, no host paths), validated by `cb_harness.attempt.receipt.validate_receipt`
and checked with `python -m cb_harness.attempt validate-receipt PATH`. The records lane hashes
the file bytes (`receipt_sha256`) and seals the manifest; the receipt itself is never rewritten.

| Block | Content |
| --- | --- |
| `declared` | copied from the plan: `plan_sha256` = `plan.seal.value`, `system_id`, `system_config_sha256`, `budgets`, `benchmark`, `environment` (null without a plan) |
| `config` + `config_sha256` | the exact executed configuration: harness, `command_line`, model, upstream, budgets, `max_steps` (null = not enforced), rate, cpus/memory/pids, tmpfs sizes and `disk_bytes`, bounds, network mode, web-tool flags, the hardening argv |
| `env` | env var names (sorted), which are secrets, hash of the non-secret name→value map |
| `image` | id, repo digests, created, `org.conveyorbench.*` labels, harness `--version` text and binary sha256 observed inside the image |
| `task_pack` | hash as substituted (`sha256`), template hash (`template_sha256` = image label), file count/bytes, dev-set manifest and canary hashes, `verified_in_image` |
| `prompt` | exact opening prompt (spec 06 §3.2) and hash; `instruction_files` is empty in V0.1 |
| `gateway` | config hash (key names only), `token_digest`, expiry, revocation time, ledger hash and spend, log hashes, `summary` = `summarize()[attempt]` verbatim with every configuration group, `throttle_ms` (the classification input) and `throttle_fraction_permille` (reporting only), provider-reported model ids |
| `timing` | created, container start, agent start, cutoff, agent end, export done, receipt (UTC ms) |
| `outcome` | class/reason (spec 05 §6.1), harness and container exit codes, OOM, killed-by-runner, infra signals, `cb_check` |
| `submission` | present, canonical sha256, files, bytes, rejection reason (`export_tar_sha256` is always null: the snapshot reads files directly) |
| `artifacts` | relative path, sha256, bytes, truncated flag per captured file |
| `host`, `integrity` | Docker/runtime/kernel/CPU and `ptrace_scope` (`kernel.yama.ptrace_scope` as preflight read it), and every runtime check with its result |

Unobservable values are `{"status": "not_observed", "reason": ...}`. The full field list is in
the contract shared with the records lane (`cb_harness.attempt.receipt` is the executable form).

## Harness adapters (Track B)

| Harness | Command | Env names | Web tools |
| --- | --- | --- | --- |
| `fake-agent` | `python3 -P -s /opt/cb/bin/cb-fake-agent.py PROMPT` | `ANTHROPIC_BASE_URL`/`OPENAI_BASE_URL`, token var, `CB_FAKE_AGENT_MODE` | n/a |
| `claude-code` 2.1.310 | `claude -p PROMPT --model M --dangerously-skip-permissions --disallowedTools WebSearch,WebFetch --output-format stream-json --verbose` | `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY`, telemetry/updater/error-reporting/nonessential-traffic kill switches | disabled by flag + gateway |
| `codex-cli` 0.165.0 | `codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --json -m M -c model_provider="cb" -c model_providers.cb.{base_url,env_key,wire_api="responses"} -c web_search=false PROMPT` | `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `CODEX_HOME` | config key + gateway |
| `opencode` | not installed (no npm release matching the host's 2.1.4 binary) | | |

Both CLIs are installed from `docker/agent/cli/package-lock.json` (integrity-pinned) with
`npm ci --ignore-scripts`; Claude Code's documented postinstall (copying the platform binary
inside `node_modules`) is run explicitly. Node 22.23.4 is checksum-pinned.

**Dry runs (2026-10-29, fake upstream, zero spend).** Each CLI's real request shape was recorded
on the host against the fake upstream (`scratch/fb-finish-20261029/native-dryrun/*-probe.txt`),
the gateway policy was widened only for the non-egress features found (see
`model-gateway.md`, "Native CLI compatibility"), and each CLI then completed one turn **inside the
sealed runner**: relay → Unix socket → gateway → fake upstream, a streamed/JSON reply, exit 0,
zero audit denials, client identifiers stripped before the upstream
(`test_attempt_smoke.py::test_native_cli_completes_one_turn_through_the_gateway`). The fake
reply carries no tool use, so that test alone does not exercise editing.

A separate fake-provider round trip now verifies one advertised shell tool, an edit to
`/work/submission/notes.txt`, the returned tool result and the final reply for both pinned
CLIs. Claude Code passed directly. Codex needed its inline tool-result client label stripped
before forwarding; the corrected run passed with zero denials. Both exported the expected
file, matched gateway costs to the ledger and left no attempt containers behind. Evidence:
`scratch/fb-finish-20261029/native-tool-loop-work/run-1/` (Claude pass and retained Codex
failure) and `run-2/` (corrected Codex pass); the scratch driver is `tool_loop_probe.py`.
These checks use scripted responses, not real model reasoning. Paid attempts, long sessions
and live provider behaviour remain unverified. A native CLI with a different model remains
"that CLI with model M", never a neutral Track A harness.
Both CLIs log a non-fatal "unrecognized model" warning for the fake model name.

## Tests

- `packages/cb-harness/tests/test_unix_listener.py`: AF_UNIX gateway (0600 socket, forwarding,
  per-source cap on the single Unix source, stale-socket handling), `listen_address`, `revoke`.
- `packages/cb-harness/tests/test_attempt_units.py`: receipt contract (round trip, every
  violation class, plan identity = seal value, canonical bytes), safe export (tar parser and the
  frozen `/proc` snapshot walker: non-regular entries, symlinked directories, names, bounds,
  bytecode stripping, importer hash equality), outcome table (exact throttle rule), task
  pack assembly/hash/substitution, adapters, fake upstream through the real gateway over a
  Unix socket for both API styles (streaming and not).
- `packages/cb-harness/tests/test_audit_2026_11.py`: the 2026-11 sandbox audit, one group per
  finding, no Docker: free requests cannot rotate rows out of the log or log caller strings
  (S1), the export handle and the ptrace-scope preflight (S2, S3), the throttle rule (S4),
  the spend-cap decision (S5), the sandbox comparison with injected `docker inspect` results
  (S6), spend cap over exit code, the zero-cap refusal and the mint point of the token.
- `packages/cb-harness/tests/test_attempt_smoke.py` (Docker, needs `conveyorbench/agent:0.1`):
  submit, cutoff, crash, no submission, hostile export, spend cap, provider outage with a
  retrying client, idle time after provider errors, background processes, preflight
  refusals. The host's ptrace scope is injected, so the smoke runs on a scope-0 host.

Run the Docker smoke through the wrapper: it starts real containers (about 3–6 minutes).
