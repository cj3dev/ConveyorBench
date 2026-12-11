"""Failing-first regressions for the Opus confirmation of 76a3628."""

import hashlib
import json
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import MAX_RESPONSE_IDS, TokenRegistry
from test_memory_http import UpstreamResponse

memory = memory_http.memory


def ledger(registry):
    return json.loads(registry.path.read_text())["tokens"]


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def priced_attempt(memory):
    prices = {
        "input": 3_000_000,
        "output": 15_000_000,
        "cache_read": 0,
        "cache_write": 3_750_000,
        "max_input_tokens": 200_000,
    }
    upstream = replace(memory.server.config.upstreams["u"], pricing={"mapped": prices})
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    token = memory.server.registry.mint(
        "pilot-01", "u", ["public"], 5_000_000, 200, {"burst": 1}, max_output_tokens=7
    )
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    return token, memory.server.registry.authenticate(token)


@pytest.mark.parametrize("authenticated", [False, True])
def test_eleven_denials_then_charged_504_equal_ledger(memory, authenticated):
    token, attempt = priced_attempt(memory)
    assert memory.run(credential=token)[0] == 200
    assert attempt.spent == 105
    for _ in range(11):
        assert memory.run(credential=token if authenticated else "nope")[0] == (429 if authenticated else 401)
    memory.monotonic[0] += 61  # restore the one-request burst without sleeping

    def timeout():
        raise TimeoutError("upstream stayed silent after send")

    memory.during_request = timeout
    code, _, _, row = memory.run(credential=token, body={"model": "public", "max_completion_tokens": 7})
    assert code == 504
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl")["pilot-01"]
    assert totals["cost_micro_usd"] == attempt.spent == 750_210
    assert row["denied_reason"] == "gateway_timeout" and row["cost_micro_usd"] == 750_105
    assert totals["requests"] == (13 if authenticated else 2)


@pytest.mark.parametrize(
    "fields",
    [
        {"attempt": "a", "cost_micro_usd": 0},
        {"cost_micro_usd": 0},
        {"cost_micro_usd": 7},
        {"input_tokens": 0},
        {"output_tokens": 4},
        {"cache_read_tokens": 1},
        {"cache_write_tokens": 0},
    ],
)
def test_sampler_never_drops_attempt_cost_or_usage(tmp_path, fields):
    log = Telemetry(tmp_path, denial_burst=1)
    for i in range(3):
        log.write({"denied_reason": "denied", "index": i, **fields}, source="same")
    retained = [
        json.loads(line) for path in tmp_path.glob("*.jsonl") for line in path.read_text().splitlines()
    ]
    assert [row["index"] for row in retained] == [0, 1, 2]


def test_expired_settlement_retains_final_spend_and_reserved_id(memory):
    registry = memory.server.registry
    attempt = registry.authenticate(memory.token)
    permit = registry.acquire(attempt, reserve=5000)
    memory.now[0] = 201
    registry.mint("maintenance", "u", ["public"], 100, 300, {})
    assert ledger(registry)[digest(memory.token)]["spent"] == 5000
    assert registry.release(permit, cost=1234)
    item = ledger(registry)[digest(memory.token)]
    assert item["spent"] == 1234 and item["tombstone"] is True
    assert registry.authenticate(memory.token) is None
    fresh = TokenRegistry(registry.path, clock=lambda: 201)
    with pytest.raises(ValueError, match="already registered"):
        fresh.mint("a", "u", ["public"], 100, 300, {})
    assert ledger(fresh)[digest(memory.token)]["spent"] == 1234


def test_offline_remint_refused_with_900000_in_flight(memory):
    registry = memory.server.registry
    token = registry.mint("pilot-01", "u", ["public"], 5_000_000, 200, {})
    permit = registry.acquire(registry.authenticate(token), reserve=900_000)
    memory.now[0] = 201
    offline = TokenRegistry(registry.path, clock=lambda: 201)
    with pytest.raises(ValueError, match="already registered"):
        offline.mint("pilot-01", "u", ["public"], 5_000_000, 300, {})
    assert registry.release(permit, response_ids=["resp_OLD_conversation"])
    fresh = TokenRegistry(registry.path, clock=lambda: 201)
    assert ledger(fresh)[digest(token)]["spent"] == 900_000


def test_expiry_preserves_multiple_permits_until_last_settlement(memory):
    registry = memory.server.registry
    # Both reservations must fit before expiry, then settle out of order.
    token = registry.mint("concurrent", "u", ["public"], 10_000, 200, {})
    attempt = registry.authenticate(token)
    first = registry.acquire(attempt, reserve=5000)
    second = registry.acquire(attempt, reserve=2000)
    memory.now[0] = 201
    assert registry.release(second, cost=11)
    assert ledger(registry)[digest(token)]["spent"] == 5011
    assert not ledger(registry)[digest(token)].get("tombstone")
    assert registry.release(first, cost=1234)
    assert ledger(registry)[digest(token)]["spent"] == attempt.spent == 1245
    assert ledger(registry)[digest(token)]["tombstone"] is True
    assert attempt.active == 0 and not registry.permits


