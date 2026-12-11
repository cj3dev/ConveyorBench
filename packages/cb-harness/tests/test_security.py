"""Regressions for gateway-findings.md (security fix round)."""

import json
import threading
from dataclasses import replace

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.config import load_config
from cb_harness.gateway.policy import Denied, check_request, parse_body
from cb_harness.gateway.tokens import TokenRegistry
from cb_harness.gateway.usage import Usage
from test_memory_http import KeepBytes, Timer, UpstreamResponse

memory = memory_http.memory


def checked(body, *, route="/v1/responses", known=(), **kwargs):
    return check_request(
        {"model": "m", **body},
        "anthropic" if route.startswith("/v1/messages") else "openai",
        {"m": "mapped"},
        set(known),
        route_name=route,
        **kwargs,
    )


@pytest.mark.parametrize(
    "route", ["/v1/responses", "/v1/chat/completions", "/v1/messages", "/v1/messages/count_tokens"]
)
@pytest.mark.parametrize(
    "extra",
    [
        {"future_feature": True},
        {"include": ["web_search_call.action.sources"]},
        {"service_tier": "priority"},
    ],
)
def test_top_level_allowlist(route, extra):
    with pytest.raises(Denied):
        checked(extra, route=route)


@pytest.mark.parametrize(
    "kind",
    [
        "mcp_tool_use",
        "mcp_approval_request",
        "mcp_approval_response",
        "mcp_list_tools",
        "container_upload",
        "future_server_feature",
    ],
)
@pytest.mark.parametrize("route", ["/v1/responses", "/v1/chat/completions", "/v1/messages"])
def test_history_type_allowlist(kind, route):
    body = (
        {"input": [{"type": kind}]}
        if route == "/v1/responses"
        else {"messages": [{"role": "user", "content": [{"type": kind}]}]}
    )
    with pytest.raises(Denied):
        checked(body, route=route)


@pytest.mark.parametrize(
    "item",
    [
        {"type": "item_reference", "id": "foreign"},
        {"type": "message", "id": "foreign", "role": "assistant", "content": []},
    ],
)
def test_foreign_input_item_id_denied(item):
    with pytest.raises(Denied):
        checked({"input": [item]})


def test_output_item_ids_observed():
    usage = Usage()
    usage.observe({"id": "resp", "output": [{"id": "msg"}, {"id": "fc"}]})
    usage.observe({"type": "response.output_item.done", "item": {"id": "rs"}})
    assert {"resp", "msg", "fc", "rs"} <= usage.ids


@pytest.mark.parametrize("value", [True, False, None])
def test_store_is_always_false(value):
    assert checked({"store": value})["store"] is False


@pytest.mark.parametrize("beta", ["context-1m-2025-08-07", "extended-cache-ttl-2025-04-11", "future-beta"])
def test_beta_default_deny(memory, beta):
    assert memory.run(headers={"openai-beta": beta})[0] == 403
    assert not memory.requests


def test_beta_wrong_provider_denied_even_if_allowed(memory):
    memory.server.config = replace(memory.server.config, beta_allowlist=("safe-beta",))
    assert memory.run(headers={"anthropic-beta": "safe-beta"})[0] == 403
    assert not memory.requests


def test_parse_byte_cap_precedes_decode():
    with pytest.raises(Denied, match="body_too_large"):
        parse_body(b"x" * 100, max_bytes=32)


def test_parse_cumulative_decoded_string_cap():
    with pytest.raises(Denied, match="json_string_bytes"):
        parse_body(b'{"x":["aaaa","bbbb"]}', max_string_bytes=8)


@pytest.mark.parametrize("ending", [b"", b"\r\n", b"\n\n"])
def test_incomplete_headers_never_processed(memory, ending):
    raw = b"POST /v1/responses HTTP/1.1\r\nHost: gateway" + ending
    code, _, _, row = memory.run(raw=raw)
    assert code == 400 and row["denied_reason"] == "incomplete_headers"
    assert row["attempt"] is None and not memory.requests


def test_header_timeout_precedes_authentication(memory, monkeypatch):
    original = KeepBytes.readline

    def timeout_after_request_line(stream, *args):
        if stream.tell() > 0:
            Timer.instances[0].callback()
            return b""
        return original(stream, *args)

    monkeypatch.setattr(KeepBytes, "readline", timeout_after_request_line)
    code, _, _, row = memory.run(raw=b"POST /v1/responses HTTP/1.1\r\nHost: gateway\r\n")
    assert code == 408 and row["denied_reason"] == "header_timeout"
    assert row["attempt"] is None and not memory.requests


PRICES = {
    "input": 1_000_000,
    "output": 2_000_000,
    "cache_read": 100_000,
    "cache_write": 3_000_000,
    "max_input_tokens": 1000,
}


