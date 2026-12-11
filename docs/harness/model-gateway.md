# ConveyorBench model gateway

The gateway is the agent sandbox's inference boundary. It runs outside the sandbox,
holds provider credentials, and exposes a small inference API authenticated by
random per-attempt tokens. The sandbox network must separately prevent all direct
internet, host, evaluator and other-attempt access (M6 orchestration lane).

```mermaid
flowchart LR
    A[Agent sandbox: attempt token] --> G[Gateway: policy, limits, metadata audit]
    G --> P[Configured provider or aggregator]
    G --> S[Configured self-hosted inference server]
    G --> L[Operator-only token registry and JSONL logs]
```

An inference endpoint can still receive everything the agent puts in its prompt.
The gateway restricts destinations and provider capabilities; it cannot prevent
an agent from including its visible task data in an authorized inference call.
Real keys and other attempts' data must never be present in the sandbox.

## V0.1 operating limits

**Run one attempt per gateway and use one fresh ledger per run. Agents must run
in sandboxes with their own network namespace**, with gateway traffic presented through a trusted source
address for each sandbox. Per-source connection caps assume one source address
per client. Host processes that can choose many source addresses can fill the
global connection cap: the round-4 Opus confirmation held four idle sockets on
each of 127.0.0.2–9, occupying all 32 slots; a victim received
`global_connection_cap` on **34 of 40** requests. Connection eviction and grouping
loopback aliases are deferred beyond this round. Separate unauthenticated logs
prevent that traffic from rotating away attempt rows, but do not fix slot starvation.

The ledger is still reread and rewritten twice per request under one global lock,
including zero-reserve requests. The confirmation measured a **5.1 MB** ledger
with **22 attempts × 4,096 response IDs**: about **296 ms per request** (two lock
holds) and **3.4 requests/s** gateway-wide. Concurrent authentication took a median
**245 ms**, maximum **678 ms**, versus under **1 ms** when idle. These are the
reviewer's host measurements, not a new benchmark here. Per-attempt locks and
ledger-write optimization are deferred. Per-token accounting stays isolated in
the ledger with several configured attempts. Telemetry samples cost-free local
denials per attempt and preserves every cost/usage row from sampling; the flood
regressions retain both attempts' ledger-equivalent totals. Request logs still
share a rotation budget: one rotation keeps every row, a second one replaces the
backup and summaries then flag incomplete rows. The sealed runner refuses a rate
and duration whose worst case could get that far; for a gateway run by hand,
export run records before retention is exhausted. The operating restriction also
concerns availability and throughput. Operator edits to `blocked`/`spent` for
already-loaded attempts can still be overwritten; stop the gateway before
reconciling those fields.

## Start and mint

Install the existing uv workspace with `uv sync --offline` on the operator host.
Copy and reduce
`packages/cb-harness/src/cb_harness/gateway/upstreams.example.toml` to the upstreams
needed for this run. Use an operator-owned directory outside the sandbox for the
config, registry and logs. The registry and logs are created with mode 0600;
registry symlinks are refused. Run one gateway process per registry. Never mount
these files or the real provider-key environment into an agent. Use a new ledger
path and log directory for each run; archive the completed ledger and logs together.

Supply real keys through the gateway process environment using your operator
secret manager. There is no key command-line option. All nonempty `key_env` names
must resolve to a nonempty environment variable at startup. No key values are
printed, including configuration errors. `mint` also validates config and needs
that environment. Its sole stdout line is the **attempt token**; capture it securely
and pass only that token to the agent. Do not record the mint output in task logs.

```sh
python -m cb_harness.gateway mint \
  --config /operator/upstreams.toml --tokens /operator/tokens.json \
  --attempt-id pilot-01 --upstream openai --models benchmark-model \
  --spend-cap-micro-usd 10000000 --expires-at 1792713600 \
  --requests-per-minute 60 --burst 10 --max-concurrent 2

python -m cb_harness.gateway serve \
  --config /operator/upstreams.toml --tokens /operator/tokens.json \
  --log-dir /operator/logs --listen 127.0.0.1:8080

python -m cb_harness.gateway summarize /operator/logs/requests.jsonl \
  --attempt-ends /operator/attempt-ends.json
```

Replace expiry with a future UTC epoch second. `attempt-ends.json` maps attempt IDs
to UTC epoch **milliseconds**. Servers run in the foreground; this lane starts no
persistent service. Default listen is `127.0.0.1:8080`. Any non-loopback IPv4 bind,
including `0.0.0.0`, requires `--allow-all-interfaces`; firewall access to the intended
sandbox network. IPv6 listening supports `::1` (use `[::1]:8080`). TLS termination
for a remote client-facing gateway belongs to deployment, outside this lane.

**Unix socket listener (sealed attempts).** `--listen unix:/absolute/path` (under 100
bytes) binds an `AF_UNIX` socket, mode 0600, and removes it on exit; a stale socket file
at the path is replaced, any other file refuses to start. All clients share the single
per-source bucket `unix`, which matches the one-attempt-per-gateway rule. The sealed
attempt runner (`docs/harness/attempt-runner.md`) mounts the socket's 0700 directory
read-only into a `--network none` container, where a loopback relay fronts it.