@pytest.mark.parametrize("keep_old", [False, True])
def test_settlement_targets_token_identity_even_after_operator_edit(memory, keep_old):
    registry = memory.server.registry
    attempt = registry.authenticate(memory.token)
    permit = registry.acquire(attempt, reserve=900_000)
    data = ledger(registry)
    replacement = {**data[digest(memory.token)], "spent": 42, "response_ids": ["resp_NEW"]}
    if not keep_old:
        del data[digest(memory.token)]
    data[digest("replacement")] = replacement
    registry.path.write_text(json.dumps({"tokens": data}))
    assert registry.release(permit, cost=1234, response_ids=["resp_OLD_conversation"])
    stored = ledger(registry)
    assert stored[digest("replacement")]["spent"] == 42
    assert stored[digest("replacement")]["response_ids"] == ["resp_NEW"]
    assert stored[digest(memory.token)]["spent"] == 1234


def test_unauthenticated_flood_cannot_rotate_attempt_rows(tmp_path):
    log = Telemetry(tmp_path, max_bytes=16_384)
    for i in range(5):
        log.write(
            {"attempt": "a", "start_utc_ms": i, "cost_micro_usd": 3},
            audit={"attempt": "a", "reason": "policy"},
        )
    before = {name: (tmp_path / name).read_bytes() for name in ("requests.jsonl", "audit.jsonl")}
    for i in range(120):
        log.write(
            {"attempt": None, "denied_reason": "invalid_token", "source": str(i)},
            source=str(i),
            audit={"attempt": None, "reason": "invalid_token"},
        )
    assert all((tmp_path / name).read_bytes() == raw for name, raw in before.items())
    assert (tmp_path / "unauthenticated.jsonl.1").exists()
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= log.max_bytes
    assert summarize(tmp_path / "requests.jsonl")["a"]["cost_micro_usd"] == 15


@pytest.mark.parametrize("reference", ["previous_response_id", "item_reference", "inline_item"])
def test_accepted_request_refreshes_replayed_id_before_eviction(memory, reference):
    registry = memory.server.registry
    attempt = registry.authenticate(memory.token)
    permit = registry.acquire(attempt)
    registry.release(permit, cost=0, response_ids=[f"id-{i:05}" for i in range(MAX_RESPONSE_IDS)])
    body = {"model": "public"}
    if reference == "previous_response_id":
        body[reference] = "id-00000"
    else:
        body["input"] = [
            {"type": "item_reference", "id": "id-00000"}
            if reference == "item_reference"
            else {"type": "message", "id": "id-00000", "role": "assistant", "content": []}
        ]
    # A rejection still used an accepted request's reference; no new response IDs.
    memory.reply = UpstreamResponse(b'{"error":"rate limit"}', status=429)
    assert memory.run(body, target="/v1/responses")[0] == 429
    permit = registry.acquire(attempt)
    registry.release(permit, cost=0, response_ids=["new-id"])
    assert "id-00000" in attempt.response_ids and "id-00001" not in attempt.response_ids
    fresh = TokenRegistry(registry.path, clock=lambda: 100)
    assert list(fresh.authenticate(memory.token).response_ids) == list(attempt.response_ids)


def test_observed_response_id_is_refreshed_on_reuse(memory):
    registry = memory.server.registry
    attempt = registry.authenticate(memory.token)
    permit = registry.acquire(attempt)
    registry.release(permit, response_ids=[f"id-{i:05}" for i in range(MAX_RESPONSE_IDS)])
    permit = registry.acquire(attempt)
    registry.release(permit, response_ids=["id-00000"])
    permit = registry.acquire(attempt)
    registry.release(permit, response_ids=["new-id"])
    assert "id-00000" in attempt.response_ids and "id-00001" not in attempt.response_ids


def test_deleted_entry_in_flight_still_settles_and_logs(memory):
    token, attempt = priced_attempt(memory)
    registry = memory.server.registry

    def revoke():
        data = ledger(registry)
        del data[digest(token)]
        registry.path.write_text(json.dumps({"tokens": data}))

    memory.during_request = revoke
    code, _, _, row = memory.run(credential=token)
    assert code == 200 and row["cost_micro_usd"] == attempt.spent == 105
    assert ledger(registry)[digest(token)]["spent"] == 105
    assert registry.authenticate(token) is None  # settlement must not revive a revocation
    assert attempt.active == 0 and not registry.permits


def test_startup_removes_only_own_stale_ledger_copies(memory):
    registry = memory.server.registry
    stale = registry.path.with_name(registry.path.name + ".crashed1.tmp")
    stale.write_bytes(registry.path.read_bytes())
    unrelated = registry.path.with_name("other-ledger.crashed.tmp")
    unrelated.write_text("unrelated")
    fresh = TokenRegistry(registry.path, clock=lambda: 100)
    assert not stale.exists()
    assert unrelated.read_text() == "unrelated"
    assert fresh.authenticate(memory.token)
