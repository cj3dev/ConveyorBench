import contextlib
import http.client
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cb_harness.gateway.config import Config, Timeouts, Upstream
from cb_harness.gateway.server import GatewayServer
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import TokenRegistry

REAL_KEY = "real-provider-secret-for-tests"


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append((self.path, dict(self.headers), json.loads(body)))
        self.server.entered.set()
        if self.server.mode == "block":
            self.server.release.wait(5)
        if self.server.mode == "timeout":
            self.server.release.wait(3)
        if self.server.mode in ("sse", "sse_gate"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            chunks = self.server.events or [
                {"id": "resp-owned", "model": "actual", "choices": [{"delta": {"content": "hello"}}]},
                {
                    "id": "resp-owned",
                    "model": "actual",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            ]
            try:
                for index, chunk in enumerate(chunks):
                    self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                    self.wfile.flush()
                    if index == 0 and self.server.mode == "sse_gate":
                        self.server.release.wait(5)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True
            return
        status = self.server.status
        value = self.server.body or {
            "id": "resp-owned",
            "model": "actual",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "echo": REAL_KEY,
        }
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Retry-After", "2")
        self.send_header("Location", "http://127.0.0.1:1/stolen")
        self.send_header("X-Api-Key", REAL_KEY)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)


@contextlib.contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        if hasattr(server, "release"):
            server.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=6)
        assert not thread.is_alive()


@pytest.fixture
def upstream():
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    except PermissionError:
        pytest.skip("sandbox denies AF_INET socket creation; rerun on socket-enabled host")
    server.daemon_threads = True
    server.received, server.mode, server.status, server.body, server.events = [], "json", 200, None, None
    server.entered, server.release = threading.Event(), threading.Event()
    with serving(server):
        yield server


@pytest.fixture
def make_gateway(tmp_path, upstream):
    servers = []

    @contextlib.contextmanager
    def make(
        style="openai",
        *,
        key=REAL_KEY,
        base_url=None,
        pricing=None,
        rate=None,
        cap=1000,
        expires=None,
        timeouts=None,
        **settings,
    ):
        index = len(servers)
        registry = TokenRegistry(tmp_path / f"tokens-{index}.json")
        token = registry.mint(
            "attempt-a", "stub", ["public"], cap, expires or int(time.time()) + 600, rate or {}
        )
        other = registry.mint("attempt-b", "stub", ["public"], cap, int(time.time()) + 600, {})
        url = base_url or f"http://127.0.0.1:{upstream.server_port}/v1"
        u = Upstream(
            "stub",
            style,
            url,
            {"public": "mapped"},
            key,
            pricing,
            timeouts or Timeouts(),
            allow_insecure_http=True,
        )
        logger = Telemetry(tmp_path / f"logs-{index}", secrets=[key])
        server = GatewayServer(("127.0.0.1", 0), Config({"stub": u}, **settings), registry, logger)
        servers.append(server)
        with serving(server):
            yield server, token, other, logger

    return make


def request(server, token, path="/v1/chat/completions", body=None, method="POST", headers=None):
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    data = json.dumps(body if body is not None else {"model": "public", "messages": []}).encode()
    client.request(
        method,
        path,
        body=data if method == "POST" else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", **(headers or {})},
    )
    response = client.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    client.close()
    return result


def rows(logger, name="requests"):
    """Completion rows; the unsampled `request_start` events written at permit time are boundaries, not requests."""
    lines = (logger.directory / f"{name}.jsonl").read_text().splitlines()
    return [row for row in map(json.loads, lines) if row.get("event") != "request_start"]


def request_starts(logger):
    return [
        row
        for row in map(json.loads, (logger.directory / "requests.jsonl").read_text().splitlines())
        if row.get("event") == "request_start"
    ]


