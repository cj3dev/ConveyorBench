"""Gateway deadlines, interrupted rows and unpriced reconciliation regressions."""

import http.client
import json
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.config import Timeouts
from cb_harness.gateway.telemetry import Telemetry, summarize
from test_memory_http import Timer, UpstreamResponse
from test_review_round5 import priced_attempt

memory = memory_http.memory


def set_time(memory, elapsed):
    memory.now[0] = 100 + elapsed
    memory.monotonic[0] = 10 + elapsed


def test_formal_request_settings_are_enforced_before_upstream_contact(memory):
    token = memory.server.registry.mint(
        "pinned",
        "u",
        ["public"],
        100,
        200,
        {},
        request_settings={"reasoning_effort": "high"},
        request_profile="fake-agent",
    )
    status, _, _, denied = memory.run(
        {"model": "public", "reasoning_effort": "medium"}, credential=token
    )
    assert status == 403
    assert memory.requests == []
    assert denied["denied_reason"] == "settings_mismatch"
    assert denied["provenance"]["settings"]["reasoning_effort"] == "high"
    denied_summary = summarize([denied], attempt_ends={"pinned": 200_000})["pinned"]
    assert denied_summary["unattributed_requests"] == 0
    assert denied_summary["configurations"][0]["reasoning_effort"] == "high"
    status, _, _, row = memory.run(
        {"model": "public", "reasoning_effort": "high"}, credential=token
    )
    assert status == 200
    assert row["provenance"]["settings"]["reasoning_effort"] == "high"

    status, _, _, denied = memory.run(
        {"model": "public", "reasoning_effort": "high", "seed": 7}, credential=token
    )
    assert status == 403 and denied["denied_reason"] == "request_profile_mismatch"
    assert len(memory.requests) == 1

    status, _, _, denied = memory.run(
        {"model": "public", "reasoning_effort": "medium", "seed": 7}, credential=token
    )
    assert status == 403 and denied["denied_reason"] == "settings_mismatch"
    assert denied["provenance"]["settings"]["reasoning_effort"] == "high"
    assert len(memory.requests) == 1


def test_formal_claude_token_count_uses_sealed_settings_without_generation(memory):
    memory.server.config = replace(
        memory.server.config,
        upstreams={
            "u": replace(memory.server.config.upstreams["u"], api_style="anthropic")
        },
    )
    token = memory.server.registry.mint(
        "pinned",
        "u",
        ["public"],
        100,
        200,
        {},
        request_settings={"thinking_type": "enabled", "thinking_budget_tokens": 1024},
        request_profile="claude-code",
    )
    status, _, _, row = memory.run(
        {"model": "public", "messages": []},
        target="/v1/messages/count_tokens",
        credential=token,
    )
    assert status == 200 and row["denied_reason"] is None
    assert row["provenance"]["settings"]["thinking_type"] == "enabled"
    assert row["provenance"]["settings"]["thinking_budget_tokens"] == 1024


@pytest.mark.parametrize(
    "body,reason",
    [
        ({"model": "public", "unknown_knob": 1}, "request_key"),
        ({"model": "not-registered"}, "model_denied"),
    ],
)
def test_formal_prepermit_denial_is_known_zero_cost_not_unattributed(memory, body, reason):
    token = memory.server.registry.mint(
        "pinned",
        "u",
        ["public"],
        100,
        200,
        {},
        request_settings={"reasoning_effort": "unrequested"},
        request_profile="fake-agent",
    )
    status, _, _, row = memory.run(body, credential=token)
    assert status == 403 and row["denied_reason"] == reason
    totals = summarize([row], attempt_ends={"pinned": 200_000})["pinned"]
    assert totals["unattributed_requests"] == 0
    assert totals["configurations"][0]["cost_micro_usd"] == 0
    assert totals["configurations"][0]["reasoning_effort"] == "unrequested"


def test_formal_non_json_body_is_known_zero_cost_not_unattributed(memory):
    token = memory.server.registry.mint(
        "pinned",
        "u",
        ["public"],
        100,
        200,
        {},
        request_settings={"reasoning_effort": "unrequested"},
        request_profile="fake-agent",
    )
    payload = b"{"
    raw = (
        b"POST /v1/chat/completions HTTP/1.1\r\n"
        b"Host: gateway\r\n"
        + f"Authorization: Bearer {token}\r\n".encode()
        + b"Content-Type: application/json\r\n"
        + f"Content-Length: {len(payload)}\r\n\r\n".encode()
        + payload
    )
    status, _, _, row = memory.run(raw=raw)
    assert status == 400 and row["denied_reason"] == "invalid_json"
    totals = summarize([row], attempt_ends={"pinned": 200_000})["pinned"]
    assert totals["unattributed_requests"] == 0
    assert totals["configurations"][0]["cost_micro_usd"] == 0


