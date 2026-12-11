"""Exercise the actual stdlib HTTP parser/handler when AF_INET is unavailable.

These tests supplement, and never substitute for, the real-socket integration suite.
"""

import http.client
import io
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import ClassVar

import pytest
from cb_harness.gateway.config import Config, Upstream
from cb_harness.gateway.server import GatewayServer, Handler
from cb_harness.gateway.telemetry import Telemetry
from cb_harness.gateway.tokens import TokenRegistry

SECRET = "private-upstream-key"


class Timer:
    instances: ClassVar[list] = []

    def __init__(self, seconds, callback):
        self.seconds, self.callback, self.cancelled = seconds, callback, False
        self.instances.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


class MemorySocket:
    def __init__(self, raw=b""):
        self.input = io.BytesIO(raw)
        self.output = io.BytesIO()
        self.shutdowns = []
        self.timeout = None

    def makefile(self, *args):
        return self.input

    def sendall(self, raw):
        self.output.write(raw)

    def settimeout(self, timeout):
        self.timeout = timeout

    def shutdown(self, mode):
        self.shutdowns.append(mode)


class KeepBytes(io.BytesIO):
    def close(self):
        pass


class UpstreamResponse:
    def __init__(self, body, *, status=200, headers=None, chunks=None, before_read=None):
        raw_headers = {"Content-Type": "application/json", **(headers or {})}
        self.raw = (
            b"HTTP/1.1 "
            + str(status).encode()
            + b" OK\r\n"
            + b"".join(f"{k}: {v}\r\n".encode() for k, v in raw_headers.items())
            + b"\r\n"
            + body
        )
        self.sock = MemorySocket(self.raw)
        self.response = http.client.HTTPResponse(self.sock)
        self.response.begin()
        self.chunks = iter(chunks) if chunks is not None else None
        self.before_read = before_read
        self.reads = 0

    def read1(self, limit):
        if self.before_read:
            self.before_read(self.reads)
        self.reads += 1
        return next(self.chunks, b"") if self.chunks is not None else self.response.read1(limit)

    def __getattr__(self, key):
        return getattr(self.response, key)


@pytest.fixture
def memory(tmp_path, monkeypatch):
    now = [100.0]
    monotonic = [10.0]
    registry = TokenRegistry(tmp_path / "tokens.json", clock=lambda: now[0], monotonic=lambda: monotonic[0])
    token = registry.mint("a", "u", ["public"], 100, 200, {})
    other = registry.mint("b", "u", ["public"], 100, 200, {})
    telemetry = Telemetry(tmp_path / "logs", secrets=[SECRET])
    upstream = Upstream("u", "openai", "http://127.0.0.1:8000/v1", {"public": "mapped"}, SECRET)
    server = SimpleNamespace(
        config=Config({"u": upstream}),
        registry=registry,
        telemetry=telemetry,
        clock=lambda: now[0],
        monotonic=lambda: monotonic[0],
        timer_factory=Timer,
    )
    state = SimpleNamespace(
        server=server,
        token=token,
        other=other,
        requests=[],
        now=now,
        monotonic=monotonic,
        error=None,
        during_request=None,
        reply=None,
        socket=None,
    )
    Timer.instances = []

    class Connection:
        def __init__(self, *args, **kwargs):
            self.sock = MemorySocket()

        def connect(self):
            if state.error:
                raise state.error

        def request(self, method, target, body, headers):
            state.requests.append((method, target, json.loads(body), headers))
            if state.during_request:
                state.during_request()

        def getresponse(self):
            return state.reply or UpstreamResponse(
                json.dumps(
                    {
                        "id": "resp-a",
                        "model": "actual",
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                        "echo": SECRET,
                    }
                ).encode(),
                headers={"x-api-key": SECRET, "Location": "https://evil", "x-request-id": "request-a"},
            )

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)

    def run(
        body=None, *, method="POST", target="/v1/chat/completions", headers=None, raw=None, credential=None
    ):
        paths = [telemetry.directory / name for name in ("requests.jsonl", "unauthenticated.jsonl")]
        previous = {path: path.read_bytes() if path.exists() else b"" for path in paths}
        if raw is None:
            data = json.dumps(body if body is not None else {"model": "public"}).encode()
            hs = {
                "Host": "gateway",
                "Authorization": f"Bearer {token if credential is None else credential}",
                "Content-Type": "application/json",
                "Content-Length": str(len(data)),
                **(headers or {}),
            }
            raw = (
                f"{method} {target} HTTP/1.1\r\n".encode()
                + b"".join(f"{k}: {v}\r\n".encode() for k, v in hs.items())
                + b"\r\n"
                + data
            )
        sock = MemorySocket(raw)
        sock.input = KeepBytes(raw)
        state.socket = sock
        Handler(sock, ("127.0.0.1", 1234), server)
        response = http.client.HTTPResponse(MemorySocket(sock.output.getvalue()))
        response.begin()
        data = response.read()
        row = None  # A sampled-out request has no emitted request row.
        for path in paths:
            if path.exists() and (raw_log := path.read_bytes()) != previous[path]:
                row = json.loads(raw_log.splitlines()[-1])
                break
        return response.status, dict(response.getheaders()), data, row

    state.run = run
    return state


