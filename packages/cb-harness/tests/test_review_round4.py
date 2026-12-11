"""Failing-first regressions for Claude's a115552 re-check."""

import json
import os
import stat
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.__main__ import main
from cb_harness.gateway.server import GatewayServer
from cb_harness.gateway.telemetry import Telemetry, encoded, summarize
from cb_harness.gateway.tokens import TokenRegistry
from test_memory_http import MemorySocket, UpstreamResponse
from test_review_round2 import review_pricing

memory = memory_http.memory


def test_authentication_never_writes_and_caches_until_file_changes(memory, monkeypatch):
    registry = memory.server.registry
    before = registry.path.stat()
    assert registry.authenticate(memory.token)
    assert registry.authenticate("invalid") is None
    memory.now[0] = 200
    assert registry.authenticate(memory.token) is None
    assert registry.path.stat().st_mtime_ns == before.st_mtime_ns
    memory.now[0] = 100
    original = os.open

    def no_ledger_read(path, *args, **kwargs):
        assert os.fspath(path) != str(registry.path), "unchanged ledger was reread"
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", no_ledger_read)
        assert registry.authenticate(memory.token)
        assert registry.authenticate("invalid") is None
    offline = TokenRegistry(registry.path, clock=lambda: 100)
    token = offline.mint("offline", "u", ["public"], 100, 200, {})
    assert registry.authenticate(token).attempt_id == "offline"


@pytest.mark.parametrize("failure", ["dump", "fsync", "replace"])
def test_failed_atomic_write_preserves_previous_ledger(memory, monkeypatch, failure):
    registry = memory.server.registry
    previous = registry.path.read_bytes()

    def fail(*args, **kwargs):
        if failure == "dump":
            args[1].write("BROKEN")
        raise OSError("simulated disk failure")

    with monkeypatch.context() as patch:
        patch.setattr(json if failure == "dump" else os, failure, fail)
        with pytest.raises(OSError):
            registry.mint("new", "u", ["public"], 100, 200, {})
    assert registry.path.read_bytes() == previous
    assert TokenRegistry(registry.path, clock=lambda: 100).authenticate(memory.token)
    assert not list(registry.path.parent.glob("*.tmp"))


def test_atomic_ledger_uses_same_directory_separate_lock_and_sync_order(memory, monkeypatch):
    import fcntl

    registry = memory.server.registry
    events = []
    original_sync, original_replace, original_flock = os.fsync, os.replace, fcntl.flock

    def sync(fd):
        events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        original_sync(fd)

    def move(source, target):
        assert os.path.dirname(source) == str(registry.path.parent)
        assert os.fspath(target) == str(registry.path)
        events.append("replace")
        original_replace(source, target)

    def flock(fd, mode):
        assert os.readlink(f"/proc/self/fd/{fd}") == str(registry.path) + ".lock"
        return original_flock(fd, mode)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", move)
    monkeypatch.setattr(fcntl, "flock", flock)
    registry.mint("new", "u", ["public"], 100, 200, {})
    assert events == ["file", "replace", "directory"]


@pytest.mark.parametrize("raw", ["{", "", "[]", '{"tokens":[]}', '{"tokens":{"bad":{}}}'])
def test_corrupt_ledger_refuses_start_clearly(tmp_path, capsys, raw):
    config = tmp_path / "config.toml"
    config.write_text(
        '[upstreams.u]\napi_style="openai"\nbase_url="https://example.test"\nmodels={public="mapped"}\n'
    )
    ledger = tmp_path / "tokens.json"
    ledger.write_text(raw)
    assert (
        main(["serve", "--config", str(config), "--tokens", str(ledger), "--log-dir", str(tmp_path / "logs")])
        == 2
    )
    error = capsys.readouterr().err
    assert "corrupt token ledger" in error and "Traceback" not in error
    assert ledger.read_text() == raw


def test_mutation_tombstones_expired_attempts_and_bounds_ids(memory):
    registry = memory.server.registry
    registry.mint("expired", "u", ["public"], 100, 101, {})
    memory.now[0] = 102
    attempt = registry.authenticate(memory.token)
    permit = registry.acquire(attempt)
    registry.release(permit, cost=0, response_ids=[f"id-{i:05}" for i in range(6000)])
    items = json.loads(registry.path.read_bytes())["tokens"].values()
    expired = next(item for item in items if item["attempt_id"] == "expired")
    assert expired["tombstone"] and expired["spent"] == 0 and expired["response_ids"] == []
    assert len(attempt.response_ids) == 4096
    fresh = TokenRegistry(registry.path, clock=lambda: 102)
    assert len(fresh.authenticate(memory.token).response_ids) == 4096


