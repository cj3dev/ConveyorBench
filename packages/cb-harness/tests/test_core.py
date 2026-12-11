import stat

import pytest
from cb_harness.gateway.config import load_config
from cb_harness.gateway.policy import Denied, check_request, parse_body, route
from cb_harness.gateway.telemetry import summarize
from cb_harness.gateway.tokens import TokenRegistry


def test_config_and_secrets(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("""[upstreams.local]
api_style = "openai"
base_url = "http://127.0.0.1:8000/v1"
key_env = "TEST_KEY"
allow_insecure_http = true
[upstreams.local.models]
public = "private-model"
""")
    config = load_config(path, environ={"TEST_KEY": "super-secret"})
    assert config.upstreams["local"].key == "super-secret"
    assert "super-secret" not in repr(config)
    path.write_text(path.read_text().replace("127.0.0.1", "8.8.8.8"))
    with pytest.raises(ValueError):
        load_config(path, environ={"TEST_KEY": "super-secret"})


def test_tokens_hash_only_expiry_rate_and_shared_attempt(tmp_path):
    now = [100]
    registry = TokenRegistry(tmp_path / "tokens.json", clock=lambda: now[0])
    token = registry.mint(
        "a", "u", ["m"], 10, 200, {"requests_per_minute": 60, "burst": 1, "max_concurrent": 1}
    )
    assert len(token) >= 43
    assert token not in registry.path.read_text()
    assert stat.S_IMODE(registry.path.stat().st_mode) == 0o600
    attempt = registry.authenticate(token)
    assert attempt.attempt_id == "a"
    permit = registry.acquire(attempt)
    assert not isinstance(permit, str)
    assert registry.acquire(attempt) == "concurrency_exceeded"
    registry.release(permit, cost=11)
    assert registry.acquire(attempt) == "budget_exhausted"
    with pytest.raises(ValueError):
        registry.mint("a", "u", ["m"], 10, 200, {})
    now[0] = 201
    assert registry.authenticate(token) is None
    assert registry.authenticate("unknown") is None


@pytest.mark.parametrize(
    "target",
    [
        "http://x/v1/messages",
        "/v1//messages",
        "/v1/../messages",
        "/v1/%2emessages",
        "/v1%2fmessages",
        "/v1/Messages",
        "/v1/messages?x=1",
        "/v1/messages#x",
        "/v1\\messages",
        "/v1/files",
    ],
)
def test_denied_routes(target):
    with pytest.raises(Denied):
        route("POST", target)


@pytest.mark.parametrize(
    "body",
    [
        {"tools": [{"type": "web_search"}]},
        {"mcp_servers": []},
        {"container": None},
        {"web_search_options": {}},
        {"conversation": "x"},
        {"prompt": {}},
        {"background": False},
        {"previous_response_id": "foreign"},
        {"input": [{"type": "input_file", "file_id": "file-x"}]},
        {"messages": [{"content": [{"source": {"type": "url", "url": "https://x"}}]}]},
        {"input": [{"type": "input_image", "image_url": "https://x"}]},
        {"messages": [{"content": [{"type": "server_tool_use"}]}]},
    ],
)
def test_request_denials(body):
    with pytest.raises(Denied):
        check_request({"model": "m", **body}, "openai", {"m": "mapped"}, set())


def test_json_and_safe_tools():
    for raw in [b"\xff", b"{", b'{"x":NaN}', b'{"model":"m","model":"other"}', b"[" * 80 + b"0" + b"]" * 80]:
        with pytest.raises(Denied):
            parse_body(raw, max_depth=32)
    result = check_request(
        {
            "model": "m",
            "stream": True,
            "tools": [{"type": "function"}],
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,eA=="}}],
                }
            ],
        },
        "openai",
        {"m": "mapped"},
        set(),
        route_name="/v1/chat/completions",
    )
    assert result["model"] == "mapped"
    assert result["stream_options"]["include_usage"] is True


def test_summarize_throttle():
    rows = [
        {"attempt": "a", "start_utc_ms": 100, "status": 429, "upstream_status": 429, "cost_micro_usd": 2},
        {"attempt": "a", "start_utc_ms": 500, "status": 429, "upstream_status": None},
        {"attempt": "a", "start_utc_ms": 600, "status": 503, "upstream_status": 503},
        {"attempt": "b", "start_utc_ms": 1000, "status": 200},
    ]
    result = summarize(rows, attempt_ends={"a": 900})
    # 100 -> 500 (the next request). Nothing follows the 503 at 600, so its tail counts zero.
    assert result["a"]["throttle_ms"] == 400
    assert result["a"]["gateway_limit_ms"] == 100
    assert result["a"]["cost_micro_usd"] == 2
    assert result["b"]["throttle_ms"] == 0