**Revocation.** `python -m cb_harness.gateway revoke --tokens LEDGER --attempt-id ID`
tombstones every token of the attempt: new authentication fails from the next request,
an in-flight request still settles, identity and spend stay in the ledger. Exit 1 means
the attempt was unknown.

## Configuration reference

Each `[upstreams.NAME]` has:

| Field | Meaning |
| --- | --- |
| `api_style` | `anthropic` or `openai`; selects routes and upstream auth header |
| `base_url` | Trusted fixed HTTP(S) endpoint, optionally with a prefix; no userinfo, query or fragment |
| `key_env` | Environment variable **name**, or `""` for an unauthenticated endpoint |
| `models` table | Public model name to upstream model ID; an attempt further restricts public names |
| `pricing.MODEL` tables | Optional per-upstream-model tables, each with `input`, `output`, `cache_read`, `cache_write` integer micro-USD per million tokens and a positive `max_input_tokens` context bound. Flat legacy pricing is rejected; unpriced models on a priced upstream are denied |
| `timeouts` table | Positive integer seconds: `connect=10`, `first_byte=120`, `idle=60`, `total=600` |
| `ca_file` | Optional PEM trust bundle; otherwise system default TLS verification |
| `allow_insecure_http` | Default false. Plain HTTP additionally requires literal loopback, RFC1918 IPv4, ULA IPv6, or `localhost` |
| `provider` | Operator-recorded actual provider; exactly `openai` or `anthropic` enables the corresponding overload-body recognition below. Unknown/aggregated formats retain reservations. Include routing details in the run manifest |
| `refund_statuses` | Per-upstream array, default `[400,401,403,404,413,422,429,529]`; operator-reviewed error statuses (400–599). 408/503 always require a recognized complete overload body, even if listed |
| `self_hosted` table | Self-hosted identity and settings described below; forces measured API cost to null |

An endpoint ending in `/v1` receives the incoming route without a second `/v1`.
For example, `/api/v1` plus `/v1/chat/completions` becomes
`/api/v1/chat/completions`. A base URL without `/v1` receives the entire inference
route. Client targets, Host headers and request bodies cannot change this endpoint.
Redirects are rejected, never followed; environment proxy variables are unused.
Only TLS-verified HTTPS can target public addresses. Private HTTP names other than
`localhost` are refused to avoid a DNS resolution/rebinding ambiguity.

`[gateway]` settings:

| Field | Default |
| --- | --- |
| `max_body_bytes` | 16777216 (16 MiB) |
| `max_response_bytes` | 67108864 (64 MiB), counted before credential redaction |
| `max_nonstream_response_bytes` | 8388608 (8 MiB); non-stream responses use the smaller of this and `max_response_bytes` |
| `max_depth` | 64, hard maximum 128 |
| `max_connections` | 32 including clients still reading headers |
| `max_preauth_per_source` | 4 header readers per source IP; released immediately on authentication |
| `max_connections_per_attempt` | 4 authenticated connections, enforced before reading the request body |
| `max_log_bytes` | 83886080 (80 MiB) across current/backup request and audit logs; startup archives and the pending suppression snapshot are additional storage |
| `denial_log_burst` | 10 cost-free local denial rows per attempt, or per source when unauthenticated, per interval |
| `denial_log_interval` | 60 seconds; attempt counts persist immediately; unauthenticated counts emit on first traffic after the interval |
| `header_timeout` | 10 seconds, absolute header deadline |
| `anthropic_tool_types` | `["custom"]`; absent Anthropic tool type is also allowed |
| `openai_tool_types` | `["function", "custom"]`; e.g. add `local_shell` only after verifying it is executed inside the sandbox |
| `strict_beta_allowlist` | true; disabling it is rejected |
| `beta_allowlist` | `[]`; only reviewed values on the API style’s own beta header can forward |

Tool settings can restrict the built-in client-tool allowlists; only Responses
can opt into the known client `local_shell` type. Chat accepts function tools;
Anthropic accepts absent/custom tool types. Unknown types cannot be enabled.
Every request independently checks model membership, server features,
remote image/file references, response-ID ownership, body framing and beta values.
A public model map restricts spelling, not model output semantics. Self-hosted and
aggregator servers must honor their declared inference-only contract.

## Routes, headers and failures

| Method / path | Upstream API style |
| --- | --- |
| POST `/v1/messages` | Anthropic |
| POST `/v1/messages/count_tokens` | Anthropic |
| POST `/v1/chat/completions` | OpenAI |
| POST `/v1/responses` | OpenAI |
| GET `/v1/models` | Local response containing only this attempt's allowed public names |

Every other route/method returns 403 with an audit reason. Absolute-form targets,
encoded paths, mixed case, traversal, backslashes, repeated slashes, query strings
and fragments are denied. An attempt is bound to one upstream/API style; styles
are not translated. Caller auth is consumed locally; exactly one Bearer token or
`x-api-key` attempt token is required. Unknown/expired tokens return 401.