def priced(memory):
    upstream = replace(memory.server.config.upstreams["u"], pricing={"mapped": PRICES})
    memory.server.config = replace(memory.server.config, upstreams={"u": upstream})
    return memory.server.registry.authenticate(memory.token)


@pytest.mark.parametrize(
    "route,key",
    [
        ("/v1/responses", "max_output_tokens"),
        ("/v1/messages", "max_tokens"),
        ("/v1/chat/completions", "max_completion_tokens"),
    ],
)
def test_output_bound_injected_and_clamped(route, key):
    assert checked({}, route=route, max_output_tokens=32)[key] == 32
    assert checked({key: 999999}, route=route, max_output_tokens=32)[key] == 32


@pytest.mark.parametrize("n", [2, 8, True, 0])
def test_multiple_generations_denied(n):
    with pytest.raises(Denied):
        checked({"n": n}, route="/v1/chat/completions")


def test_reservation_blocks_concurrent_overshoot_and_survives_restart(tmp_path):
    registry = TokenRegistry(tmp_path / "tokens", clock=lambda: 100)
    token = registry.mint("a", "u", ["m"], 10, 200, {}, max_output_tokens=32)
    attempt = registry.authenticate(token)
    permit = registry.acquire(attempt, reserve=20)
    assert not isinstance(permit, str)
    assert registry.acquire(attempt, reserve=20) == "budget_exhausted"
    assert TokenRegistry(registry.path, clock=lambda: 100).authenticate(token).spent == 20
    registry.release(permit, cost=3)
    assert attempt.spent == 3 and attempt.active == 0


def test_permit_release_exactly_once(tmp_path):
    registry = TokenRegistry(tmp_path / "tokens", clock=lambda: 100)
    token = registry.mint("a", "u", ["m"], 100, 200, {})
    attempt = registry.authenticate(token)
    permit = registry.acquire(attempt)
    registry.release(permit, cost=7)
    registry.release(permit, cost=7, response_ids=["forged"])
    assert attempt.active == 0 and attempt.spent == 7
    assert "forged" not in attempt.response_ids


@pytest.mark.parametrize(
    "value", [{}, {"usage": {}}, {"usage": {"input_tokens": 10}}, {"usage": {"output_tokens": 5}}]
)
def test_missing_or_partial_usage_charged_once(memory, value):
    attempt = priced(memory)
    memory.reply = UpstreamResponse(json.dumps({"model": "mapped", **value}).encode())
    code, _, _, row = memory.run()
    assert code == 200 and row["cost_micro_usd"] == 3000 + 4096 * 2
    assert attempt.active == 0 and attempt.spent == row["cost_micro_usd"]
    assert memory.run()[3]["denied_reason"] == "budget_exhausted"
    assert len(memory.requests) == 1


def test_unknown_priced_model_denied_before_contact(memory):
    priced(memory)
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], pricing={"other": PRICES})},
    )
    assert memory.run()[0] == 403
    assert not memory.requests


def test_reported_model_mismatch_fails_closed(memory):
    attempt = priced(memory)
    code, _, _, row = memory.run()
    assert code == 502 and row["denied_reason"] == "upstream_model_mismatch"
    assert row["cost_micro_usd"] >= 3000 + 4096 * 2
    assert attempt.active == 0
    assert memory.run()[0] == 429


def test_per_model_prices_used(memory):
    attempt = priced(memory)
    attempt.spend_cap_micro_usd = 100000
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    assert memory.run()[3]["cost_micro_usd"] == 20
    upstream = memory.server.config.upstreams["u"]
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(upstream, pricing={"mapped": {**PRICES, "input": 10_000_000}})},
    )
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    assert memory.run()[3]["cost_micro_usd"] == 110


def test_client_disconnect_drains_final_usage(memory, monkeypatch):
    attempt = priced(memory)
    events = [
        b'data: {"model":"mapped","choices":[{"delta":{"content":"hello"}}]}\n\n',
        b'data: {"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n',
        b"data: [DONE]\n\n",
    ]
    memory.reply = UpstreamResponse(b"", headers={"Content-Type": "text/event-stream"}, chunks=events)
    from cb_harness.gateway.server import Handler

    original = Handler._event

    def disconnect(handler, event):
        if b"hello" in event:
            # Real socket writes raise here when the client is gone.
            handler.wfile.write = lambda _: (_ for _ in ()).throw(BrokenPipeError())
        return original(handler, event)

    monkeypatch.setattr(Handler, "_event", disconnect)
    row = memory.run({"model": "public", "stream": True})[3]
    assert row["output_tokens"] == 5 and row["cost_micro_usd"] == 20
    assert attempt.active == 0 and memory.reply.reads == 4