def test_suppressed_formal_denials_retain_sealed_zero_cost_configuration(memory):
    token = memory.server.registry.mint(
        "pinned",
        "u",
        ["public"],
        100,
        200,
        {"requests_per_minute": 600, "burst": 20, "max_concurrent": 2},
        request_settings={"reasoning_effort": "unrequested"},
        request_profile="fake-agent",
    )
    for _ in range(12):  # default denial burst is 10; the final two are aggregated
        assert memory.run(
            {"model": "public", "unknown_knob": 1}, credential=token
        )[0] == 403
    totals = summarize(
        memory.server.telemetry.directory / "requests.jsonl",
        attempt_ends={"pinned": 200_000},
    )["pinned"]
    assert totals["requests"] == 12
    assert totals["suppressed_denials"] == 2
    assert totals["unattributed_requests"] == 0
    assert len(totals["configurations"]) == 1
    configuration = totals["configurations"][0]
    assert configuration["requests"] == 12
    assert configuration["cost_known_requests"] == 12
    assert configuration["cost_unknown_requests"] == 0
    assert configuration["cost_complete"] is True
    assert configuration["cost_micro_usd"] == 0


@pytest.mark.parametrize("read_error", [False, True])
def test_healthy_stream_total_deadline_is_gateway_limit(memory, read_error):
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], timeouts=Timeouts(1, 2, 1, 3))},
    )
    event = b'data: {"choices":[]}\n\n'

    def every_point_four_seconds(index):
        set_time(memory, (index + 1) * 0.4)
        if index == 7:
            Timer.instances[-1].callback()
            if read_error:
                raise ConnectionResetError("total timer shut down the socket")

    memory.reply = UpstreamResponse(
        b"",
        headers={"Content-Type": "text/event-stream"},
        chunks=[event] * 8,
        before_read=every_point_four_seconds,
    )
    code, _, body, row = memory.run({"model": "public", "stream": True})
    assert code == 200 and body == event * 7
    totals = summarize([row], attempt_ends={"a": 133_200})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 33_200
    assert row["denied_reason"] == "gateway_timeout"
    assert row["provider_transport_failure"] is False