def test_denial_rate_limit_is_per_source_and_emits_periodic_count(tmp_path):
    now = [0]
    log = Telemetry(tmp_path, denial_burst=2, denial_interval=10, clock=lambda: now[0])
    row = {"denied_reason": "invalid_token", "attempt": None}
    for _ in range(12):
        log.write(row, source="a", audit={"reason": "invalid_token"})
    log.write(row, source="b")
    path = tmp_path / "unauthenticated.jsonl"
    assert len(path.read_text().splitlines()) == 3
    now[0] = 10
    log.write({"attempt": "ok", "status": 200})
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["suppressed_count"] for r in rows if r.get("event") == "denials_suppressed"] == [10]
    assert len((tmp_path / "unauthenticated-audit.jsonl").read_text().splitlines()) == 2


def test_logs_rotate_with_total_cap_and_io_failure_never_stops_serving(memory, monkeypatch):
    log = Telemetry(memory.server.telemetry.directory, max_bytes=4096, denial_burst=100)
    memory.server.telemetry = log
    for i in range(100):
        log.write(
            {"denied_reason": "invalid_token", "index": i, "padding": "x" * 100}, audit={"reason": "bad"}
        )
    assert sum(p.stat().st_size for p in log.directory.iterdir()) <= 4096
    assert list(log.directory.glob("*.1"))
    original = os.open

    def full_disk(path, *args, **kwargs):
        if os.fspath(path).endswith(".jsonl"):
            raise OSError("disk full")
        return original(path, *args, **kwargs)

    # Keep the fixture's prior log readable even if rotation cannot open its successor.
    memory.run()
    monkeypatch.setattr(os, "open", full_disk)
    from cb_harness.gateway.server import Handler

    raw = f"GET /v1/models HTTP/1.1\r\nAuthorization: Bearer {memory.token}\r\n\r\n".encode()
    sock = MemorySocket(raw)
    Handler(sock, ("127.0.0.1", 1), memory.server)
    assert b"HTTP/1.1 200" in sock.output.getvalue()


def test_own_429_has_retry_after(memory):
    token = memory.server.registry.mint("rate", "u", ["public"], 100, 200, {"burst": 1})
    memory.run(credential=token)
    code, headers, _, _ = memory.run(credential=token)
    assert code == 429 and int(headers["Retry-After"]) >= 1


def test_connection_limits_admit_other_source_and_account_attempt(memory):
    from cb_harness.gateway.server import ConnectionLimits

    limits = ConnectionLimits(
        replace(
            memory.server.config, max_connections=8, max_preauth_per_source=2, max_connections_per_attempt=1
        )
    )
    idle = [MemorySocket(), MemorySocket()]
    assert all(limits.admit(sock, "hostile") is None for sock in idle)
    assert limits.admit(MemorySocket(), "hostile") == "source_connection_cap"
    authenticated = MemorySocket()
    assert limits.admit(authenticated, "other") is None
    attempt = memory.server.registry.authenticate(memory.token)
    assert limits.authenticate(authenticated, attempt) is None
    memory.server.connections = limits
    # Direct memory handlers bypass accept; the authenticated cap still applies.
    code, headers, _, row = memory.run()
    assert code == 429 and headers["Retry-After"] == "1"
    assert row["attempt"] == "a" and row["denied_reason"] == "attempt_connection_cap"
    assert not memory.requests
    assert attempt.credit == attempt.rate["burst"] - 1
    assert summarize([row])["a"]["gateway_429"] == 1
    totals = summarize([row], attempt_ends={"a": row["start_utc_ms"] + 1000})["a"]
    assert totals["throttle_ms"] == 0 and totals["gateway_limit_ms"] == 1000
    limits.release(authenticated)
    assert memory.run()[0] == 200
    for sock in idle:
        limits.release(sock)
    assert not limits.preauth and not limits.attempts


def test_accept_source_cap_without_thread_and_retry_after(memory):
    from cb_harness.gateway.server import ConnectionLimits

    memory.server.connections = ConnectionLimits(replace(memory.server.config, max_preauth_per_source=1))
    assert memory.server.connections.admit(MemorySocket(), "127.0.0.1") is None
    memory.server.shutdown_request = lambda sock: None
    client = MemorySocket()
    GatewayServer.process_request(memory.server, client, ("127.0.0.1", 1))
    assert b"source_connection_cap" in client.output.getvalue()
    assert b"Retry-After: 1" in client.output.getvalue()


