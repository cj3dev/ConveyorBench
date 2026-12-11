import json
from dataclasses import replace
from pathlib import Path

import pytest
from cb_harness.gateway.__main__ import listen_address, main
from cb_harness.gateway.config import load_config
from cb_harness.gateway.policy import Denied, check_request, parse_body
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import TokenRegistry
from cb_harness.gateway.usage import Usage


def test_nonfinite_exponents_denied():
    with pytest.raises(Denied):
        parse_body(b'{"model":"public","temperature":1e999}')


def test_huge_flat_json_is_bounded_before_decode():
    with pytest.raises(Denied, match="json_complexity"):
        parse_body(b'{"input":[' + b"0," * 200001 + b"0]}")


@pytest.mark.parametrize(
    "style,tools,allowed",
    [
        ("anthropic", [{"name": "local", "input_schema": {"type": "object"}}], True),
        ("anthropic", [{"type": "custom"}], True),
        ("anthropic", [{"type": "web_search_20250305"}], False),
        ("openai", [{"type": "function"}], True),
        ("openai", [{"type": "custom"}], True),
        ("openai", [{"type": "local_shell"}], False),
        ("openai", [{"name": "no-type"}], False),
    ],
)
def test_client_tool_styles(style, tools, allowed):
    body = {"model": "m", "tools": tools}
    if allowed:
        assert check_request(body, style, {"m": "upstream"}, set())["tools"] == tools
    else:
        with pytest.raises(Denied):
            check_request(body, style, {"m": "upstream"}, set())


def test_local_shell_opt_in_and_inline_parts():
    body = {
        "model": "m",
        "tools": [{"type": "local_shell"}],
        "input": [{"type": "input_file", "file_data": "data:text/plain;base64,eA=="}],
    }
    result = check_request(
        body, "openai", {"m": "mapped"}, set(), openai_tool_types=("function", "custom", "local_shell")
    )
    assert result["model"] == "mapped" and body["model"] == "m"


@pytest.mark.parametrize(
    "host", ["8.8.8.8", "169.254.1.1", "100.64.1.1", "0.0.0.0", "private.example", "[2001:4860:4860::8888]"]
)
def test_http_refuses_non_private(tmp_path, host):
    path = tmp_path / "u.toml"
    path.write_text(
        f'[upstreams.u]\napi_style="openai"\nbase_url="http://{host}/v1"\nallow_insecure_http=true\nkey_env=""\n[upstreams.u.models]\nm="upstream"\n'
    )
    with pytest.raises(ValueError):
        load_config(path)


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "localhost", "10.0.0.1", "172.16.0.1", "192.168.0.1", "[::1]", "[fd00::1]"]
)
def test_http_private_opt_in(tmp_path, host):
    path = tmp_path / "u.toml"
    text = f'[upstreams.u]\napi_style="openai"\nbase_url="http://{host}/v1"\nallow_insecure_http=true\nkey_env=""\n[upstreams.u.models]\nm="upstream"\n'
    path.write_text(text)
    assert load_config(path).upstreams["u"].key == ""
    path.write_text(text.replace("true", "false"))
    with pytest.raises(ValueError):
        load_config(path)


def test_example_config_loads_without_key_disclosure():
    path = Path(__file__).parents[1] / "src/cb_harness/gateway/upstreams.example.toml"
    config = load_config(
        path,
        environ={
            "CB_OPENAI_KEY": "openai-secret",
            "CB_ANTHROPIC_KEY": "anthropic-secret",
            "CB_AGGREGATOR_KEY": "aggregator-secret",
        },
    )
    assert len(config.upstreams) == 9
    assert config.upstreams["vllm"].self_hosted["server_name"] == "vLLM"
    assert "openai-secret" not in repr(config)