@pytest.mark.parametrize(
    "style,target",
    [
        ("anthropic", "/v1/messages"),
        ("anthropic", "/v1/messages/count_tokens"),
        ("openai", "/v1/chat/completions"),
        ("openai", "/v1/responses"),
    ],
)
def test_real_handler_forwarding(memory, style, target):
    memory.server.config = replace(
        memory.server.config, upstreams={"u": replace(memory.server.config.upstreams["u"], api_style=style)}
    )
    code, headers, body, row = memory.run(target=target)
    assert code == 200
    assert SECRET.encode() not in body and SECRET not in str(headers)
    assert memory.requests[0][1] == target
    sent = memory.requests[0][3]
    assert memory.token not in str(sent)
    assert (
        sent.get("x-api-key") == SECRET
        if style == "anthropic"
        else sent.get("Authorization") == f"Bearer {SECRET}"
    )
    assert "location" not in headers
    assert row["model_requested"] == "public" and row["model_upstream"] == "actual"
    assert row["input_tokens"] == 10 and row["output_tokens"] == 5
    assert row["output_tokens_per_second_milli"] is not None
    for path in memory.server.telemetry.directory.iterdir():
        assert SECRET not in path.read_text() and memory.token not in path.read_text()


@pytest.mark.parametrize(
    "target",
    [
        "http://evil/v1/responses",
        "//v1/responses",
        "/v1//responses",
        "/v1/../responses",
        "/v1/%2e/responses",
        "/v1%2fresponses",
        "/v1/Responses",
        "/v1/responses?x=1",
        "/v1/responses#x",
        "/v1\\responses",
        "/v1/files",
    ],
)
def test_real_parser_route_denials(memory, target):
    code, _, body, row = memory.run(target=target)
    assert code == 403 and b"cb-gateway: denied:" in body
    assert row["attempt"] == "a"
    assert not memory.requests
    assert (memory.server.telemetry.directory / "audit.jsonl").exists()


@pytest.mark.parametrize("method", ["CONNECT", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "post"])
def test_real_parser_method_denials(memory, method):
    assert memory.run(method=method)[0] == 403
    assert not memory.requests


@pytest.mark.parametrize(
    "headers,data,status,reason",
    [
        ("Transfer-Encoding: chunked\r\nContent-Length: 2", b"{}", 400, "transfer_encoding"),
        ("Content-Length: 2\r\nContent-Length: 2", b"{}", 400, "invalid_content_length"),
        ("Content-Length: -1", b"", 400, "invalid_content_length"),
        ("Content-Length: 1, 1", b"{}", 400, "invalid_content_length"),
        ("", b"", 411, "content_length_required"),
        ("Content-Length: 999999999", b"", 413, "body_too_large"),
        ("Content-Length: 1", b"\xff", 400, "invalid_json"),
        ("Content-Length: 1", b"{", 400, "invalid_json"),
        ("Content-Length: 161", b"[" * 80 + b"0" + b"]" * 80, 400, "json_depth"),
    ],
)
def test_real_parser_framing_denials(memory, headers, data, status, reason):
    raw = (
        f"POST /v1/responses HTTP/1.1\r\nHost: local\r\nAuthorization: Bearer {memory.token}\r\nContent-Type: application/json\r\n{headers}\r\n\r\n".encode()
        + data
    )
    code, _, _, row = memory.run(raw=raw)
    assert code == status and row["denied_reason"] == reason
    assert not memory.requests