@pytest.mark.parametrize(
    "style,path",
    [
        ("anthropic", "/v1/messages"),
        ("anthropic", "/v1/messages/count_tokens"),
        ("openai", "/v1/chat/completions"),
        ("openai", "/v1/responses"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_routes_keys_usage_and_models(make_gateway, upstream, style, path, stream):
    if stream:
        upstream.mode = "sse"
    with make_gateway(style) as (server, token, _, log):
        status, headers, body = request(
            server,
            token,
            path,
            {"model": "public", **({} if path.endswith("count_tokens") else {"stream": stream})},
        )
        assert status == 200
        assert REAL_KEY.encode() not in body
        assert REAL_KEY not in str(headers)
        sent_path, sent_headers, sent_body = upstream.received[-1]
        assert sent_path == path
        assert sent_body["model"] == "mapped"
        assert token not in str(sent_headers)
        assert (
            sent_headers.get("x-api-key") == REAL_KEY
            if style == "anthropic"
            else sent_headers.get("Authorization") == f"Bearer {REAL_KEY}"
        )
        assert "Location" not in headers
        result = request(server, token, "/v1/models", method="GET")
        assert json.loads(result[2])["data"][0]["id"] == "public"
        logged = rows(log)[0]
        assert logged["model_upstream"] == "actual"
        assert logged["output_tokens"] == 5
        assert logged["output_tokens_per_second_milli"] is not None
        # Over real sockets too, each forwarded request leaves one permit-time start event (round 7).
        starts = {row["request_id"]: row for row in request_starts(log)}
        assert starts[logged["request_id"]]["start_utc_ms"] == logged["request_start_utc_ms"]
        assert len(starts) == len(rows(log))
        for file in log.directory.iterdir():
            assert REAL_KEY not in file.read_text()
            assert token not in file.read_text()


def test_stream_first_event_before_completion(make_gateway, upstream):
    upstream.mode = "sse_gate"
    with make_gateway() as (server, token, _, _):
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        client.request(
            "POST",
            "/v1/chat/completions",
            json.dumps({"model": "public", "stream": True}),
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        response = client.getresponse()
        assert response.readline().startswith(b"data:")
        assert not upstream.release.is_set()
        upstream.release.set()
        assert b"[DONE]" in response.read()
        client.close()


@pytest.mark.parametrize(
    "path,method",
    [
        ("/v1/files", "POST"),
        ("/v1/messages", "CONNECT"),
        ("/v1/models", "DELETE"),
        ("http://evil/v1/responses", "POST"),
        ("/v1//responses", "POST"),
        ("/v1/%2e/responses", "POST"),
        ("/v1%2fresponses", "POST"),
        ("/v1/../responses", "POST"),
        ("/v1/Responses", "POST"),
        ("/v1/responses?x=y", "POST"),
        ("/v1/responses#x", "POST"),
        ("/v1\\responses", "POST"),
    ],
)
def test_denied_paths_audited(make_gateway, upstream, path, method):
    with make_gateway() as (server, token, _, log):
        status, _, body = request(server, token, path, method=method)
        assert status == 403
        assert b"cb-gateway: denied:" in body
        assert rows(log, "audit")[0]["reason"]
        assert not upstream.received


@pytest.mark.parametrize(
    "extra,reason",
    [
        ({"tools": [{"type": "web_search_preview"}]}, "tool_type"),
        ({"tools": [{"type": "code_interpreter"}]}, "tool_type"),
        ({"tools": [{"type": "file_search"}]}, "tool_type"),
        ({"mcp_servers": []}, "request_key"),
        ({"container": "auto"}, "request_key"),
        ({"conversation": "conv-other"}, "request_key"),
        ({"prompt": {"id": "pmpt-x"}}, "request_key"),
        ({"background": False}, "request_key"),
        ({"web_search_options": {}}, "request_key"),
        ({"previous_response_id": "foreign"}, "foreign_response_id"),
        ({"input": [{"type": "input_file", "file_id": "file-x"}]}, "remote_file"),
        ({"input": [{"type": "input_file", "file_url": "https://evil"}]}, "remote_url"),
        ({"input": [{"type": "input_image", "image_url": "https://evil"}]}, "remote_url"),
        (
            {
                "messages": [
                    {"content": [{"type": "image", "source": {"type": "url", "url": "https://evil"}}]}
                ]
            },
            "source_type",
        ),
        (
            {"messages": [{"content": [{"type": "document", "source": {"type": "file", "file_id": "x"}}]}]},
            "source_type",
        ),
        ({"input": [{"type": "server_tool_use"}]}, "input_type"),
        ({"input": [{"type": "web_search_tool_result"}]}, "input_type"),
        ({"input": [{"type": "web_fetch_tool_result"}]}, "input_type"),
        ({"input": [{"type": "code_execution_tool_result"}]}, "input_type"),
    ],
)
def test_policy_denials_audited(make_gateway, upstream, extra, reason):
    style = "anthropic" if "messages" in extra else "openai"
    target = "/v1/messages" if style == "anthropic" else "/v1/responses"
    with make_gateway(style) as (server, token, _, log):
        status, _, body = request(server, token, target, body={"model": "public", **extra})
        assert status == 403
        assert reason.encode() in body
        audit = rows(log, "audit")[0]
        assert audit["reason"] == reason
        assert len(audit["excerpt"].encode()) <= 4096
        assert not upstream.received


def test_response_ids_attempt_isolation(make_gateway):
    with make_gateway() as (server, token, other, _):
        # A Responses-API body (`input`); chat-style `messages` is not an allowed key on this route.
        assert request(server, token, "/v1/responses", {"model": "public", "input": "hi"})[0] == 200
        owned = {"model": "public", "input": "next", "previous_response_id": "resp-owned"}
        assert request(server, token, "/v1/responses", owned)[0] == 200
        assert request(server, other, "/v1/responses", owned)[0] == 403


@pytest.mark.parametrize(
    "beta",
    ["web-search-2025", "web-fetch", "code-execution", "files-api", "mcp-client", "skills", "container"],
)
def test_beta_denied_and_logged(make_gateway, beta):
    with make_gateway() as (server, token, _, log):
        assert request(server, token, headers={"anthropic-beta": beta})[0] == 403
        # Refused, counted and digested; the caller's string itself is never logged (2026-11 audit S1).
        row = rows(log)[0]
        assert row["beta_values"] == [] and row["beta_values_dropped"] == 1
        assert len(row["beta_values_dropped_sha256"]) == 64 and beta not in json.dumps(row)


def raw_request(server, raw):
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=4) as stream:
        stream.sendall(raw)
        result = b""
        while chunk := stream.recv(8192):
            result += chunk
        return result


@pytest.mark.parametrize(
    "headers,body,status",
    [
        ("Transfer-Encoding: chunked\r\nContent-Length: 2", b"{}", 400),
        ("Content-Length: 2\r\nContent-Length: 2", b"{}", 400),
        ("Content-Length: -1", b"", 400),
        ("Content-Length: abc", b"", 400),
        ("", b"", 411),
        ("Content-Length: 999", b"", 413),
        ("Content-Length: 1", b"\xff", 400),
        ("Content-Length: 1", b"{", 400),
        ("Content-Length: 161", b"[" * 80 + b"0" + b"]" * 80, 400),
    ],
)
def test_bad_framing_and_json(make_gateway, upstream, headers, body, status):
    with make_gateway(max_body_bytes=256) as (server, token, _, log):
        raw = (
            f"POST /v1/responses HTTP/1.1\r\nHost: local\r\nAuthorization: Bearer {token}\r\nContent-Type: application/json\r\n{headers}\r\n\r\n".encode()
            + body
        )
        result = raw_request(server, raw)
        assert result.startswith(f"HTTP/1.1 {status}".encode()), result
        assert rows(log, "audit")[0]["reason"]
        assert not upstream.received


def test_rate_and_spend(make_gateway, upstream):
    with make_gateway(rate={"requests_per_minute": 1, "burst": 1, "max_concurrent": 1}) as (
        server,
        token,
        _,
        log,
    ):
        assert request(server, token)[0] == 200
        assert request(server, token)[0] == 429
        assert rows(log)[-1]["denied_reason"] == "rate_exceeded"
    prices = {"input": 1_000_000, "output": 1_000_000, "cache_read": 0, "cache_write": 0}
    upstream.body = {"model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    with make_gateway(pricing={"mapped": {**prices, "max_input_tokens": 1000}}, cap=10) as (
        server,
        token,
        _,
        log,
    ):
        assert request(server, token)[0] == 200
        assert request(server, token)[0] == 429
        assert rows(log)[0]["cost_micro_usd"] == 15
        assert rows(log)[0]["budget_overshoot_micro_usd"] == 5
        assert rows(log)[1]["denied_reason"] == "budget_exhausted"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_upstream_errors(make_gateway, upstream, status):
    upstream.status = status
    with make_gateway() as (server, token, _, log):
        code, headers, _ = request(server, token)
        assert code == status
        assert headers["retry-after"] == "2"
        assert rows(log)[0]["upstream_status"] == status
        assert rows(log)[0]["denied_reason"] is None


def test_redirect_refusal_timeout_response_cap(make_gateway, upstream):
    upstream.status = 302
    with make_gateway() as (server, token, _, log):
        assert request(server, token)[0] == 502
        assert rows(log)[0]["denied_reason"] == "upstream_redirect"
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
        with make_gateway(base_url=f"http://127.0.0.1:{port}") as (server, token, _, _):
            assert request(server, token)[0] == 502
    upstream.status = 200
    with make_gateway(max_response_bytes=10) as (server, token, _, _):
        assert request(server, token)[0] == 502
    upstream.mode = "timeout"
    with make_gateway(timeouts=Timeouts(1, 1, 1, 2)) as (server, token, _, _):
        assert request(server, token)[0] == 504
    upstream.release.set()


def test_unknown_token_and_self_hosted(make_gateway, upstream):
    with make_gateway(key="") as (server, token, _, log):
        assert request(server, "unknown")[0] == 401
        assert request(server, token)[0] == 200
        assert "Authorization" not in upstream.received[-1][1]
        assert rows(log)[-1]["cost_micro_usd"] is None
        assert rows(log)[-1]["output_tokens_per_second_milli"] is not None


def test_header_timeout(make_gateway):
    with make_gateway(header_timeout=1) as (server, _, _, log):
        result = raw_request(server, b"POST /v1/responses HTTP/1.1\r\nHost: local\r\n")
        assert result.startswith(b"HTTP/1.1 408")
        assert rows(log, "unauthenticated-audit")[0]["reason"] == "header_timeout"


@pytest.mark.parametrize("tail", [b"", b"Host: local\r\n", b"Host: local\r\nContent-Length: 0\r\n"])
def test_header_eof_never_processes(make_gateway, upstream, tail):
    with make_gateway() as (server, token, _, log):
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as stream:
            stream.sendall(
                f"POST /v1/responses HTTP/1.1\r\nAuthorization: Bearer {token}\r\n".encode() + tail
            )
            stream.shutdown(socket.SHUT_WR)
            response = http.client.HTTPResponse(stream)
            response.begin()
            assert response.status == 400
            response.read()
        assert rows(log, "unauthenticated")[0]["attempt"] is None
        assert rows(log, "unauthenticated")[0]["denied_reason"] == "incomplete_headers"
        assert not upstream.received


def test_priced_concurrent_reservation_before_forwarding(make_gateway, upstream):
    prices = {
        "mapped": {
            "input": 1_000_000,
            "output": 1_000_000,
            "cache_read": 0,
            "cache_write": 0,
            "max_input_tokens": 1000,
        }
    }
    upstream.mode = "block"
    upstream.body = {"model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    with make_gateway(pricing=prices, cap=10) as (server, token, _, log):
        completed = []
        worker = threading.Thread(target=lambda: completed.append(request(server, token)[0]))
        worker.start()
        try:
            assert upstream.entered.wait(5)
            fresh = TokenRegistry(server.registry.path)
            assert fresh.authenticate(token).spent == 5096
            assert request(server, token)[0] == 429
            assert rows(log)[-1]["denied_reason"] == "budget_exhausted"
            assert len(upstream.received) == 1
        finally:
            upstream.release.set()
            worker.join(5)
        assert completed == [200]
        attempt = server.registry.authenticate(token)
        assert attempt.spent == 15 and attempt.active == 0


def test_priced_socket_disconnect_drains_usage(make_gateway, upstream):
    prices = {
        "mapped": {
            "input": 1_000_000,
            "output": 1_000_000,
            "cache_read": 0,
            "cache_write": 0,
            "max_input_tokens": 1000,
        }
    }
    upstream.mode = "sse_gate"
    upstream.events = [
        {"model": "mapped", "choices": [{"delta": {"content": "hello"}}]},
        {"model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5}},
    ]
    with make_gateway(pricing=prices) as (server, token, _, log):
        recorded = threading.Event()
        original = log.write

        def record(*args, **kwargs):
            original(*args, **kwargs)
            recorded.set()

        log.write = record
        client = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)
        body = json.dumps({"model": "public", "stream": True}).encode()
        client.sendall(
            f"POST /v1/chat/completions HTTP/1.1\r\nAuthorization: Bearer {token}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        received = b""
        while b"hello" not in received:
            chunk = client.recv(8192)
            assert chunk
            received += chunk
        client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        client.close()
        upstream.release.set()
        assert recorded.wait(5)
        row = rows(log)[0]
        assert row["output_tokens"] == 5 and row["cost_micro_usd"] == 15
        assert server.registry.authenticate(token).active == 0


def _self_signed_localhost(directory: Path) -> tuple[Path, Path]:
    """A throwaway certificate for localhost, made per test: no private key is ever committed."""
    openssl = shutil.which("openssl")
    if openssl is None:
        if os.environ.get("CB_REQUIRE_OPENSSL") == "1":
            pytest.fail("CB_REQUIRE_OPENSSL=1 requires the openssl command for TLS tests")
        pytest.skip("the openssl command is needed to make a test certificate")
    cert, key = directory / "localhost.crt", directory / "localhost.key"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


def test_tls_failure_and_custom_ca(make_gateway, upstream, tmp_path):
    cert, key = _self_signed_localhost(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    upstream.socket = context.wrap_socket(upstream.socket, server_side=True)
    url = f"https://localhost:{upstream.server_port}/v1"
    with make_gateway(base_url=url) as (server, token, _, _):
        assert request(server, token)[0] == 502
        assert upstream.received == []
    with make_gateway(base_url=url) as (server, token, _, _):
        object.__setattr__(server.config.upstreams["stub"], "ca_file", str(cert))
        assert request(server, token)[0] == 200
        assert len(upstream.received) == 1


def test_concurrency_limit_and_global_cap(make_gateway, upstream):
    upstream.mode = "block"
    with make_gateway(rate={"requests_per_minute": 60, "burst": 10, "max_concurrent": 1}) as (
        server,
        token,
        _,
        log,
    ):
        completed = []
        worker = threading.Thread(target=lambda: completed.append(request(server, token)[0]))
        worker.start()
        try:
            assert upstream.entered.wait(5)
            assert request(server, token)[0] == 429
            assert rows(log)[-1]["denied_reason"] == "concurrency_exceeded"
        finally:
            upstream.release.set()
            worker.join(5)
        assert completed == [200]
    upstream.mode = "json"
    with make_gateway(max_connections=1, header_timeout=2) as (server, token, _, log):
        # Holding the only accept slot is deterministic, without a wall-clock assertion.
        assert server.slots.acquire(blocking=False)
        try:
            assert request(server, token)[0] == 429
            assert rows(log, "unauthenticated")[-1]["denied_reason"] == "global_connection_cap"
        finally:
            server.slots.release()


def test_idle_sse_timeout(make_gateway, upstream):
    upstream.mode = "sse_gate"
    with make_gateway(timeouts=Timeouts(1, 2, 1, 3)) as (server, token, _, log):
        code, _, body = request(server, token, body={"model": "public", "stream": True})
        assert code == 200 and b"hello" in body and b"[DONE]" not in body
        assert rows(log)[0]["denied_reason"] == "gateway_timeout"
    upstream.release.set()


def test_round4_idle_source_cannot_fill_all_connection_slots(make_gateway):
    with make_gateway(max_connections=8, max_preauth_per_source=2, header_timeout=3) as (
        server,
        token,
        _,
        _log,
    ):
        idle = [
            socket.create_connection(
                ("127.0.0.1", server.server_port), source_address=("127.0.0.2", 0), timeout=5
            )
            for _ in range(2)
        ]
        try:
            with socket.create_connection(
                ("127.0.0.1", server.server_port), source_address=("127.0.0.2", 0), timeout=5
            ) as rejected:
                assert b"source_connection_cap" in rejected.recv(4096)
            assert request(server, token, path="/v1/models", method="GET")[0] == 200
        finally:
            for stream in idle:
                stream.close()


def test_round4_authenticated_slow_body_connection_cap_is_attributed(make_gateway):
    with (
        make_gateway(max_connections_per_attempt=1, header_timeout=3) as (server, token, other, log),
        socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as slow,
    ):
        slow.sendall(
            f"POST /v1/chat/completions HTTP/1.1\r\nAuthorization: Bearer {token}\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n".encode()
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with server.connections.lock:
                if server.connections.attempts.get("attempt-a") == 1:
                    break
            time.sleep(0.01)
        else:
            pytest.fail("slow connection never authenticated")
        code, headers, _ = request(server, token, path="/v1/models", method="GET")
        assert code == 429 and headers["Retry-After"] == "1"
        denied = rows(log)[-1]
        assert denied["attempt"] == "attempt-a" and denied["denied_reason"] == "attempt_connection_cap"
        assert request(server, other, path="/v1/models", method="GET")[0] == 200


ROUND5_PRICES = {
    "mapped": {
        "input": 3_000_000,
        "output": 15_000_000,
        "cache_read": 0,
        "cache_write": 3_750_000,
        "max_input_tokens": 200_000,
    }
}


def record_event(log):
    recorded = threading.Event()
    original = log.write

    def write(*args, **kwargs):
        original(*args, **kwargs)
        recorded.set()

    log.write = write
    return recorded


@pytest.mark.parametrize("authenticated", [False, True])
def test_round5_eleven_denials_then_charged_timeout(make_gateway, upstream, authenticated):
    upstream.body = {"model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    with make_gateway(
        pricing=ROUND5_PRICES,
        cap=5_000_000,
        rate={"requests_per_minute": 1, "burst": 1},
        timeouts=Timeouts(1, 1, 1, 2),
    ) as (server, token, _, log):
        recorded = record_event(log)

        def call(credential):
            recorded.clear()
            result = request(server, credential, body={"model": "public", "max_completion_tokens": 7})
            assert recorded.wait(5)
            return result[0]

        assert call(token) == 200
        for _ in range(11):
            assert call(token if authenticated else "nope") == (429 if authenticated else 401)
        attempt = server.registry.authenticate(token)
        with server.registry.lock:
            attempt.credit = 1
        upstream.mode = "timeout"
        assert call(token) == 504
        assert (
            summarize(log.directory / "requests.jsonl")["attempt-a"]["cost_micro_usd"]
            == (attempt.spent)
            == 750_210
        )
        assert rows(log)[-1]["cost_micro_usd"] == 750_105


@pytest.mark.parametrize("mutation", ["expire", "delete"])
def test_round5_inflight_settlement_survives_ledger_change(make_gateway, upstream, mutation):
    upstream.mode = "block"
    upstream.body = {"model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    with make_gateway(pricing=ROUND5_PRICES, cap=5_000_000) as (server, token, _, log):
        recorded = record_event(log)
        completed = []
        worker = threading.Thread(target=lambda: completed.append(request(server, token)[0]))
        worker.start()
        try:
            assert upstream.entered.wait(5)
            attempt = server.registry.authenticate(token)
            if mutation == "expire":
                server.registry.clock = lambda: attempt.expires_at + 1
            else:
                data = json.loads(server.registry.path.read_text())
                data["tokens"] = {
                    key: value for key, value in data["tokens"].items() if value["attempt_id"] != "attempt-a"
                }
                server.registry.path.write_text(json.dumps(data))
        finally:
            upstream.release.set()
            worker.join(5)
        assert completed == [200] and recorded.wait(5)
        assert rows(log)[-1]["cost_micro_usd"] == attempt.spent == 105
        stored = json.loads(server.registry.path.read_text())["tokens"].values()
        retired = next(item for item in stored if item["attempt_id"] == "attempt-a")
        assert retired["spent"] == 105 and retired["tombstone"]
        assert server.registry.authenticate(token) is None


def test_round5_replayed_id_refreshes_before_eviction(make_gateway, upstream):
    with make_gateway() as (server, token, _, log):
        registry = server.registry
        attempt = registry.authenticate(token)
        permit = registry.acquire(attempt)
        registry.release(permit, response_ids=[f"id-{i:05}" for i in range(4096)])
        recorded = record_event(log)
        upstream.status = 429
        assert (
            request(
                server,
                token,
                "/v1/responses",
                {"model": "public", "input": [{"type": "item_reference", "id": "id-00000"}]},
            )[0]
            == 429
        )
        assert recorded.wait(5)
        permit = registry.acquire(attempt)
        registry.release(permit, response_ids=["new-id"])
        assert "id-00000" in attempt.response_ids and "id-00001" not in attempt.response_ids


def test_round5_unauthenticated_flood_has_separate_rotation(make_gateway):
    with make_gateway() as (server, token, _, original):
        log = Telemetry(original.directory, max_bytes=32_768, denial_burst=200)
        server.telemetry = log
        recorded = record_event(log)
        for _ in range(5):
            recorded.clear()
            assert request(server, token, path="/v1/models", method="GET")[0] == 200
            assert recorded.wait(5)
        before = (log.directory / "requests.jsonl").read_bytes()
        for _ in range(20):
            recorded.clear()
            assert request(server, "nope")[0] == 401
            assert recorded.wait(5)
        assert (log.directory / "requests.jsonl").read_bytes() == before
        assert (log.directory / "unauthenticated.jsonl.1").exists()
        assert sum(path.stat().st_size for path in log.directory.iterdir()) <= log.max_bytes


# --- Attempt provenance (bounded request metadata at the gateway boundary) ---

PROVENANCE_PRICING = {
    "mapped": {
        "input": 1000,
        "output": 2000,
        "cache_read": 100,
        "cache_write": 1250,
        "max_input_tokens": 1000,
    }
}
PROVENANCE_SECRET = "PROMPT-SECRET-7731"


def test_row_records_settings_pricing_and_no_content(make_gateway, upstream):
    body = {
        "model": "public",
        "messages": [{"role": "user", "content": PROVENANCE_SECRET}],
        "reasoning_effort": "high",
        "tools": [{"type": "function", "function": {"name": "tool-" + PROVENANCE_SECRET, "parameters": {}}}],
    }
    upstream.body = {
        "id": "r1",
        "model": "mapped",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "service_tier": "priority"},
    }
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        assert request(server, token, body=body)[0] == 200
        row = rows(log)[0]
        provenance = row["provenance"]
        assert provenance["settings"]["reasoning_effort"] == "high"
        assert provenance["settings"]["service_tier_requested"] == "unrequested"
        assert provenance["service_tier_effective"] == "priority"
        assert provenance["model_configured"] == "mapped"
        assert provenance["cost_basis"] == "metered_usage_estimate"
        assert provenance["ledger_debit_observed_micro_usd"] == row["cost_micro_usd"] == 1
        assert provenance["ledger_settlement"] == "confirmed" and provenance["usage_complete"] is True
        assert len(provenance["pricing_id"]) == 16
        assert provenance["rates_micro_usd_per_mtok"]["output"] == 2000
        assert set(provenance) <= {
            "version", "model_configured", "settings", "service_tier_effective", "cost_basis",
            "ledger_debit_observed_micro_usd", "ledger_settlement", "usage_complete", "pricing_id",
            "rates_micro_usd_per_mtok", "pricing_source", "pricing_as_of", "reasoning_tokens",
        }  # fmt: skip
        for file in log.directory.iterdir():
            text = file.read_text()
            assert PROVENANCE_SECRET not in text and REAL_KEY not in text and token not in text


def test_unreported_tier_is_unknown_and_unvalidated_request_has_no_provenance(make_gateway, upstream):
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        upstream.body = {"id": "r2", "model": "mapped", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        assert request(server, token, body={"model": "public", "messages": []})[0] == 200
        # service_tier stays a rejected key: the gateway never forwards a fast mode.
        status, _, _ = request(
            server, token, body={"model": "public", "messages": [], "service_tier": "priority"}
        )
        assert status == 403
        assert len(upstream.received) == 1
        ok, denied = rows(log)
        assert ok["provenance"]["service_tier_effective"] == "unknown"
        assert ok["provenance"]["settings"]["reasoning_effort"] == "unrequested"
        assert denied["denied_reason"] == "request_key" and denied["provenance"] is None


def test_unrecognised_provider_tier_string_is_not_recorded(make_gateway, upstream):
    upstream.body = {
        "id": "r1",
        "model": "mapped",
        "service_tier": PROVENANCE_SECRET,
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        request(server, token)
        assert rows(log)[0]["provenance"]["service_tier_effective"] == "unknown"
        assert PROVENANCE_SECRET not in (log.directory / "requests.jsonl").read_text()


def test_reservation_cost_is_labelled_an_upper_bound(make_gateway, upstream):
    upstream.body = {"id": "r1", "model": "mapped"}  # no usage reported
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        request(server, token)
        row = rows(log)[0]
        assert row["provenance"]["cost_basis"] == "reservation_upper_bound"
        assert row["cost_micro_usd"] > 0


def test_unpriced_upstream_reports_no_cost_or_pricing(make_gateway):
    with make_gateway("openai") as (server, token, _, log):
        request(server, token)
        provenance = rows(log)[0]["provenance"]
        assert provenance["cost_basis"] == "unpriced" and provenance["pricing_id"] is None
        assert "rates_micro_usd_per_mtok" not in provenance


def test_reasoning_tokens_observed_vs_not_reported(make_gateway, upstream):
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        upstream.body = {
            "id": "r1",
            "model": "mapped",
            "usage": {
                "prompt_tokens": 4,
                "completion_tokens": 9,
                "completion_tokens_details": {"reasoning_tokens": 6},
            },
        }
        request(server, token)
        upstream.body = {"id": "r2", "model": "mapped", "usage": {"prompt_tokens": 4, "completion_tokens": 9}}
        request(server, token)
        upstream.body = {
            "id": "r3",
            "model": "mapped",
            "usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "completion_tokens_details": {"reasoning_tokens": PROVENANCE_SECRET},
            },
        }
        request(server, token)
        observed, unreported, hostile = (r["provenance"]["reasoning_tokens"] for r in rows(log))
        assert (observed, unreported, hostile) == (6, None, None)
        group = summarize(log.directory / "requests.jsonl")["attempt-a"]["configurations"]
        assert len(group) == 1 and group[0]["requests"] == 3
        # Two of three requests did not report it, so the total is null, not a partial 6.
        assert group[0]["reasoning_tokens"] is None
        assert group[0]["reasoning_tokens_observed_subtotal"] == 6
        assert group[0]["reasoning_unreported_requests"] == 2


def test_pricing_source_and_date_are_unknown_unless_declared(make_gateway, upstream):
    with make_gateway("openai", pricing=PROVENANCE_PRICING) as (server, token, _, log):
        upstream.body = {"id": "r1", "model": "mapped", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        request(server, token)
        provenance = rows(log)[0]["provenance"]
        assert provenance["pricing_source"] == provenance["pricing_as_of"] == "unknown"
        config = summarize(log.directory / "requests.jsonl")["attempt-a"]["configurations"][0]
        assert config["pricing_source"] == config["pricing_as_of"] == "unknown"


def _pricing_config(tmp_path, extra):
    from cb_harness.gateway.config import load_config

    path = tmp_path / "u.toml"
    path.write_text(
        '[upstreams.u]\napi_style="openai"\nbase_url="https://api.example.com/v1"\nkey_env=""\n'
        + extra
        + '[upstreams.u.models]\nm="up"\n[upstreams.u.pricing.up]\n'
        "input=1\noutput=2\ncache_read=1\ncache_write=1\nmax_input_tokens=10\n"
    )
    return load_config(path).upstreams["u"]


def test_pricing_labels_load_and_are_logged_when_declared(tmp_path):
    from cb_harness.gateway.usage import pricing_snapshot

    assert _pricing_config(tmp_path, "").pricing_source is None  # existing configs keep loading
    declared = _pricing_config(tmp_path, 'pricing_source="vendor-price-page"\npricing_as_of="2026-10-24"\n')
    snapshot = pricing_snapshot(declared, "up")
    assert (snapshot["pricing_source"], snapshot["pricing_as_of"]) == ("vendor-price-page", "2026-10-24")
    assert pricing_snapshot(_pricing_config(tmp_path, ""), "up")["pricing_as_of"] == "unknown"


@pytest.mark.parametrize(
    "extra",
    [
        'pricing_source="https://billing.example.com/key=abc"\n',
        'pricing_source="has space"\n',
        'pricing_source=""\n',
        "pricing_source=5\n",
        'pricing_as_of="2026-13-45"\n',
        'pricing_as_of="yesterday"\n',
        "pricing_as_of=20261024\n",
    ],
)
def test_pricing_labels_reject_unbounded_or_invalid_values(tmp_path, extra):
    with pytest.raises(ValueError):
        _pricing_config(tmp_path, extra)


def _mapped_body(**usage):
    return {"id": "r1", "model": "mapped", "usage": {"prompt_tokens": 10, "completion_tokens": 5, **usage}}


def test_pre_permit_denials_on_a_priced_upstream_are_not_charged(make_gateway, upstream):
    upstream.body = _mapped_body()
    with make_gateway(pricing=PROVENANCE_PRICING, cap=1) as (server, token, _, log):
        assert request(server, token)[0] == 200  # settles at cost 1 == cap, so the next request is refused
        assert request(server, token)[0] == 429
        ok, denied = rows(log)
        assert (
            denied["denied_reason"] in ("budget_exhausted", "rate_exceeded")
            and not denied["provider_contacted"]
        )
        assert denied["provenance"]["cost_basis"] == "not_charged"
        assert denied["provenance"]["ledger_settlement"] == "no_permit"
        assert denied["provenance"]["ledger_debit_observed_micro_usd"] is None
        assert ok["provenance"]["cost_basis"] == "metered_usage_estimate"
        (group,) = summarize(log.directory / "requests.jsonl")["attempt-a"]["configurations"]
        assert group["cost_complete"] is True and group["cost_micro_usd"] == ok["cost_micro_usd"] == 1


def test_unpriced_model_prepermit_denial_has_exact_zero_cost(make_gateway, upstream):
    other = {"other": PROVENANCE_PRICING["mapped"]}
    with make_gateway(pricing=other) as (server, token, _, log):
        assert request(server, token)[0] == 403
        row = rows(log)[0]
        assert (
            row["denied_reason"] == "unpriced_model"
            and row["provenance"]["cost_basis"] == "not_charged"
        )
        assert row["provenance"]["pricing_id"] is None and not upstream.received


def test_settlement_failure_is_labelled_unconfirmed_and_claims_no_debit(make_gateway, upstream):
    upstream.body = _mapped_body()
    with make_gateway(pricing=PROVENANCE_PRICING) as (server, token, _, log):

        def broken(*args, **kwargs):
            raise OSError("ledger write failed")

        server.registry.release = broken
        assert request(server, token)[0] == 200
        row = rows(log)[0]
        assert row["denied_reason"] == "registry_unavailable"
        provenance = row["provenance"]
        assert provenance["cost_basis"] == "reservation_settlement_unconfirmed"
        assert provenance["ledger_settlement"] == "unconfirmed"
        assert provenance["ledger_debit_observed_micro_usd"] is None
        (group,) = summarize(log.directory / "requests.jsonl")["attempt-a"]["configurations"]
        assert group["cost_bases"] == {"reservation_settlement_unconfirmed": 1}
        assert (
            summarize(log.directory / "requests.jsonl")["attempt-a"]["observed_debit_highwater_micro_usd"]
            is None
        )


def test_late_unrecognised_tier_resets_instead_of_leaving_a_stale_tier(make_gateway, upstream):
    upstream.mode = "sse"
    upstream.events = [
        {"id": "r1", "model": "mapped", "service_tier": "priority", "choices": [{"delta": {"content": "x"}}]},
        {
            "id": "r1",
            "model": "mapped",
            "service_tier": PROVENANCE_SECRET,
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        },
    ]
    with make_gateway(pricing=PROVENANCE_PRICING) as (server, token, _, log):
        assert request(server, token, body={"model": "public", "messages": [], "stream": True})[0] == 200
        assert rows(log)[0]["provenance"]["service_tier_effective"] == "unknown"
        assert PROVENANCE_SECRET not in (log.directory / "requests.jsonl").read_text()
    upstream.events[1]["service_tier"] = "default"  # a later recognised report replaces the earlier one
    with make_gateway(pricing=PROVENANCE_PRICING) as (server, token, _, log):
        request(server, token, body={"model": "public", "messages": [], "stream": True})
        assert rows(log)[0]["provenance"]["service_tier_effective"] == "default"


def test_partial_stream_is_labelled_incomplete_with_reservation_cost(make_gateway, upstream):
    upstream.mode = "sse"
    upstream.events = [{"id": "r1", "model": "mapped", "choices": [{"delta": {"content": "x"}}]}]  # no usage
    with make_gateway(pricing=PROVENANCE_PRICING) as (server, token, _, log):
        request(server, token, body={"model": "public", "messages": [], "stream": True})
        provenance = rows(log)[0]["provenance"]
        assert provenance["usage_complete"] is False
        assert provenance["cost_basis"] == "reservation_upper_bound"


def test_concurrent_requests_keep_their_own_settings_and_debit_is_not_actual_spend(make_gateway, upstream):
    efforts = ["low", "high", "low", "high"]
    upstream.mode = "block"
    upstream.body = _mapped_body()
    with make_gateway(pricing=PROVENANCE_PRICING, cap=10_000, rate={"max_concurrent": 4}) as (
        server,
        token,
        _,
        log,
    ):
        results = []
        workers = [
            threading.Thread(
                target=lambda e=e: results.append(
                    request(server, token, body={"model": "public", "messages": [], "reasoning_effort": e})[0]
                )
            )
            for e in efforts
        ]
        for worker in workers:
            worker.start()
        deadline = time.time() + 5
        while len(upstream.received) < len(efforts) and time.time() < deadline:
            time.sleep(0.01)
        assert len(upstream.received) == len(efforts)  # all four were in flight together
        upstream.release.set()
        for worker in workers:
            worker.join(5)
        assert results == [200] * len(efforts)
        logged = rows(log)
        assert sorted(r["provenance"]["settings"]["reasoning_effort"] for r in logged) == sorted(efforts)
        groups = summarize(log.directory / "requests.jsonl", ledger=server.registry)["attempt-a"]
        assert {c["reasoning_effort"]: c["requests"] for c in groups["configurations"]} == {
            "low": 2,
            "high": 2,
        }
        # Early settlements saw the others' reservations, so observed debit exceeds real cost...
        assert groups["observed_debit_highwater_micro_usd"] > groups["cost_micro_usd"] == 4
        # ...and only the final ledger is the authoritative spend.
        assert groups["ledger_spend_micro_usd"] == 4 and groups["cost_matches_ledger"] is True