def test_flat_pricing_rejected_with_migration_error(tmp_path):
    path = tmp_path / "upstreams.toml"
    path.write_text(
        '[upstreams.u]\napi_style="openai"\nbase_url="https://example.invalid"\n[upstreams.u.models]\nm="mapped"\n[upstreams.u.pricing]\ninput=1\noutput=1\ncache_read=1\ncache_write=1\n'
    )
    with pytest.raises(ValueError, match="per-model"):
        load_config(path)


def test_request_line_deadline_returns_408(memory, monkeypatch):
    def timeout(*_):
        raise TimeoutError

    monkeypatch.setattr(KeepBytes, "readline", timeout)
    assert memory.run(raw=b"POST /v1/responses HTTP/1.1")[0] == 408
    assert not memory.requests


@pytest.mark.parametrize(
    "item",
    [
        {"type": "function_call_output", "call_id": "local", "output": [{"type": "mcp_tool_use"}]},
        {"type": []},
        {"type": "message", "content": [{"type": []}]},
    ],
)
def test_nested_or_malformed_content_types_denied(item):
    with pytest.raises(Denied):
        checked({"input": [item]})


def test_tool_choice_type_allowlist():
    with pytest.raises(Denied):
        checked({"tool_choice": {"type": "mcp", "server_label": "foreign"}})


def test_responses_terminal_without_final_usage_is_pessimistic(memory):
    priced(memory)
    events = [
        b'data: {"type":"response.created","response":{"model":"mapped","usage":{"input_tokens":10,"output_tokens":0}}}\n\n',
        b'data: {"type":"response.completed","response":{"model":"mapped"}}\n\n',
    ]
    memory.reply = UpstreamResponse(b"", headers={"Content-Type": "text/event-stream"}, chunks=events)
    assert (
        memory.run({"model": "public", "stream": True}, target="/v1/responses")[3]["cost_micro_usd"] == 11192
    )


def test_terminal_partial_json_usage_does_not_reuse_earlier_counts(memory):
    priced(memory)
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    assert memory.run()[3]["cost_micro_usd"] == 20
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10}}')
    assert memory.run()[3]["cost_micro_usd"] == 11192


def test_owned_item_replay_and_opaque_user_tool_data():
    item = {
        "type": "message",
        "id": "own",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "hello"}],
    }
    assert (
        checked({"input": [item, {"type": "item_reference", "id": "own"}]}, known={"own"})["input"][0] == item
    )
    body = {
        "messages": [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "client-call",
                        "name": "local",
                        "input": {"type": "arbitrary-user-json", "id": "user-data"},
                    }
                ],
            }
        ]
    }
    assert checked(body, route="/v1/messages")["messages"] == body["messages"]


def test_models_are_local_and_attempt_scoped_with_no_token(memory):
    upstream = memory.server.config.upstreams["u"]
    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(upstream, models={"public": "mapped", "private": "hidden"})},
    )
    raw = b"GET /v1/models HTTP/1.1\r\nHost: local\r\n\r\n"
    assert memory.run(raw=raw)[0] == 401
    code, _, body, _ = memory.run(method="GET", target="/v1/models", headers={"Content-Length": "0"})
    assert code == 200 and [m["id"] for m in json.loads(body)["data"]] == ["public"]
    assert not memory.requests


def test_declared_size_rejected_before_body_read(memory, monkeypatch):
    def forbidden_read(*_):
        pytest.fail("oversized request body was read")

    monkeypatch.setattr(KeepBytes, "read", forbidden_read)
    raw = f"POST /v1/responses HTTP/1.1\r\nAuthorization: Bearer {memory.token}\r\nContent-Length: 999999999\r\n\r\n".encode()
    assert memory.run(raw=raw)[0] == 413
    assert not memory.requests


def test_concurrent_permits_bound_overshoot_and_settle_out_of_order(tmp_path):
    registry = TokenRegistry(tmp_path / "tokens", clock=lambda: 100)
    token = registry.mint("a", "u", ["m"], 10, 200, {"max_concurrent": 8})
    attempt = registry.authenticate(token)
    barrier = threading.Barrier(8)
    outcomes = []

    def reserve():
        barrier.wait(5)
        outcomes.append(registry.acquire(attempt, reserve=7))

    workers = [threading.Thread(target=reserve) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)
        assert not worker.is_alive()
    permits = [item for item in outcomes if not isinstance(item, str)]
    assert len(permits) == 2 and outcomes.count("budget_exhausted") == 6
    assert attempt.spent == 14 and attempt.spent <= attempt.spend_cap_micro_usd + 7
    for permit in reversed(permits):
        registry.release(permit, cost=3)
        registry.release(permit, cost=100)
    assert attempt.spent == 6 and attempt.active == 0