def test_models_and_auth(memory):
    assert memory.run(credential="unknown")[0] == 401
    memory.now[0] = 200
    assert memory.run()[0] == 401
    memory.now[0] = 100
    code, _, body, _ = memory.run(method="GET", target="/v1/models", headers={"Content-Length": "0"})
    assert code == 200 and [m["id"] for m in json.loads(body)["data"]] == ["public"]
    assert not memory.requests


@pytest.mark.parametrize(
    "beta",
    [
        "web-search",
        "web-fetch",
        "code-execution",
        "files",
        "mcp-client",
        "skills",
        "container",
        "computer-use",
    ],
)
def test_beta_audit(memory, beta):
    code, _, _, row = memory.run(headers={"anthropic-beta": "safe-beta," + beta})
    # Nothing here is allowlisted: both values are counted and digested, neither is logged.
    assert code == 403 and row["beta_values"] == [] and row["beta_values_dropped"] == 2
    assert len(row["beta_values_dropped_sha256"]) == 64 and beta not in json.dumps(row)
    assert not memory.requests


def test_beta_strict_and_headers(memory):
    memory.server.config = replace(
        memory.server.config, strict_beta_allowlist=True, beta_allowlist=("safe-beta",)
    )
    assert memory.run(headers={"openai-beta": "unknown"})[0] == 403
    assert (
        memory.run(
            headers={
                "openai-beta": "safe-beta",
                "X-Stolen": "data",
                "anthropic-version": "2023-06-01",
                "idempotency-key": "local-1",
            }
        )[0]
        == 200
    )
    headers = memory.requests[-1][3]
    assert headers["openai-beta"] == "safe-beta" and len(headers["idempotency-key"]) == 64
    assert "X-Stolen" not in headers


@pytest.mark.parametrize(
    "body",
    [
        {"tools": [{"type": "web_search"}]},
        {"tools": [{"type": "file_search"}]},
        {"mcp_servers": []},
        {"container": None},
        {"web_search_options": {}},
        {"conversation": "x"},
        {"prompt": {}},
        {"background": False},
        {"previous_response_id": "foreign"},
        {"input": [{"file_id": "file-x"}]},
        {"input": [{"type": "input_image", "image_url": "https://evil"}]},
        {"input": [{"type": "input_file", "file_url": "https://evil"}]},
        {"messages": [{"content": [{"source": {"type": "url", "url": "https://evil"}}]}]},
        {"messages": [{"content": [{"source": {"type": "file", "file_id": "file-x"}}]}]},
        {"input": [{"type": "server_tool_use"}]},
        {"input": [{"type": "web_search_tool_result"}]},
        {"input": [{"type": "web_fetch_tool_result"}]},
        {"input": [{"type": "code_execution_tool_result"}]},
    ],
)
def test_http_request_policy_denials(memory, body):
    code, _, _, row = memory.run({"model": "public", **body})
    assert code == 403 and row["denied_reason"]
    assert not memory.requests
    assert "prompt" not in (memory.server.telemetry.directory / "requests.jsonl").read_text()


def test_rate_concurrency_budget_and_persistence(memory):
    attempt = memory.server.registry.authenticate(memory.token)
    attempt.rate = {"requests_per_minute": 1, "burst": 1, "max_concurrent": 1}
    attempt.credit = 1
    permit = memory.server.registry.acquire(attempt)
    assert not isinstance(permit, str)
    memory.monotonic[0] += 60  # Isolate concurrency with one available rate credit.
    assert memory.run()[3]["denied_reason"] == "concurrency_exceeded"
    memory.server.registry.release(permit)
    assert memory.run()[3]["denied_reason"] == "rate_exceeded"
    memory.monotonic[0] += 60
    upstream = replace(
        memory.server.config.upstreams["u"],
        pricing={
            "mapped": {
                "input": 10_000_000,
                "output": 10_000_000,
                "cache_read": 0,
                "cache_write": 0,
                "max_input_tokens": 1000,
            }
        },
    )
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    code, _, _, row = memory.run()
    assert code == 200 and row["cost_micro_usd"] == 150 and row["budget_overshoot_micro_usd"] == 50
    memory.monotonic[0] += 60  # Rate is checked before the exhausted spend gate.
    assert memory.run()[3]["denied_reason"] == "budget_exhausted"
    fresh = TokenRegistry(memory.server.registry.path, clock=lambda: 100)
    assert fresh.authenticate(memory.token).spent == 150