Request headers forwarded: content-type, accept, anthropic-version, the route’s
own allowlisted beta header, user-agent and idempotency-key. Idempotency keys are
deterministically HMAC-scoped to the
attempt to prevent cross-attempt provider-cache collisions. Host and provider auth
are generated locally; compression is disabled. Response headers forwarded:
content-type, retry-after, request-id/x-request-id, and recognized provider
rate-limit headers. Caller routing/auth headers and upstream cookies, locations
and auth headers cannot cross. Error messages contain `cb-gateway: denied: CODE`
in the API style's error object. Provider 429/5xx responses pass through with
retry-after and have `upstream_status`; local throttles are separate 429s with a
reason code and `Retry-After: 1`. Redirect/connection/TLS failures become 502, upstream timeouts 504.

Requests need one valid Content-Length, JSON object body and valid UTF-8; request
Transfer-Encoding, duplicate framing, duplicate JSON keys, nonfinite numbers and
excessive nesting are refused. Raw body bytes are capped before scanning or
reading an oversized declared body. Cumulative decoded string bytes (including
keys) are capped at `max_body_bytes`. A pre-decode limit of 200,000 structural tokens
(bounds on objects, arrays, separators) also rejects excessively flat JSON. Tools/features are **denied**, never stripped.
Anthropic URL/file sources and server tool history, OpenAI URL/file references,
stored prompts/conversations, background mode, MCP and containers are blocked.
Inline data URLs/base64 and client-executed tools remain available. Each route
has a top-level key allowlist and each API style has content/tool type allowlists,
including nested tool-result content. Unknown keys, metadata, service tiers and
server-tool `include` values are denied. The only allowed Responses include is
`reasoning.encrypted_content`, for stateless reasoning replay. Chat `logprobs` and
`top_logprobs` are unsupported and denied (even when false/zero), before reservation
or upstream contact. This prevents otherwise valid 800- or 4,096-token top-20
logprobs output from exceeding the response structural budget after billing.

OpenAI requests always forward `store:false`. Successful response and output-item
IDs (including SSE output items) are recorded and may be used only by the owning
attempt, whether in `previous_response_id`, `item_reference`, or an inline input
item’s `id`. Stateless providers may reject reference-only continuations; clients
should replay full owned items. Native CLI compatibility remains an M6 check.
A bounded 4096-ID registry evicts older IDs in sorted order and fails
closed if an evicted ID is later reused.

SSE events are forwarded as they arrive, without waiting for completion. OpenAI
chat streams always request usage. Each SSE event is limited to 1 MiB.
A failure after SSE headers closes the stream and is recorded; its already-sent
HTTP status cannot change to 502/504. Such streams may lack final usage. Nonstream
responses are buffered up to the separate 8 MiB default non-stream cap so an
overflow can return 502. Oversized declared Content-Length is refused before
reading; other bodies stop after at most cap + 1 bytes. Operators can configure
the cap, accounting for concurrent requests and JSON/redaction copies in memory.
Success JSON and SSE metadata are scanned before JSON decoding with the same
200,000 structural-token and configured depth limits as requests (default 64).
Excess complexity returns 502 for buffered responses or closes an already-started
stream, retaining the reservation. Quoted text does not consume the structural
budget. UTF-8/16/32 bodies supported by the stdlib decoder are scanned as decoded
text so encoding cannot bypass the limits; only a bounded text copy precedes the scan.
After a client write failure the gateway drains upstream to collect final usage,
under the same response-byte, event-size, idle and absolute total deadlines.
Provider key strings are redacted from allowed response headers and body/events
as an extra defense against an upstream echoing its credentials.

Per-attempt rate is a token bucket (`requests_per_minute`, `burst`), plus an active
request cap. Each authenticated request consumes one rate credit before route,
body or feature policy checks, including denied requests and the local models
endpoint. Rate-exhausted requests skip beta collection and log empty beta metadata.
Authenticated connection slots are acquired before body reads; inference concurrency
and spend are acquired only when policy succeeds. Per-source pre-authentication and
global caps are taken before a handler thread starts. Known-attempt connection
denials retain that attempt ID and count as gateway throttling; early accept
denials cannot identify an attempt. Shared source IPs share the pre-authentication
cap; deploy separate trusted ingress/source addresses for isolation between tenants.
Header, body and upstream deadlines release connections; one request per client connection avoids framing reuse. Headers must
be complete CRLF-CRLF blocks before authentication or dispatch. EOF before the
terminator returns 400; the monotonic deadline returns 408, independently of timer
callback scheduling. Header blocks and lines are bounded to 64 KiB and 100 lines.

Mint accepts `--max-output-tokens` (default 4096), saved per attempt. The gateway
injects an output bound when absent, clamps it to that maximum, rejects ambiguous
bounds and `n != 1`, and bounds explicit Anthropic thinking within the output cap.
Reasoning tokens count within this output allowance. Pricing is per exact rewritten
model; service-tier selection is denied. Each table must describe the upstream’s
actual default tier and its maximum possible input context, including expanded
stored references and multimodal input. Missing/incorrect operator prices or a
provider violating these bounds cannot be independently corrected by the gateway.