@pytest.mark.parametrize("when", ["connect", "request", "stream"])
def test_transport_error_permit_and_charge_lifecycle(memory, when):
    attempt = priced(memory)
    if when == "connect":
        memory.error = ConnectionRefusedError()
    elif when == "request":

        def timeout():
            raise TimeoutError

        memory.during_request = timeout
    else:

        def timeout(index):
            if index == 1:
                raise TimeoutError

        memory.reply = UpstreamResponse(
            b"",
            headers={"Content-Type": "text/event-stream"},
            chunks=[b'data: {"model":"mapped"}\n\n'],
            before_read=timeout,
        )
    row = memory.run({"model": "public", "stream": True})[3]
    assert row["cost_micro_usd"] == (0 if when == "connect" else 11192)
    assert attempt.active == 0 and not memory.server.registry.permits


def test_disconnect_drain_retains_response_byte_bound(memory, monkeypatch):
    priced(memory)
    memory.server.config = replace(memory.server.config, max_response_bytes=100)
    events = [b'data: {"model":"mapped"}\n\n'] * 10
    memory.reply = UpstreamResponse(b"", headers={"Content-Type": "text/event-stream"}, chunks=events)
    from cb_harness.gateway.server import Handler

    original = Handler._event

    def disconnect(handler, event):
        handler.wfile.write = lambda _: (_ for _ in ()).throw(BrokenPipeError())
        return original(handler, event)

    monkeypatch.setattr(Handler, "_event", disconnect)
    row = memory.run({"model": "public", "stream": True})[3]
    assert row["denied_reason"] == "response_too_large" and row["cost_micro_usd"] == 11192
    assert memory.reply.reads < len(events)


def test_header_timer_at_terminator_still_precedes_auth(memory, monkeypatch):
    original = KeepBytes.readline

    def race(stream, *args):
        line = original(stream, *args)
        if line == b"\r\n":
            Timer.instances[0].callback()
        return line

    monkeypatch.setattr(KeepBytes, "readline", race)
    code, _, _, row = memory.run()
    assert code == 408 and row["attempt"] is None and not memory.requests


def test_header_deadline_checked_when_timer_callback_is_delayed(memory, monkeypatch):
    original = KeepBytes.readline

    def delayed_timer(stream, *args):
        line = original(stream, *args)
        if line == b"\r\n":
            memory.monotonic[0] += memory.server.config.header_timeout + 1
        return line

    monkeypatch.setattr(KeepBytes, "readline", delayed_timer)
    code, _, _, row = memory.run()
    assert code == 408 and row["attempt"] is None and not memory.requests


def test_token_count_preserves_spend_but_obeys_rate_limits(memory):
    attempt = priced(memory)
    attempt.rate = {"requests_per_minute": 1, "burst": 1, "max_concurrent": 1}
    attempt.credit = 1
    upstream = memory.server.config.upstreams["u"]
    memory.server.config = replace(
        memory.server.config, upstreams={"u": replace(upstream, api_style="anthropic")}
    )
    memory.reply = UpstreamResponse(b'{"input_tokens":5}')
    code, _, body, row = memory.run(target="/v1/messages/count_tokens")
    assert code == 200 and json.loads(body) == {"input_tokens": 5}
    assert row["cost_micro_usd"] == 0 and attempt.spent == 0 and attempt.active == 0
    assert memory.run(target="/v1/messages/count_tokens")[3]["denied_reason"] == "rate_exceeded"


def test_document_nested_source_content_uses_the_same_allowlist():
    block = {"type": "document", "source": {"type": "content", "content": [{"type": "mcp_tool_use"}]}}
    with pytest.raises(Denied):
        checked({"messages": [{"role": "user", "content": [block]}]}, route="/v1/messages")


@pytest.mark.parametrize("route", ["/v1/responses", "/v1/chat/completions", "/v1/messages/count_tokens"])
def test_client_metadata_is_denied_off_the_messages_route(route):
    with pytest.raises(Denied):
        checked({"metadata": {"user_id": "x"}}, route=route)


def test_client_identifiers_are_stripped_never_forwarded():
    result = checked({"metadata": {"user_id": "session-and-account-hash"}}, route="/v1/messages")
    assert "metadata" not in result
    result = checked({"client_metadata": {"x": 1}, "prompt_cache_key": "01a1-thread"}, route="/v1/responses")
    assert "client_metadata" not in result and result["prompt_cache_key"] == "01a1-thread"
    with pytest.raises(Denied):
        checked({"prompt_cache_key": "has space"}, route="/v1/responses")