@pytest.mark.parametrize("stream", [False, True])
def test_first_byte_timeout_depends_on_request_streaming(memory, monkeypatch, stream):
    def no_first_byte(connection):
        set_time(memory, 121)
        raise TimeoutError("no response within first-byte limit")

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", no_first_byte)
    row = memory.run({"model": "public", "stream": stream})[3]
    retry = {"attempt": "a", "start_utc_ms": 251_000, "status": 200}  # a wait counts up to its retry
    totals = summarize([row, retry], attempt_ends={"a": 251_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 151_000
    assert row["provider_transport_failure"] is False
    assert row["denied_reason"] == "gateway_timeout"


@pytest.mark.parametrize("stream", [False, True])
def test_idle_timeout_is_a_caller_attributable_gateway_limit(memory, stream):
    def idle(index):
        if index == 1:
            set_time(memory, 60)
            raise TimeoutError("no bytes for idle limit")

    memory.reply = UpstreamResponse(
        b"",
        headers={"Content-Type": "text/event-stream" if stream else "application/json"},
        chunks=[b'data: {"choices":[]}\n\n' if stream else b'{"model":'],
        before_read=idle,
    )
    row = memory.run({"model": "public", "stream": stream})[3]
    assert row["provider_transport_failure"] is False
    retry = {"attempt": "a", "start_utc_ms": 190_000, "status": 200}
    totals = summarize([row, retry], attempt_ends={"a": 190_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] > 0


@pytest.mark.parametrize("phase", ["connect", "first_byte", "nonstream_body", "stream_body"])
def test_total_deadline_wins_over_timeout_or_eof(memory, monkeypatch, phase):
    def expire(*args):
        set_time(memory, 3)
        Timer.instances[-1].callback()
        if phase in ("connect", "first_byte"):
            raise TimeoutError("total limit expired")

    if phase in ("connect", "first_byte"):
        monkeypatch.setattr(
            http.client.HTTPConnection, "connect" if phase == "connect" else "getresponse", expire
        )
    else:
        memory.reply = UpstreamResponse(
            b"",
            headers={"Content-Type": "text/event-stream" if phase == "stream_body" else "application/json"},
            chunks=[],
            before_read=expire,
        )
    row = memory.run({"model": "public", "stream": phase != "nonstream_body"})[3]
    totals = summarize([row], attempt_ends={"a": 133_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 33_000
    assert row["denied_reason"] == "gateway_timeout"


def test_forwarded_gateway_timeouts_keep_completion_rows(memory):
    memory.server.telemetry = Telemetry(memory.server.telemetry.directory, denial_burst=1)
    memory.during_request = lambda: Timer.instances[-1].callback()
    for elapsed in (0, 1, 2):
        set_time(memory, elapsed)
        memory.run()
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl", attempt_ends={"a": 105_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 5000
    assert totals["requests"] == 3 and totals["suppressed_denials"] == 0
    assert totals["rows_incomplete"] is False


@pytest.mark.parametrize("completed_first", [False, True])
def test_kill_mid_request_flags_rows_without_ledger(memory, monkeypatch, completed_first):
    token, attempt = priced_attempt(memory)
    if completed_first:
        assert memory.run(credential=token)[0] == 200
        memory.monotonic[0] += 61

    def killed(connection):
        raise SystemExit("gateway killed after durable reservation and request_start")

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", killed)
    monkeypatch.setattr(memory.server.telemetry, "write", lambda *args, **kwargs: None)
    with pytest.raises(SystemExit):
        memory.run(credential=token)
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl")["pilot-01"]
    assert totals["rows_incomplete"] is True
    assert totals["requests"] == int(completed_first)
    assert totals["cost_micro_usd"] == (105 if completed_first else 0)
    assert attempt.spent > totals["cost_micro_usd"]


@pytest.mark.parametrize("phase", ["first_byte", "idle"])
def test_total_deadline_is_gateway_limit_even_with_delayed_timer(memory, monkeypatch, phase):
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], timeouts=Timeouts(1, 120, 60, 3))},
    )

    def timeout(*args):
        # The socket's min(first_byte, total) can expire before the timer runs.
        set_time(memory, 3)
        raise TimeoutError()

    if phase == "first_byte":
        monkeypatch.setattr(http.client.HTTPConnection, "getresponse", timeout)
    else:
        memory.reply = UpstreamResponse(
            b"", headers={"Content-Type": "text/event-stream"}, before_read=timeout
        )
    row = memory.run({"model": "public", "stream": True})[3]
    assert row["provider_transport_failure"] is False
    totals = summarize([row], attempt_ends={"a": 133_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 33_000


def test_total_deadline_during_503_does_not_create_provider_wait(memory):
    def expire(index):
        set_time(memory, 3)
        Timer.instances[-1].callback()

    memory.reply = UpstreamResponse(b"", status=503, before_read=expire)
    row = memory.run()[3]
    totals = summarize([row], attempt_ends={"a": 133_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_limit_ms"] == 33_000
    assert totals["gateway_429"] == 0 and totals["upstream_5xx"] == 1


def test_start_completion_matching_is_by_attempt_and_request_id():
    start = {"event": "request_start", "attempt": "a", "request_id": "same", "start_utc_ms": 0}
    completion = {"attempt": "b", "request_id": "same", "start_utc_ms": 0, "status": 200}
    totals = summarize([start, completion])
    assert totals["a"]["rows_incomplete"] is True
    assert totals["b"]["rows_incomplete"] is False
    completion["attempt"] = "a"
    assert summarize([completion, start])["a"]["rows_incomplete"] is False


@pytest.mark.parametrize("source", ["object", "path", "dict"])
@pytest.mark.parametrize("outcome", ["success", "first_byte_timeout"])
def test_unpriced_attempt_has_null_cost_reconciliation(memory, monkeypatch, source, outcome):
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], self_hosted={"hardware": "test"})},
    )
    if outcome == "first_byte_timeout":

        def timeout(connection):
            raise TimeoutError()

        monkeypatch.setattr(http.client.HTTPConnection, "getresponse", timeout)
    row = memory.run()[3]
    registry = memory.server.registry
    ledger = registry if source == "object" else registry.path
    if source == "dict":
        ledger = json.loads(registry.path.read_text())
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl", ledger=ledger)["a"]
    assert row["cost_micro_usd"] is None
    assert totals["cost_micro_usd"] is None
    assert totals["ledger_spend_micro_usd"] == 0
    assert totals["cost_matches_ledger"] is None
    assert totals["cost_mismatch"] is None


@pytest.mark.parametrize(
    "error", [ConnectionResetError("provider reset"), http.client.RemoteDisconnected("closed")]
)
def test_reset_inside_a_200_body_is_not_a_provider_wait(memory, error):
    # Coordinator, round-8 confirmation: an RST in the middle of a 200 stream counted 30,000 ms while a graceful
    # close at the same point counted nothing. Only failures before the response headers count (spec 06 s3.4).
    event = b'data: {"choices":[]}\n\n'

    def reset_mid_body(index):
        set_time(memory, (index + 1) * 0.4)
        if index == 2:
            raise error

    memory.reply = UpstreamResponse(
        b"", headers={"Content-Type": "text/event-stream"}, chunks=[event] * 4, before_read=reset_mid_body
    )
    row = memory.run({"model": "public", "stream": True})[3]
    assert row["upstream_status"] == 200 and row["provider_contacted"] is True
    assert row["provider_transport_failure"] is False
    assert summarize([row], attempt_ends={"a": 131_000})["a"]["throttle_ms"] == 0
