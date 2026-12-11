"""Failing-first regressions from the confirmation review of 412f2df."""

import http.client
import json
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.policy import Denied
from cb_harness.gateway.telemetry import encoded
from cb_harness.gateway.usage import Usage
from test_memory_http import UpstreamResponse
from test_review_round2 import review_pricing

memory = memory_http.memory


@pytest.mark.parametrize("error", [TimeoutError, ConnectionResetError, http.client.RemoteDisconnected])
def test_fully_sent_request_without_response_keeps_reservation(memory, monkeypatch, error):
    token, attempt = review_pricing(memory)

    def no_response(self):
        raise error()

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", no_response)
    code, _, _, row = memory.run(credential=token)
    assert code == (504 if error is TimeoutError else 502)
    assert len(memory.requests) == 1 and row["upstream_status"] is None
    assert row["cost_micro_usd"] == attempt.spent == 750_750
    assert attempt.active == 0 and not memory.server.registry.permits


@pytest.mark.parametrize("status", [302, 500, 502, 504, 524])
@pytest.mark.parametrize("stream", [False, True])
def test_uncertain_upstream_errors_keep_reservation_and_ignore_usage(memory, status, stream):
    token, attempt = review_pricing(memory)
    body = b'{"id":"error-id","model":"wrong","usage":{"prompt_tokens":999999,"completion_tokens":999999}}'
    memory.reply = UpstreamResponse(
        b"data: " + body + b"\n\n" if stream else body,
        status=status,
        headers={"Content-Type": "text/event-stream" if stream else "application/json"},
    )
    code, _, _, row = memory.run(credential=token)
    assert code == (502 if status == 302 else status)
    assert row["upstream_status"] == status
    assert row["cost_micro_usd"] == attempt.spent == 750_750
    assert row["input_tokens"] is None and row["output_tokens"] is None
    assert attempt.active == 0 and not attempt.blocked and not attempt.response_ids


def test_unknown_outcomes_eventually_exhaust_spend_cap(memory, monkeypatch):
    token, attempt = review_pricing(memory)

    def timeout(self):
        raise TimeoutError()

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", timeout)
    for _ in range(7):
        assert memory.run(credential=token)[0] == 504
    assert memory.run(credential=token)[3]["denied_reason"] == "budget_exhausted"
    assert attempt.spent == 7 * 750_750 and attempt.active == 0
    assert len(memory.requests) == 7


@pytest.mark.parametrize("value", ["\x01", "\\", '"', "é"])
def test_authenticated_60kb_beta_header_has_bounded_encoded_log_growth(memory, value):
    repeats = 1995 if value.isascii() else 995
    values = [str(n) + value * repeats for n in range(30)]
    code, _, _, row = memory.run(headers={"openai-beta": ",".join(values)})
    assert code == 403 and not memory.requests
    assert len(encoded(row["beta_values"])) <= 4096
    assert row["beta_values_dropped"] == len(values) - len(row["beta_values"])
    assert sum(p.stat().st_size for p in memory.server.telemetry.directory.iterdir()) < 6144


@pytest.mark.parametrize("denial", ["beta", "tool", "route", "json"])
def test_policy_denials_consume_rate_burst_once_and_refill(memory, denial):
    token = memory.server.registry.mint("denials", "u", ["public"], 100, 200, {"burst": 2})
    attempt = memory.server.registry.authenticate(token)
    kwargs = {
        "beta": {"headers": {"openai-beta": "\x01" * 60_000}},
        "tool": {"body": {"model": "public", "tools": [{"type": "web_search"}]}},
        "route": {"target": "/v1/files"},
        "json": {"body": []},
    }[denial]
    for _ in range(2):
        assert memory.run(credential=token, **kwargs)[0] in (400, 403)
    assert attempt.credit == 0 and attempt.spent == 0 and attempt.active == 0
    assert memory.run(credential=token, **kwargs)[3]["denied_reason"] == "rate_exceeded"
    get_models = {
        "method": "GET",
        "target": "/v1/models",
        "headers": {"Content-Length": "0"},
        "credential": token,
    }
    assert memory.run(**get_models)[0] == 429
    memory.monotonic[0] += 1
    assert memory.run(**get_models)[0] == 200
    assert memory.run(**get_models)[0] == 429
    assert not memory.requests and not memory.server.registry.permits


