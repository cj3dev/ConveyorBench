"""Regressions from the independent bd738d1 gateway security review."""

import json
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.config import load_config
from cb_harness.gateway.telemetry import summarize
from test_memory_http import UpstreamResponse

memory = memory_http.memory


def review_pricing(memory):
    prices = {
        "input": 3_750_000,
        "output": 15_000_000,
        "cache_read": 375_000,
        "cache_write": 3_750_000,
        "max_input_tokens": 200_000,
    }
    upstream = replace(memory.server.config.upstreams["u"], pricing={"mapped": prices})
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    token = memory.server.registry.mint("review", "u", ["public"], 5_000_000, 200, {}, max_output_tokens=50)
    return token, memory.server.registry.authenticate(token)


def test_seven_upstream_429s_do_not_exhaust_five_dollar_cap(memory):
    token, attempt = review_pricing(memory)
    rows = []
    for _ in range(7):
        memory.reply = UpstreamResponse(b'{"error":"rate limited"}', status=429)
        rows.append(memory.run(credential=token)[3])
        memory.now[0] += 1
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    code, _, _, final = memory.run(credential=token)
    assert code == 200, rows
    assert [row["cost_micro_usd"] for row in rows] == [0] * 7
    assert final["cost_micro_usd"] == 113
    assert attempt.spent == 113 and attempt.active == 0
    assert len(memory.requests) == 8
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl")["review"]
    assert totals["upstream_429"] == 7 and totals["gateway_429"] == 0
    assert totals["throttle_ms"] == 7000 and totals["cost_micro_usd"] == 113


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 409, 413, 422, 429, 503, 529])
@pytest.mark.parametrize("stream", [False, True])
def test_non_2xx_refunds_and_ignores_spoofed_usage(memory, status, stream):
    token, attempt = review_pricing(memory)
    # Error bodies must neither charge tokens nor poison subsequent accounting/ID ownership.
    body = (
        b'{"id":"error-id","model":"wrong-model","usage":{"prompt_tokens":999999,"completion_tokens":999999}}'
    )
    memory.reply = UpstreamResponse(
        b"" if stream else body,
        status=status,
        headers={"Content-Type": "text/event-stream" if stream else "application/json"},
        chunks=[b"data: " + body + b"\n\n", b"data: [DONE]\n\n"] if stream else None,
    )
    code, _, _, row = memory.run(credential=token)
    assert code == (502 if status == 302 else status)
    expected = 750_750 if status in (408, 409, 503) else 0
    assert row["upstream_status"] == status and row["cost_micro_usd"] == expected
    assert row["input_tokens"] is None and row["output_tokens"] is None
    assert attempt.spent == expected and attempt.active == 0 and not attempt.blocked
    assert "error-id" not in attempt.response_ids


@pytest.mark.parametrize("value", ['"', "\\", "{", "}", "[", "]", ":", ",", '\\"{}[],:'])
@pytest.mark.parametrize("name,prefix", [("x-api-key", ""), ("Authorization", "Bearer ")])
def test_caller_header_cannot_corrupt_jsonl(memory, value, name, prefix):
    # Include a valid row to ensure summarize still covers the whole existing file.
    assert memory.run()[0] == 200
    raw = f"GET /v1/models HTTP/1.1\r\nHost: gateway\r\n{name}: {prefix}{value}\r\n\r\n".encode()
    assert memory.run(raw=raw)[0] == 401
    for path in memory.server.telemetry.directory.iterdir():
        for line in path.read_text().splitlines():
            assert isinstance(json.loads(line), dict)
    assert summarize(memory.server.telemetry.directory / "requests.jsonl")["a"]["requests"] == 1


def test_unauthenticated_comma_beta_header_has_constant_log_size(memory):
    raw = (
        b"GET /v1/models HTTP/1.1\r\nHost: gateway\r\nx-api-key: invalid\r\nopenai-beta: "
        + b"," * 60_000
        + b"\r\n\r\n"
    )
    code, _, _, row = memory.run(raw=raw)
    assert code == 401 and row["attempt"] is None and not memory.requests
    assert sum(path.stat().st_size for path in memory.server.telemetry.directory.iterdir()) < 2048
    assert row["beta_values"] == [] and row["beta_values_dropped"] == 0


def test_authenticated_beta_metadata_is_deduped_capped_and_counted(memory):
    values = [f"beta-{n}" for n in range(40)]
    code, _, _, row = memory.run(headers={"openai-beta": ",".join(values + values)})
    assert code == 403 and not memory.requests
    # Unlisted values are deduplicated and counted, never logged (2026-11 audit S1).
    assert row["beta_values"] == [] and row["beta_values_dropped"] == 40
    # Allowlisted values are logged, still deduplicated and capped at 32.
    memory.server.config = replace(memory.server.config, beta_allowlist=tuple(values))
    code, _, _, row = memory.run(headers={"openai-beta": ",".join(values + values)})
    assert code == 200
    assert row["beta_values"] == values[:32]
    assert row["beta_values_dropped"] == 8


@pytest.mark.parametrize("declared", [False, True])
def test_default_nonstream_cap_refuses_large_body_without_retaining_it(memory, monkeypatch, declared):
    chunk = b"x" * 65536
    memory.reply = UpstreamResponse(
        b"", headers={"Content-Length": str(16 * 1024 * 1024)} if declared else None
    )
    read_bytes = 0

    def read(limit):
        nonlocal read_bytes
        if read_bytes == 16 * 1024 * 1024:
            return b""
        data = chunk[:limit]
        read_bytes += len(data)
        return data

    monkeypatch.setattr(memory.reply, "read1", read)
    code, _, body, row = memory.run()
    assert code == 502 and row["denied_reason"] == "response_too_large"
    assert read_bytes == (0 if declared else 8 * 1024 * 1024 + 1)
    assert chunk not in body
    assert memory.reply.response.isclosed()
    assert sum(path.stat().st_size for path in memory.server.telemetry.directory.iterdir()) < 2048


def test_nonstream_cap_is_configurable(tmp_path, memory):
    path = tmp_path / "upstreams.toml"
    path.write_text(
        '[gateway]\nmax_nonstream_response_bytes=32\n[upstreams.u]\napi_style="openai"\n'
        'base_url="https://example.invalid"\n[upstreams.u.models]\npublic="mapped"\n'
    )
    memory.server.config = load_config(path)
    memory.reply = UpstreamResponse(b"x" * 33)
    assert memory.run()[3]["denied_reason"] == "response_too_large"
    memory.server.config = replace(memory.server.config, max_nonstream_response_bytes=64)
    memory.reply = UpstreamResponse(b"x" * 33)
    assert memory.run()[0] == 200


def test_nonstream_cap_does_not_reduce_sse_allowance(memory):
    memory.server.config = replace(memory.server.config, max_nonstream_response_bytes=8)
    events = b'data: {"model":"mapped"}\n\ndata: [DONE]\n\n'
    memory.reply = UpstreamResponse(events, headers={"Content-Type": "text/event-stream"})
    code, _, body, row = memory.run({"model": "public", "stream": True})
    assert code == 200 and body == events and row["denied_reason"] is None