def test_cli_and_listen_safety(tmp_path, capsys):
    assert listen_address("127.0.0.1:0", False) == ("127.0.0.1", 0)
    assert listen_address("0.0.0.0:8080", True) == ("0.0.0.0", 8080)
    for address in ("0.0.0.0:8080", "10.0.0.1:8080", "evil.example:8000", "127.0.0.1:99999"):
        with pytest.raises(ValueError):
            listen_address(address, False)
    assert (
        main(
            [
                "serve",
                "--config",
                "/nonexistent",
                "--tokens",
                str(tmp_path / "tokens"),
                "--log-dir",
                str(tmp_path / "logs"),
            ]
        )
        == 2
    )
    assert "invalid configuration" in capsys.readouterr().err
    log = tmp_path / "requests.jsonl"
    log.write_text('{"attempt":"a","start_utc_ms":1,"status":200}\n')
    assert main(["summarize", str(log)]) == 0
    assert json.loads(capsys.readouterr().out)["a"]["requests"] == 1


def test_redaction_and_no_prompt_in_audit(tmp_path):
    logger = Telemetry(tmp_path, secrets=["provider-key"])
    logger.write(
        {"attempt": "provider-key", "value": "attempt-token"},
        audit={"excerpt": "provider-key"},
        extra_secrets=["attempt-token"],
    )
    for file in tmp_path.iterdir():
        assert "provider-key" not in file.read_text() and "attempt-token" not in file.read_text()
        json.loads(file.read_text())


def test_usage_cost_cache_styles_and_missing():
    from cb_harness.gateway.config import Upstream

    prices = {"input": 1_000_000, "output": 2_000_000, "cache_read": 100_000, "cache_write": 2_000_000}
    upstream = Upstream(
        "u", "openai", "https://example.invalid", {}, pricing={"m": {**prices, "max_input_tokens": 1000}}
    )
    usage = Usage()
    assert usage.cost(upstream) is None
    usage.observe(
        {
            "model": "m",
            "usage": {"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 2}},
        }
    )
    usage.complete = True
    assert usage.cost(upstream) == 19  # ceil(8 + 10 + .2)
    assert usage.cost(replace(upstream, api_style="anthropic")) == 21  # ceil(10 + 10 + .2)
    assert usage.cost(replace(upstream, self_hosted={"server_name": "stub"})) is None


def test_throttle_final_end_and_missing_end(tmp_path):
    row = {"attempt": "a", "start_utc_ms": 100, "status": 503, "upstream_status": 503, "latency_ms": 25}
    retry = {"attempt": "a", "start_utc_ms": 400, "status": 200}
    # The wait runs to the retry, bounded by the attempt end; with no retry it is zero (2026-11 audit S4).
    assert summarize([row, retry], attempt_ends={"a": 200})["a"]["throttle_ms"] == 75
    assert summarize([row, retry], attempt_ends={"a": 900})["a"]["throttle_ms"] == 275
    assert summarize([row], attempt_ends={"a": 200})["a"]["throttle_ms"] == 0
    assert summarize([row])["a"]["throttle_ms"] == 0
    assert summarize([row])["a"]["throttle_incomplete"] is True


def test_rate_clock_no_sleep_and_offline_mint_reload(tmp_path):
    now = [100]
    ticks = [0]
    registry = TokenRegistry(tmp_path / "tokens", clock=lambda: now[0], monotonic=lambda: ticks[0])
    second = TokenRegistry(registry.path, clock=lambda: now[0], monotonic=lambda: ticks[0])
    token = second.mint("a", "u", ["m"], 100, 200, {"requests_per_minute": 2, "burst": 1})
    attempt = registry.authenticate(token)
    permit = registry.acquire(attempt)
    assert not isinstance(permit, str)
    registry.release(permit)
    assert registry.acquire(attempt) == "rate_exceeded"
    ticks[0] = 30
    permit = registry.acquire(attempt)
    assert not isinstance(permit, str)
    registry.release(permit)
    now[0] = 200
    assert registry.acquire(attempt) == "expired_token"


def test_json_surrogates_rejected_before_forwarding():
    with pytest.raises(Denied, match="invalid_json"):
        parse_body(b'{"model":"m","input":"\\ud800"}')


def test_upstream_surrogate_model_cannot_break_telemetry(tmp_path):
    usage = Usage()
    usage.parse(b'{"model":"\\ud800","usage":{"output_tokens":1}}')
    logger = Telemetry(tmp_path)
    logger.write({"attempt": "a", "model_upstream": usage.model})
    assert (tmp_path / "requests.jsonl").read_text()