@pytest.mark.parametrize("kind", ["flat_list", "flat_object", "deep"])
def test_upstream_json_complexity_rejected_before_decoder(memory, monkeypatch, kind):
    token, attempt = review_pricing(memory)
    attack = {
        "flat_list": b"[" + b"{}," * 2_796_201 + b"{}]",
        "flat_object": b'{"output":[' + b"0," * 200_001 + b"0]}",
        "deep": b'{"output":' + b"[" * 65 + b"0" + b"]" * 65 + b"}",
    }[kind]
    assert len(attack) <= memory.server.config.max_nonstream_response_bytes
    attack_text = attack.decode()
    original = json.loads

    def guarded_loads(raw, *args, **kwargs):
        if raw == attack or raw == attack_text:
            pytest.fail("oversized JSON object graph reached stdlib decoder")
        return original(raw, *args, **kwargs)

    monkeypatch.setattr(json, "loads", guarded_loads)
    memory.reply = UpstreamResponse(attack)
    code, _, body, row = memory.run(credential=token)
    assert code == 502 and attack not in body
    assert row["denied_reason"] == ("upstream_json_depth" if kind == "deep" else "upstream_json_complexity")
    assert row["cost_micro_usd"] == attempt.spent == 750_750
    assert attempt.active == 0 and memory.reply.response.isclosed()


def test_upstream_large_text_and_configured_depth_remain_usable(memory):
    memory.server.config = replace(memory.server.config, max_depth=4)
    text = "[{},]" * 150_000
    body = encoded(
        {"model": "mapped", "output": text, "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    )
    memory.reply = UpstreamResponse(body)
    assert memory.run()[0] == 200
    memory.reply = UpstreamResponse(b'{"output":[[[[0]]]]}')
    assert memory.run()[3]["denied_reason"] == "upstream_json_depth"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-le", "utf-32", "utf-32-be"])
def test_usage_bounds_apply_to_alternate_json_encodings(monkeypatch, encoding):
    text = '{"text":"escaped quote: \\" and [ {}, ]","output":[' + "0," * 200_001 + "0]}"
    original = json.loads

    def guarded_loads(raw, *args, **kwargs):
        pytest.fail("complex alternate-encoding body reached JSON decoder")

    monkeypatch.setattr(json, "loads", guarded_loads)
    with pytest.raises(Denied, match="upstream_json_complexity"):
        Usage().parse(text.encode(encoding), final=True)
    monkeypatch.setattr(json, "loads", original)
    usage = Usage()
    usage.parse(
        '{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}'.encode(encoding), final=True
    )
    assert usage.complete and usage.input == 10 and usage.output == 5


def test_complex_sse_event_closes_without_decoder_or_success_terminator(memory):
    token, attempt = review_pricing(memory)
    event = b'data: {"output":[' + b"0," * 200_001 + b"0]}\n\n"
    memory.reply = UpstreamResponse(event, headers={"Content-Type": "text/event-stream"})
    code, _, body, row = memory.run(credential=token)
    assert code == 200 and body == b"" and row["denied_reason"] == "upstream_json_complexity"
    assert row["cost_micro_usd"] == attempt.spent == 750_750 and attempt.active == 0


def test_beta_log_cap_never_truncates_forwarded_allowed_value(memory):
    value = "x" * 5000
    memory.server.config = replace(memory.server.config, beta_allowlist=(value,))
    code, _, _, row = memory.run(headers={"openai-beta": value})
    assert code == 200 and memory.requests[0][3]["openai-beta"] == value
    assert row["beta_values"] == [] and row["beta_values_dropped"] == 1