@pytest.mark.parametrize("status", [408, 409, 451, 499, 503])
def test_uncertain_statuses_keep_reservation(memory, status):
    token, attempt = review_pricing(memory)
    memory.reply = UpstreamResponse(b'{"error":"proxy timeout"}', status=status)
    assert memory.run(credential=token)[3]["cost_micro_usd"] == attempt.spent == 750_750


@pytest.mark.parametrize("status", [408, 503])
@pytest.mark.parametrize(
    "style,provider,body,refund",
    [
        (
            "anthropic",
            "anthropic",
            {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
            True,
        ),
        ("anthropic", "anthropic", {"error": {"type": "overloaded_error"}}, False),
        (
            "openai",
            "openai",
            {
                "error": {
                    "type": "service_unavailable_error",
                    "code": "server_is_overloaded",
                    "message": "The server is overloaded or not ready yet.",
                }
            },
            True,
        ),
        (
            "openai",
            "aggregator",
            {
                "error": {
                    "type": "service_unavailable_error",
                    "code": "server_is_overloaded",
                    "message": "The server is overloaded or not ready yet.",
                }
            },
            False,
        ),
        ("openai", "openai", {"error": {"message": "proxy overloaded"}}, False),
    ],
)
def test_overload_refund_requires_provider_documented_body(memory, status, style, provider, body, refund):
    token, attempt = review_pricing(memory)
    upstream = replace(memory.server.config.upstreams["u"], api_style=style, provider=provider)
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    memory.reply = UpstreamResponse(encoded(body), status=status)
    row = memory.run(
        credential=token, target="/v1/messages" if style == "anthropic" else "/v1/chat/completions"
    )[3]
    assert row["cost_micro_usd"] == attempt.spent == (0 if refund else 750_750)


def test_upstream_refund_set_configurable(memory):
    token, attempt = review_pricing(memory)
    upstream = replace(memory.server.config.upstreams["u"], refund_statuses=frozenset({409}))
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    for status in (400, 503):
        memory.reply = UpstreamResponse(b"{}", status=status)
        assert memory.run(credential=token)[3]["cost_micro_usd"] == 750_750
    memory.reply = UpstreamResponse(b"{}", status=409)
    assert memory.run(credential=token)[3]["cost_micro_usd"] == 0
    assert attempt.spent == 1_501_500


@pytest.mark.parametrize("tokens", [800, 4096])
def test_logprobs_denied_before_upstream_or_reservation(memory, tokens):
    token, attempt = review_pricing(memory)
    # The review's otherwise valid response would exceed the structural budget.
    entry = {"token": "x", "logprob": -0.5, "bytes": [120]}
    output = {**entry, "top_logprobs": [entry] * 20}
    memory.reply = UpstreamResponse(
        encoded(
            {
                "choices": [{"logprobs": {"content": [output] * tokens}}],
                "model": "mapped",
                "usage": {"prompt_tokens": 10, "completion_tokens": tokens},
            }
        )
    )
    code, _, _, row = memory.run(
        {"model": "public", "logprobs": True, "top_logprobs": 20, "max_completion_tokens": tokens},
        credential=token,
    )
    assert code == 403 and row["denied_reason"] == "request_key"
    assert not memory.requests and attempt.spent == 0


@pytest.mark.parametrize("case", ["redaction", "separator"])
def test_beta_budget_includes_redaction_and_separator(memory, case):
    # Encoded list fits only if the respective budget term is wrongly removed.
    # Only allowlisted values are logged at all (2026-11 audit S1), within MAX_BETA_LOG_BYTES = 1024.
    if case == "redaction":
        memory.server.telemetry.secrets = (b"k",)
        values = ["k" * 103]
    else:
        values = ["a" * 508, "b" * 510]
    memory.server.config = replace(memory.server.config, beta_allowlist=tuple(values))
    _, _, _, row = memory.run(headers={"openai-beta": ",".join(values)})
    assert len(encoded(row["beta_values"])) <= 1024
    assert row["beta_values"] == ([] if case == "redaction" else values[:1])
    assert row["beta_values_dropped"] == 1


def test_existing_oversized_logs_are_bounded_on_restart(tmp_path):
    for name in ("requests.jsonl", "requests.jsonl.1", "audit.jsonl", "audit.jsonl.1"):
        (tmp_path / name).write_bytes(b"x" * 5000)
    Telemetry(tmp_path, max_bytes=4096)
    assert sum(p.stat().st_size for p in tmp_path.iterdir() if ".archive." not in p.name) <= 4096


@pytest.mark.parametrize("phase", ["reservation", "settlement"])
def test_ledger_io_failure_fails_closed_releases_slots_and_keeps_readable_debit(memory, monkeypatch, phase):
    token, attempt = review_pricing(memory)
    registry = memory.server.registry
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    original = os.replace

    def full_disk(source, target):
        if os.fspath(target) == str(registry.path) and (phase == "reservation" or memory.requests):
            raise OSError("disk full")
        return original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", full_disk)
        code, _, _, row = memory.run(credential=token)
    assert code == (503 if phase == "reservation" else 200)
    assert row["denied_reason"] == "registry_unavailable"
    assert len(memory.requests) == (0 if phase == "reservation" else 1)
    assert attempt.blocked and attempt.active == 0 and not registry.permits
    assert TokenRegistry(registry.path, clock=lambda: 100).authenticate(token).spent == (
        0 if phase == "reservation" else 750_750
    )
    assert memory.run(credential=token)[0] == 429


def test_failed_directory_sync_leaves_readable_ledger(memory, monkeypatch):
    registry = memory.server.registry
    original = os.fsync

    def fail(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory fsync failed")
        return original(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        with pytest.raises(OSError):
            registry.mint("new", "u", ["public"], 100, 200, {})
    assert TokenRegistry(registry.path, clock=lambda: 100).authenticate(memory.token)


@pytest.mark.parametrize(
    "body",
    [
        b'{"error":{"type":"service_unavailable_error","code":"server_is_overloaded","message":"busy"}',
        b"<html>overloaded</html>",
    ],
)
def test_incomplete_or_non_json_overload_keeps_reservation(memory, body):
    token, attempt = review_pricing(memory)
    upstream = replace(memory.server.config.upstreams["u"], provider="openai")
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    memory.reply = UpstreamResponse(body, status=503)
    assert memory.run(credential=token)[3]["cost_micro_usd"] == attempt.spent == 750_750


def test_refund_set_loaded_and_408_503_cannot_bypass_body_rule(tmp_path, memory):
    from cb_harness.gateway.config import load_config

    path = tmp_path / "config.toml"
    path.write_text(
        '[upstreams.u]\napi_style="openai"\nbase_url="https://example.test"\nmodels={public="mapped"}\nrefund_statuses=[408,409,503]\n'
    )
    config = load_config(path)
    assert config.upstreams["u"].refund_statuses == {408, 409, 503}
    token, attempt = review_pricing(memory)
    memory.server.config = replace(
        memory.server.config,
        upstreams={
            "u": replace(
                memory.server.config.upstreams["u"], refund_statuses=config.upstreams["u"].refund_statuses
            )
        },
    )
    for status in (408, 503):
        memory.reply = UpstreamResponse(b"{}", status=status)
        assert memory.run(credential=token)[3]["cost_micro_usd"] == 750_750
    assert attempt.spent == 1_501_500


def test_default_accept_caps_five_idle_sockets_from_one_source(memory, monkeypatch):
    from http.server import ThreadingHTTPServer

    accepted = []
    monkeypatch.setattr(ThreadingHTTPServer, "__init__", lambda *args: None)
    monkeypatch.setattr(
        ThreadingHTTPServer, "process_request", lambda self, sock, address: accepted.append(sock)
    )
    gateway = GatewayServer(
        ("127.0.0.1", 0), memory.server.config, memory.server.registry, memory.server.telemetry
    )
    gateway.shutdown_request = lambda sock: None
    sockets = [MemorySocket() for _ in range(5)]
    for sock in sockets:
        gateway.process_request(sock, ("127.0.0.1", 1234))
    assert len(accepted) == 4
    assert b"source_connection_cap" in sockets[-1].output.getvalue()


def test_response_id_cap_evicts_the_oldest_not_by_sort_order(memory):
    """Coordinator review of round 4: the cap kept the lexicographically largest ids, so a recent id that sorts low
    was evicted and a later previous_response_id reference to it would be denied."""
    registry = memory.server.registry
    attempt = registry.authenticate(memory.token)
    for batch in range(3):
        permit = registry.acquire(attempt)
        registry.release(permit, cost=0, response_ids=[f"z-old-{batch}-{i:05}" for i in range(2000)])
    permit = registry.acquire(attempt)
    registry.release(permit, cost=0, response_ids=["a-most-recent"])
    assert "a-most-recent" in attempt.response_ids  # sorts first, but it is the newest
    assert "z-old-0-00000" not in attempt.response_ids  # the oldest id is the one evicted
    assert len(attempt.response_ids) == 4096

    fresh = TokenRegistry(registry.path, clock=registry.clock)
    assert "a-most-recent" in fresh.authenticate(memory.token).response_ids
