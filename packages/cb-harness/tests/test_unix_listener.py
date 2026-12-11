"""AF_UNIX gateway listener (sealed attempts: --network none + one mounted socket) and token revocation."""

import http.client
import json
import os
import socket
import stat
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
from cb_harness.gateway.__main__ import listen_address, main
from cb_harness.gateway.config import Config, Timeouts, Upstream
from cb_harness.gateway.server import GatewayServer, source_of
from cb_harness.gateway.telemetry import Telemetry
from cb_harness.gateway.tokens import TokenRegistry
from test_gateway import REAL_KEY, Stub, serving

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


@pytest.fixture
def stub():
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    except PermissionError:
        pytest.skip("sandbox denies AF_INET socket creation")
    server.daemon_threads = True
    server.received, server.mode, server.status, server.body, server.events = [], "json", 200, None, None
    server.entered, server.release = threading.Event(), threading.Event()
    with serving(server):
        yield server


def make_config(stub, style="anthropic"):
    upstream = Upstream(
        "stub",
        style,
        f"http://127.0.0.1:{stub.server_address[1]}",
        {"public": "actual"},
        REAL_KEY,
        None,
        Timeouts(connect=2, first_byte=5, idle=5, total=10),
        None,
        True,
    )
    return Config({"stub": upstream})


def request_body(style):
    if style == "anthropic":
        return {"model": "public", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}
    return {"model": "public", "input": "hi"}


@pytest.fixture
def unix_gateway(tmp_path, stub):
    sock_dir = tmp_path / "s"
    sock_dir.mkdir(mode=0o700)
    path = sock_dir / "gw.sock"
    if len(str(path).encode()) > 100:
        pytest.skip("tmp path too long for AF_UNIX")
    registry = TokenRegistry(tmp_path / "tokens.json")
    token = registry.mint("attempt-u", "stub", ["public"], 1000, int(time.time()) + 600, {})
    telemetry = Telemetry(tmp_path / "logs", secrets=[REAL_KEY])
    server = GatewayServer(("unix", str(path)), make_config(stub), registry, telemetry)
    with serving(server):
        yield server, path, token, registry, telemetry


def test_unix_socket_is_private_and_forwards(unix_gateway, stub):
    server, path, token, _registry, telemetry = unix_gateway
    assert stat.S_ISSOCK(os.lstat(path).st_mode)
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    assert server.server_name == "unix" and server.server_port == 0
    connection = UnixConnection(str(path))
    connection.request(
        "POST",
        "/v1/messages",
        body=json.dumps(request_body("anthropic")),
        headers={"x-api-key": token, "content-type": "application/json"},
    )
    response = connection.getresponse()
    body = response.read()
    assert response.status == 200, body
    assert REAL_KEY.encode() not in body
    assert stub.received[0][0] == "/v1/messages"
    assert stub.received[0][1].get("x-api-key") == REAL_KEY
    rows = [
        json.loads(line)
        for line in (telemetry.directory / "requests.jsonl").read_text().splitlines()
        if line.startswith("{")
    ]
    assert rows[-1]["attempt"] == "attempt-u" and rows[-1]["status"] == 200
    for file in telemetry.directory.iterdir():
        text = file.read_text()
        assert REAL_KEY not in text and token not in text


def test_unix_source_is_one_owner_and_caps_apply(unix_gateway):
    server, path, *_ = unix_gateway
    assert source_of("") == "unix" and source_of(None) == "unix" and source_of(("1.2.3.4", 5)) == "1.2.3.4"
    # Unauthenticated idle connections count against one shared source bucket.
    idle = []
    try:
        for _ in range(server.config.max_preauth_per_source):
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(5)
            s.connect(str(path))
            idle.append(s)
        extra = socket.socket(socket.AF_UNIX)
        extra.settimeout(5)
        extra.connect(str(path))
        idle.append(extra)
        data = extra.recv(4096)
        assert data.startswith(b"HTTP/1.1 429")
        assert b"source_connection_cap" in data
    finally:
        for s in idle:
            s.close()


def test_unix_listener_replaces_stale_socket_but_never_a_file(tmp_path, stub):
    path = tmp_path / "gw.sock"
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(path))
    stale.close()
    registry = TokenRegistry(tmp_path / "tokens.json")
    telemetry = Telemetry(tmp_path / "logs", secrets=[REAL_KEY])
    server = GatewayServer(("unix", str(path)), make_config(stub), registry, telemetry)
    server.server_close()
    assert not path.exists(), "server_close removes its own socket"
    path.write_text("not a socket")
    with pytest.raises(OSError):
        GatewayServer(("unix", str(path)), make_config(stub), registry, telemetry)
    assert path.read_text() == "not a socket"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("unix:/run/cb/gw.sock", ("unix", "/run/cb/gw.sock")),
        ("127.0.0.1:8080", ("127.0.0.1", 8080)),
    ],
)
def test_listen_address_accepts_unix_prefix(value, expected):
    assert listen_address(value, False) == expected


@pytest.mark.parametrize("value", ["unix:relative/gw.sock", "unix:", "unix:/" + "a" * 120])
def test_listen_address_rejects_bad_unix_paths(value):
    with pytest.raises(ValueError):
        listen_address(value, False)


def test_revoke_tombstones_but_keeps_spend(tmp_path):
    registry = TokenRegistry(tmp_path / "tokens.json")
    token = registry.mint("attempt-r", "stub", ["public"], 1000, int(time.time()) + 600, {})
    attempt = registry.authenticate(token)
    permit = registry.acquire(attempt, reserve=7)
    assert registry.release(permit, cost=5)
    assert registry.revoke("attempt-r") is True
    assert registry.authenticate(token) is None
    item = next(iter(json.loads((tmp_path / "tokens.json").read_text())["tokens"].values()))
    assert item["tombstone"] is True and item["spent"] == 5 and item["attempt_id"] == "attempt-r"
    assert registry.revoke("attempt-r") is True  # idempotent
    assert registry.revoke("missing") is False
    # A second registry (the serving process) sees the tombstone on its next authentication.
    assert TokenRegistry(tmp_path / "tokens.json").authenticate(token) is None


def test_revoke_cli(tmp_path, capsys):
    ledger = tmp_path / "tokens.json"
    registry = TokenRegistry(ledger)
    registry.mint("attempt-c", "stub", ["public"], 1000, int(time.time()) + 600, {})
    assert main(["revoke", "--tokens", str(ledger), "--attempt-id", "attempt-c"]) == 0
    assert main(["revoke", "--tokens", str(ledger), "--attempt-id", "nobody"]) == 1
    assert "attempt-c" not in capsys.readouterr().out