def test_response_ids_persist_and_are_isolated(memory):
    assert memory.run(target="/v1/responses")[0] == 200
    body = {"model": "public", "previous_response_id": "resp-a"}
    assert memory.run(body, target="/v1/responses")[0] == 200
    assert memory.run(body, target="/v1/responses", credential=memory.other)[0] == 403
    fresh = TokenRegistry(memory.server.registry.path, clock=lambda: 100)
    assert "resp-a" in fresh.authenticate(memory.token).response_ids


@pytest.mark.parametrize("status", [429, 500, 503, 302])
def test_upstream_status_and_header_filter(memory, status):
    memory.reply = UpstreamResponse(
        b'{"error":"test"}',
        status=status,
        headers={"Retry-After": "2", "x-ratelimit-remaining-tokens": "3", "Set-Cookie": SECRET},
    )
    code, headers, _, row = memory.run()
    assert code == (502 if status == 302 else status)
    assert row["upstream_status"] == status
    assert "set-cookie" not in headers
    if status != 302:
        assert headers["retry-after"] == "2"
        assert row["denied_reason"] is None


@pytest.mark.parametrize("error,status", [(ConnectionRefusedError(), 502), (TimeoutError(), 504)])
def test_upstream_transport_failure(memory, error, status):
    memory.error = error
    assert memory.run()[0] == status


def test_response_limit(memory):
    memory.server.config = replace(memory.server.config, max_response_bytes=10)
    code, _, _, row = memory.run()
    assert code == 502 and row["denied_reason"] == "response_too_large"


def test_incremental_stream_and_usage_injection(memory):
    event1 = b'data: {"id":"resp-stream","model":"actual","choices":[{"delta":{"content":"hello"}}]}\n\n'
    event2 = b'data: {"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n'

    def before_read(index):
        if index == 1:
            assert event1 in memory.socket.output.getvalue()

    memory.reply = UpstreamResponse(
        b"",
        headers={"Content-Type": "text/event-stream"},
        chunks=[event1, event2, b"data: [DONE]\n\n"],
        before_read=before_read,
    )
    code, _, body, row = memory.run({"model": "public", "stream": True})
    assert code == 200 and b"[DONE]" in body and row["output_tokens"] == 5
    assert memory.requests[0][2]["stream_options"]["include_usage"] is True
    assert "resp-stream" in memory.server.registry.authenticate(memory.token).response_ids


@pytest.mark.parametrize(
    "style,events",
    [
        (
            "anthropic",
            [
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg-a",
                        "model": "actual",
                        "usage": {
                            "input_tokens": 12,
                            "cache_read_input_tokens": 3,
                            "cache_creation_input_tokens": 2,
                        },
                    },
                },
                {"type": "message_delta", "usage": {"output_tokens": 7}},
            ],
        ),
        (
            "openai",
            [
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp-a",
                        "model": "actual",
                        "usage": {
                            "input_tokens": 12,
                            "output_tokens": 7,
                            "input_tokens_details": {"cached_tokens": 3},
                        },
                    },
                }
            ],
        ),
    ],
)
def test_provider_specific_sse_usage(memory, style, events):
    memory.server.config = replace(
        memory.server.config, upstreams={"u": replace(memory.server.config.upstreams["u"], api_style=style)}
    )
    chunks = [b"data: " + json.dumps(event).encode() + b"\n\n" for event in events]
    memory.reply = UpstreamResponse(b"", headers={"Content-Type": "text/event-stream"}, chunks=chunks)
    target = "/v1/messages" if style == "anthropic" else "/v1/responses"
    row = memory.run({"model": "public", "stream": True}, target=target)[3]
    assert row["input_tokens"] == 12 and row["output_tokens"] == 7 and row["cache_read_tokens"] == 3
    assert row["cache_write_tokens"] == (2 if style == "anthropic" else 0)
    assert row["model_upstream"] == "actual"