Before forwarding, a locked reservation debits and fsyncs the pessimistic cost:
`max(serialized_request_bytes, max_input_tokens) * max(input, cache_read, cache_write) + capped_output_tokens * output`, rounded up from million-token rates. Acquiring
is denied when already-debited spend reaches the cap. Thus the sum of settled and
in-flight charges can cross the cap by at most one configured worst-case request,
regardless of completion order. Reservations survive process interruption/restart
once their durable write completes: a separate `tokens.json.lock` protects a
same-directory temporary write, file fsync, atomic `os.replace`, then directory
fsync. A failed pre-replace write leaves the previous ledger readable; a failed
directory fsync leaves a complete old/new ledger, with durability uncertain until
storage recovers. Upstream contact is refused if reservation persistence fails;
a settlement failure retains its durable debit and blocks the attempt in memory.
Corrupt ledgers refuse startup with `corrupt token ledger`; restore verified state,
never reset the ledger to erase uncertain spend. Authentication caches tokens,
re-reading when inode/size/mtime/ctime changes, and never writes or fsyncs. Startup
removes only this ledger's stale `tokens.json.XXXXXXXX.tmp` copies (exactly eight
characters from `a-z`, `0-9`, `_`, matching stdlib `mkstemp`) while holding the same
writer lock. Mutations retire expired attempts into tombstones retaining final
spend and their reserved attempt IDs; mint refuses an ID while its tombstone
exists. Conversation IDs are discarded on retirement. Locally active permits,
including a settling permit, survive until settlement is persisted. Settlements
match the original token digest, never just an attempt ID. If an operator deletes
an entry in flight, settlement restores its accounting as a revoked tombstone and
still logs the request; it cannot charge a replacement token. If an operator deletes
an in-flight entry and uses a separate offline registry to re-mint its attempt ID,
the two tokens remain separate ledger entries but their telemetry rows merge under
that attempt ID in `summarize()`. Do not edit/reuse IDs during a run. Stored response IDs
are bounded to 4096 per attempt, least recently used first. Accepted requests
refresh referenced IDs before forwarding, and settlement refreshes observed IDs;
the order survives restart. One serving process is supported. Tombstones are
retained indefinitely. The confirmation measured about **329 B per tombstone**:
2,000 tombstones made a **658 KB** ledger and about **216 ms of cumulative lock
time per request**. These are reviewer measurements, not a new benchmark here.
Use **one fresh ledger per run**; archive the completed ledger with its run records.
Do not remove tombstones from an active ledger to reclaim space or reuse IDs.