def test_self_hosted_stub_no_auth_cost_null(memory):
    memory.server.config = replace(
        memory.server.config,
        upstreams={
            "u": replace(memory.server.config.upstreams["u"], key="", self_hosted={"server_name": "stub"})
        },
    )
    code, _, _, row = memory.run()
    assert code == 200 and row["cost_micro_usd"] is None and row["output_tokens_per_second_milli"] is not None
    assert "Authorization" not in memory.requests[0][3]


def test_global_connection_cap_audited_without_new_thread(memory):
    memory.server.slots = threading.BoundedSemaphore(1)
    memory.server.slots.acquire()
    memory.server.shutdown_request = lambda sock: None
    client = MemorySocket()
    GatewayServer.process_request(memory.server, client, ("127.0.0.1", 1))
    assert b"429" in client.output.getvalue()
    audit = (memory.server.telemetry.directory / "unauthenticated-audit.jsonl").read_text()
    assert "global_connection_cap" in audit


def test_header_deadline_without_sleep(memory, monkeypatch):
    original = KeepBytes.readline

    def slow_read(stream, *args):
        if stream.tell() > 0:
            Timer.instances[0].callback()
            return b""
        return original(stream, *args)

    monkeypatch.setattr(KeepBytes, "readline", slow_read)
    raw = f"POST /v1/responses HTTP/1.1\r\nAuthorization: Bearer {memory.token}\r\n".encode()
    assert memory.run(raw=raw)[3]["denied_reason"] == "header_timeout"


def test_upstream_total_deadline_without_sleep(memory):
    memory.during_request = lambda: Timer.instances[-1].callback()
    code, _, _, row = memory.run()
    assert code == 504 and row["denied_reason"] == "gateway_timeout"


def test_stream_idle_timeout_and_size_close_after_headers(memory):
    event = b'data: {"choices":[]}\n\n'

    def timeout(index):
        if index == 1:
            raise TimeoutError

    memory.reply = UpstreamResponse(
        b"", headers={"Content-Type": "text/event-stream"}, chunks=[event], before_read=timeout
    )
    code, _, body, row = memory.run({"model": "public", "stream": True})
    assert code == 200 and event in body and row["denied_reason"] == "gateway_timeout"
    assert row["provider_transport_failure"] is False
    assert row["cost_micro_usd"] is None
    memory.server.config = replace(memory.server.config, max_response_bytes=16)
    memory.reply = UpstreamResponse(b"", headers={"Content-Type": "text/event-stream"}, chunks=[event])
    code, _, _, row = memory.run({"model": "public", "stream": True})
    assert code == 200 and row["denied_reason"] == "response_too_large"


def test_upstream_folded_headers_rejected(memory):
    memory.reply = UpstreamResponse(b"{}", headers={"Content-Type": "application/json\r\n injected: nope"})
    assert memory.run()[3]["denied_reason"] == "upstream_headers"


def test_anthropic_denial_shape_and_api_style(memory):
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], api_style="anthropic")},
    )
    code, _, body, _ = memory.run(
        {"model": "public", "tools": [{"type": "web_search_20250305"}]}, target="/v1/messages"
    )
    assert code == 403 and json.loads(body)["type"] == "error"
    assert memory.run()[3]["denied_reason"] == "api_style_denied"


def test_malicious_strings_are_not_written_to_logs(memory):
    code, _, _, _ = memory.run({"model": "prompt-text-never-log-this"})
    assert code == 403
    memory.run({"model": "public", "tools": [{"type": "prompt-text-never-log-this"}]})
    for file in memory.server.telemetry.directory.iterdir():
        assert "prompt-text-never-log-this" not in file.read_text()


def test_idempotency_keys_are_scoped_to_attempt(memory):
    memory.run(headers={"idempotency-key": "same-client-key"})
    memory.run(headers={"idempotency-key": "same-client-key"}, credential=memory.other)
    first = memory.requests[0][3]["idempotency-key"]
    second = memory.requests[1][3]["idempotency-key"]
    assert first != second and first != "same-client-key"
    memory.run(headers={"idempotency-key": "same-client-key"})
    assert memory.requests[2][3]["idempotency-key"] == first


def test_response_stream_is_closed_on_overflow(memory):
    memory.server.config = replace(memory.server.config, max_response_bytes=10)
    memory.reply = UpstreamResponse(b'{"large":"body-too-big"}')
    assert memory.run()[0] == 502
    assert memory.reply.response.isclosed()