A unique permit releases concurrency once. Refund statuses are configured per
upstream, defaulting to **400, 401, 403, 404, 413, 422, 429, 529**. All other received
errors retain the reservation unless the operator explicitly configures them.
**408 and 503 always require a complete JSON overload body no larger than 16 KiB**:
`provider="anthropic"` plus API style `anthropic`, top-level `type="error"`, and
`error.type="overloaded_error"`; or `provider="openai"` plus API style `openai`,
`error.type="service_unavailable_error"` and `error.code="server_is_overloaded"`.
Both require a string `error.message`. These recognizers follow the provider's
[Anthropic error shape](https://platform.claude.com/docs/en/api/errors) and
[OpenAI overload code](https://developers.openai.com/api/docs/guides/error-codes).
Generic server-error prose, HTML, truncated bodies, unrecognized providers and
SSE error bodies retain the reservation. Error envelopes are inspected only to
classify overload; their usage/model/IDs never settle accounting. Connection failures
before attempting to send also refund because generation was never requested.
After sending starts, retain the worst-case reservation for unknown outcomes:
`request()`/`getresponse()` failures, reset after send, first-byte timeout, local
502/504, redirects, generic 500 errors, and proxy 502/504/524-type timeouts. The
provider may have generated and billed tokens even though no status arrived.
This conservatively includes partial-send failures whose outcome cannot be proved.
Error-body usage/model/IDs are ignored, regardless of settlement classification;
upstream status and throttle telemetry remain recorded. Contacted 2xx responses
with missing/partial usage or no terminal stream accounting also retain the
reservation; complete observed usage refunds the difference. A process interruption
retains its durable reservation because settlement did not run. Reconcile uncertain
charges with provider billing after the run.
The ledger separately accumulates provider-metered cost from complete usage. Attempt outcome classification uses
that metered counter, not the conservative safety debit: an uncertain upper-bound settlement can stop further
requests but cannot turn a later harness crash into `BUDGET_EXHAUSTED/spend_cap`.
Reported model mismatches or observed costs above the reservation block further
requests for that attempt; JSON returns 502 and an already-started stream closes.
Anthropic token counting acquires a zero-cost permit (no generation) and retains
rate/concurrency/budget gates. One registry supports one serving process plus
cooperating offline mint commands.

## Worked endpoint examples

The package TOML is a runnable configuration template after model IDs, credentials
and manifests are supplied. The following are **candidate endpoint configurations**;
no real provider or server was contacted in this lane. Verify exact version,
route availability and launch flags in M6 before accepting an entry.

| Source | Config `api_style` and example base URL | Routes to verify |
| --- | --- | --- |
| Anthropic | `anthropic`, `https://api.anthropic.com` | Messages and token counting |
| OpenAI | `openai`, `https://api.openai.com/v1` | Chat Completions and Responses, per chosen model |
| Aggregator | `openai`, `https://aggregator.example/api/v1` | Compatible inference routes; replace placeholder and record actual provider and routing pin |
| vLLM | `openai`, `http://127.0.0.1:8000/v1` | Chat Completions; Responses depends on server/version |
| SGLang | `openai`, `http://127.0.0.1:30000/v1` | Chat Completions; probe Responses separately |
| llama.cpp server | `openai`, `http://127.0.0.1:8081/v1` | Chat Completions; probe Responses separately |
| Ollama | `openai`, `http://127.0.0.1:11434/v1` | Chat Completions; probe Responses separately |
| LM Studio | `openai`, `http://127.0.0.1:1234/v1` | Chat Completions; probe Responses separately |
| TGI | `openai`, `http://127.0.0.1:8082/v1` | Chat Completions; probe Responses separately |

Ports are operator choices; the table is not a promise of server defaults or
universal Responses support. This gateway does not proxy native Ollama, LM Studio
or other vendor management APIs. OpenAI and Anthropic are distinct wire styles;
additional compatibility endpoints offered by a particular release require their
own verified upstream entry.

For an aggregator, `provider` must describe the actual inference provider and any
routing/quantization choice, not just the aggregator name. Prefer a pinned route;
if the provider cannot be observed, record that limitation in the run manifest.
No cross-provider fallback is performed by this gateway.

For each self-hosted entry copy the template's `self_hosted` table and replace:
`weights_id`, immutable `revision` (commit or file SHA-256), `quantization`,
`server_name`, `server_version`, `hardware` (accelerator type/count/memory),
`context_length`, and `sampling`. The operator is responsible for checking that the
revision is actually immutable and the hardware/settings are accurate. The loaded
config is the source for that part of the run manifest; the gateway does not yet
seal a full manifest. No model weights are downloaded here. API cost is null for
self-hosted runs; declared hourly hardware rates belong in a separately labelled
manifest field. Self-hosted upstreams have no metered API price, so the gateway's
per-attempt spend cap is inert for them when configured with a positive cap.
A zero cap denies every request through the shared budget gate; use a positive
placeholder cap for self-hosted attempts. Rate, concurrency, output-token and
request/response/time limits still apply. Operators must enforce the attempt's
wall-clock deadline externally, set token expiry and appropriate rate/concurrency
limits, and bound server CPU/GPU/memory and context/output limits. Hardware cost
or a hard total token/compute budget needs a separate server/orchestrator meter;
record those limits and the inert spend cap in the run manifest.

## Native CLI compatibility (probed 2026-10-29, fake upstream, zero spend)

What the pinned CLIs actually send was recorded against a fake upstream and the policy was
widened only for features that cannot reach anything outside the inference call
(`packages/cb-harness/tests/test_native_shapes.py` keeps the shapes as regression tests):

| Client | Accepted | Handling |
| --- | --- | --- |
| Claude Code 2.1.310 | `POST /v1/messages?beta=true` (exactly that query, Messages routes only) | query stripped before forwarding |
| | `metadata` (`user_id` = hashed user/account/session) | accepted and **stripped**, never forwarded or logged |
| | `context_management.edits[].type` = `clear_thinking_YYYYMMDD` / `clear_tool_uses_YYYYMMDD` | validated, forwarded |
| | `output_config.effort` | validated against the effort enum, forwarded, recorded as `reasoning_effort` provenance |
| | `thinking.display` ∈ updates/omitted/summarized | validated, forwarded |
| | beta flags `claude-code-20250219, interleaved-thinking-2025-05-14, thinking-token-count-2026-05-13, context-management-2025-06-27, mid-conversation-tool-changes-2026-07-01, advanced-tool-use-2025-11-20, effort-2025-11-24, thinking-display-updates-2026-08-18` | still operator-allowlisted per deployment (`beta_allowlist`); the sealed runner's fake-upstream config lists them |
| | `x-claude-code-session-id`, `x-app`, `x-stainless-*`, `anthropic-dangerous-direct-browser-access` headers | dropped (not in the forwarded header set) |
| Codex CLI 0.165.0 | `client_metadata` | accepted and **stripped** |
| | client ids (`msg_<uuid>`) on its own user/developer `message` items with inline content | bounded label, **stripped** before forwarding; ids on assistant/reasoning items and `item_reference` must still be ids this attempt received |
| | client ids (`fco_<uuid>`) on inline tool results | bounded label, **stripped** only on an allowed output item with inline `output` and a string `call_id`; the `id` on a `function_call` history item still must belong to this attempt's response ids |
| | `prompt_cache_key` (thread id) | bounded opaque label `[A-Za-z0-9._:-]{1,128}`, forwarded |
| | tool type `namespace` (local function tools grouped) | allowed when every member is a `function` tool; default `openai_tool_types` now includes it |
| | `originator`, `session-id`, `thread-id`, `x-codex-*`, `x-client-request-id` headers | dropped |

Still refused, unchanged: `mcp_servers`, `web_search_options`, server-side tool types, remote
`url`/`file_id` sources, `service_tier`, unknown top-level keys and unknown beta flags.

For a **formal StudyPlan attempt**, the token additionally carries the pinned harness profile.
The six published sampling/reasoning settings are compared exactly on generation requests, and
every other accepted inference knob is either fixed to the recorded native-client shape or rejected
before provider contact. Claude Code's zero-generation `/v1/messages/count_tokens` route is the
exception: it may omit generation-only settings, and its zero-cost provenance is overlaid with the
sealed attempt settings. Claude Code's formal generation profile requires its pinned context-management/display shape and
forbids `top_k`/stop overrides; Codex requires `parallel_tool_calls=true` and
`reasoning.summary=auto` and forbids text/truncation overrides; the fake harness forbids the
unbound knobs on every route (including Chat `seed`, penalties and response format). The denial
and attempted numeric value or text-value length stay in the audit log, while zero-cost provenance
uses the sealed configuration. Informal gateway development tokens retain the broader compatibility policy.

## Point Track A/B harnesses at the gateway

Every row below is **to verify in the M6 spike**, with the exact pinned product
version and published command line. These are integration candidates, not tested
adapters. Only the attempt token enters the sandbox. Disable native web tools and
third-party telemetry as specified in spec 06/07. Subscription logins that bypass
the gateway require the spec's weaker-mode labels and get no gateway throttle
retry entitlement.

| Harness / CLI | Candidate base URL and key configuration | M6 status |
| --- | --- | --- |
| Track A Harbor Terminus-2 / LiteLLM | Provider `api_base` at gateway `/v1` for OpenAI or gateway root for Anthropic; `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` = attempt token; verify LiteLLM's `OPENAI_API_BASE`/`ANTHROPIC_API_BASE` handling; `HARBOR_TELEMETRY=off` | to verify in the M6 spike |
| Track A mini-swe-agent | Pinned model configuration's `api_base` at gateway `/v1`, API key from `OPENAI_API_KEY`; verify whether that version honors `OPENAI_BASE_URL` or LiteLLM `OPENAI_API_BASE` | to verify in the M6 spike |
| Track B Claude Code | `ANTHROPIC_BASE_URL=http://gateway:8080`, `ANTHROPIC_API_KEY=ATTEMPT_TOKEN`; API-key mode | to verify in the M6 spike |
| Track B Codex | Custom provider `base_url="http://gateway:8080/v1"`, `env_key="OPENAI_API_KEY"`, `wire_api="responses"`, and selected public model; `OPENAI_API_KEY=ATTEMPT_TOKEN`; verify `OPENAI_BASE_URL` behavior if using the default provider | to verify in the M6 spike |
| Track B OpenCode | Chosen provider's `options.baseURL` at gateway `/v1` and `options.apiKey` from an attempt-token environment variable (candidate `OPENAI_API_KEY`); select public model | to verify in the M6 spike |

The gateway hostname is supplied by the sandbox network lane; loopback examples
are for host-side smoke tests. Do not enable a real provider key or direct vendor
endpoint as a fallback. Native features that need uploads, stored prompts,
conversations, background execution or server tools must be disabled or the run
must be labelled unsupported.

## Telemetry and throttle accounting

`requests.jsonl` has one completion line per retained, unsampled attempt request: UTC epoch ms start,
attempt, route, public requested/upstream-reported model, upstream registry name,
HTTP and upstream status, elapsed/first-byte ms, input/output/cache token counts,
integer micro-USD cost or null, output speed, denial reason and bytes in/out. It
also records the **allowlisted** beta values of the request (up to 32 distinct
values in encounter order, within a total 1024-byte encoded JSON-list budget
including escaping, brackets, separators and provider-secret redaction).
A beta string the operator did not allowlist is caller-chosen text and is never
logged: `beta_values_dropped` counts the distinct values omitted (unlisted, or
listed but over the budget) and `beta_values_dropped_sha256` is one SHA-256 over
their JSON encodings, each followed by a newline, in encounter order (null when
nothing was omitted). The beta allowlist is enforced on `GET /v1/models` as on
the POST routes. `input_over_declared_limit` says whether the forwarded body has
more bytes than the model's declared input limit (`pricing.MODEL.max_input_tokens`,
or `self_hosted.context_length`; null when the config states none), and the row
carries the accumulated cap overshoot. No row exceeds 4096 bytes: a row that
would is written with every string cut to 64 characters, lists emptied and
`row_compacted: true`, keeping its accounting fields. Completion rows also carry `request_id`,
`request_start_utc_ms` (permit acquisition; null for local denials),
`response_end_utc_ms` (upstream completion/failure, before settlement),
`provider_contacted`, `provider_transport_failure`, and normalized `retry_after_ms`.
Separate unsampled `event="request_start"` lines persist each permit-time start
immediately, before forwarding; they share `request_id` with the completion and
never add to request/cost/denial counts. Original `start_utc_ms` and `latency_ms`
still measure the whole handled request, including headers/body. Beta metadata is
computed only after authentication;
pre-authentication denials log an empty list and zero dropped values in a record
whose size is independent of the supplied headers. Values that do not fit are
omitted whole and counted once, even if repeated; later smaller values may fit.
Logging never truncates or changes the complete headers checked by policy.
No prompts, completions, raw paths or auth headers enter logs. Unknown requested
models are redacted in audit and represented as null in metadata. `audit.jsonl`
adds denial path/value excerpts, with string values replaced by type/length
summaries and excerpts bounded to 4 KiB. Rows without an attempt go to
`unauthenticated.jsonl` and `unauthenticated-audit.jsonl`, with their own rotation
budget. Startup removes crash leftovers only in this telemetry directory matching
`.suppressed-[a-z0-9_]{8}` (the exact temporary-file pattern); neighboring files,
other names and directories survive. Cost/usage rows (including zero values) and
all upstream responses are
never sampled; this includes unpriced provider timeouts/resets with no upstream
status. Local denials without cost/usage share a window **per attempt**,
independently of source address (default 10 rows/60 seconds). Excess individual
request/audit rows are replaced by `denials_suppressed` rows of that attempt with
exact `suppressed_count`, status/reason and first/last start times. One pending
consecutive run per attempt is atomically snapshotted on every suppression in
`requests-suppressed.jsonl`; it is visible to `summarize()` immediately, including
after restart. Acquiring a request permit closes the pending run before upstream
contact; a later unsampled completion, reason/status change or interval reset also
flushes the run into `requests.jsonl`. Run IDs prevent double counting if a process
stops between append and snapshot replacement. This metadata snapshot uses
additional space proportional to attempts with pending denials and is outside the
rotation cap. Keep it with the logs when exporting. Like request logs, it is
best-effort on storage failure; this is not a power-loss-durable accounting ledger.

Unauthenticated cost-free denials instead share a per-source window. First traffic
after each window emits a source `denials_suppressed` row in `unauthenticated.jsonl`;
tracking is bounded to 4096 sources plus an overflow bucket. Source suppression
counts are separate from attempt summaries. No idle background writer runs.
Each request/audit stream keeps one `.1` backup. Attempt streams have three
quarters of `max_log_bytes`, unauthenticated streams one quarter. Each attempt
file has 3/16 of the total cap (12 MiB at defaults); each unauthenticated file has
1/16 (4 MiB). These eight files together stay within the cap. Unauthenticated
traffic cannot rotate attempt files. At startup oversized current/backup files
are renamed to unique `.archive.<id>` files, never deleted; archives are outside
the active rotation cap and require operator retention management.

`summarize()` reads the current file, its `.1`, startup archives and the pending
attempt suppression snapshot. It counts suppressed requests/denials/429s exactly
and exposes `suppressed_denials` and `denied_by_reason` (denials per reason over
all of these sources, so a denial that only reached the suppression snapshot or
the backup still counts). One rotation is not loss: with the current file and its
`.1` both present every row is read. The writer creates `requests.incomplete`
at the moment rows are really lost (a rotation that replaces an existing `.1`,
a row that cannot be written even compacted, or a detected logging failure), and
that marker, or a startup archive, sets `rows_incomplete=true` for every visible
attempt. Malformed JSONL
lines are skipped and flagged. Storage failure can prevent even that marker;
telemetry is not a substitute for ledger recovery. The bounded logs can still
lose older charged rows through repeated rotation. Export before retention is
exhausted and stop the gateway before taking the final summary/snapshot. Use the
ledger's exact spend and reconcile any incomplete telemetry before official
reporting. Monitor disk capacity for ledger, archives and suppression snapshots
independently of active-log rotation.

`output_tokens_per_second_milli` is output tokens times 1,000,000 divided by integer
milliseconds from upstream headers to completion, with a 1 ms denominator floor.
Divide by 1000 for display in tokens/s. This includes streaming pauses; it is a
measured request throughput, not a GPU decoding benchmark. Missing usage produces
null token counts/speed, never estimated token counts. OpenAI cached input is a subset of
input; Anthropic cache read/write counts are separate input categories. Cost is
computed with integer arithmetic and rounded **up once per request** to micro-USD.
Unpriced and self-hosted requests have null cost. Priced 2xx responses use complete
observed usage only when the reported model matches; otherwise they retain their
pessimistic reservation charge. Definite rejections refund; uncertain failures
retain the full reservation under the rule above. Such charges are
budget accounting rather than measured provider invoices. Reconcile them with
provider billing after the run.

`summarize(log, attempt_ends=..., max_provider_wait_ms=60_000, ledger=...)`
groups by attempt. Its exact provider-throttle definition is:

- A provider-caused failure is an upstream 429 or 5xx, or a connection reset/close
  before any response **after contact**. Contact means
  the upstream connection (including TLS verification) succeeded and sending the inference
  request began. These transport failures carry `provider_contacted=true` and
  `provider_transport_failure=true`, even when gateway status is 502/504 or an SSE
  response has already begun. Connection refusal, DNS/connect/TLS failure before
  contact, downstream client failure, malformed provider protocol and gateway
  policy/accounting/size limits do not qualify by themselves.
- Every gateway-enforced first-byte, idle and total-time limit is a gateway limit,
  logged as `gateway_timeout` with
  `provider_transport_failure=false`. They contribute only to `gateway_limit_ms`,
  never `throttle_ms`, including a total deadline cutting an otherwise healthy
  stream. A total deadline takes precedence over a simultaneous provider timeout.
- In V0.1, failures inside a 200 response, such as a stream cut mid-way by EOF
  or incomplete framing, and provider error events inside a stream (including
  Anthropic overload events), do not count as provider waits.
- An upstream 429 for a request with `input_over_declared_limit=true` is not a
  provider wait: the caller chose a request beyond the model's declared limit.
  It is counted in `upstream_429_oversized` and contributes no interval.
- Each wait starts at that response's **end**, excluding response latency. It
  ends at the earliest subsequent same-attempt **forwarded request's permit-time start**
  (the retry), bounded by the explicit attempt end and by response end plus the cap.
  **A failure that no later permitted request follows contributes zero**: time spent
  idle after an error is the caller's own, not a wait on the provider. Requests which start while
  a failing response is still in flight do not truncate a later wait. Sampled or
  suppressed local denials have no permit and cannot hide or delay these starts;
  even an unfinished permitted request supplies its start boundary immediately.
  "Next request" means the next forwarded request; denied requests never end a wait.
- The cap is the provider's `Retry-After` bounded by `max_provider_wait_ms`, or
  the full maximum when the header is missing or invalid. The default maximum is 60 s;
  the operator can set a positive integer millisecond maximum in `summarize()`
  or with CLI `--max-provider-wait-ms`. Delta-seconds (including zero) and HTTP-date
  forms are accepted; dates are relative to response end and past dates mean zero.
- `throttle_ms` is the **union** of these intervals, so overlap counts once.
  Gateway-enforced 429 and gateway timeout intervals remain solely in
  `gateway_limit_ms`, retaining their separate
  start-to-next-completion-row-start/attempt-end accounting. They never
  contribute an interval to `throttle_ms`.

Supply `attempt_ends` as UTC epoch milliseconds. A terminal provider failure
contributes zero in every case; without an explicit end it also sets
`throttle_incomplete=true`, because a retry may still follow in a live log. Historical
rows without permit-time metadata fall back to original starts and response end
`start_utc_ms + latency_ms`, and provider waits are flagged incomplete. Historical
transport rows cannot prove contact and do not create a wait. Missing final ends
for gateway-limit runs independently set `gateway_limit_incomplete`. Use complete
logs and explicit attempt ends for official fairness reports.

An unsampled `request_start` event with no matching completion row in the same
attempt sets `rows_incomplete=true`, even without a ledger. This can indicate a
gateway killed mid-request; it also flags requests still in flight in a live summary.
Start events remain excluded from request and cost totals.

For cost reconciliation, pass a `TokenRegistry`, a durable ledger dictionary
(`{"tokens": ...}`), or a ledger path; the CLI accepts `--ledger PATH`. Each attempt
then reports `ledger_spend_micro_usd`, `cost_matches_ledger` and `cost_mismatch`.
Spend is summed by attempt ID across durable token entries, never taken from a
possibly stale authenticated-attempt object. Attempts present only in the ledger
are included with zero logged cost; a kill between settlement and logging is
therefore flagged even if it lost the first completion. Missing ledger identities
fail reconciliation when logged cost is known. Unpriced/self-hosted attempts
with null logged cost have null `cost_matches_ledger` and `cost_mismatch`, even
when a ledger supplies zero spend: there is no monetary accounting to reconcile.
Without a ledger all three ledger fields are null. Reconciliation reports
differences without replacing the logged cost. Stop serving before the final comparison to avoid a live settlement
race; matching cost alone does not establish complete throttle telemetry.

The existing spec 06 §3.4 sentence is unchanged: “An attempt with throttle time
(waits on 429 / 5xx with backoff) above 20 % of its budget is re-run as
`INFRA_ERROR`, because it measured provider capacity, not system capability.”
The round-8 operational clarification implemented here is: “For the 20 %
`INFRA_ERROR` rule, throttle time is the union of provider-caused waits from an
upstream 429/5xx response end or a reset/close before any response after contact,
until the earliest subsequent
forwarded request start, attempt end, or response end plus Retry-After bounded
by a configurable maximum (60 s by default, also used when missing or invalid);
gateway-enforced first-byte, idle and total limits are reported separately and never qualify for a retry.”

The 2026-11 sandbox audit (S4) narrowed that clarification, because an
`INFRA_ERROR` is retried and must not be something the agent can arrange: a wait
exists only if a forwarded request follows the failure (idle time after an error
counts zero, even with an attempt end), and an upstream 429 for a request above
the model's declared input limit creates no wait. The Daybreak/Mythos follow-up
also classifies every gateway-enforced response timeout as caller-attributable;
a deliberately silent request cannot manufacture provider throttle. What remains open is stated in
[attempt-runner.md](attempt-runner.md): provider errors provoked in some other
way and retried inside the cap are indistinguishable from an outage and count.
