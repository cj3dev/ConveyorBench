"""Request shapes recorded from the pinned native CLIs against the fake upstream (2026-10-29,
scratch/fb-finish-20261029/native-dryrun/{claude,codex}-probe.txt): Claude Code 2.1.310 and
Codex CLI 0.165.0. The gateway must accept exactly these, strip client identifiers, and keep
refusing server-side tools and unknown features."""

import copy
import email.message

import pytest
from cb_harness.attempt.adapters import CLAUDE_CODE_BETAS
from cb_harness.gateway.config import Config, Upstream
from cb_harness.gateway.policy import (
    Denied,
    beta_headers,
    check_request,
    check_request_profile,
    request_settings,
    route,
)

CLAUDE_CODE_BODY = {
    "model": "fake-model",
    "max_tokens": 32000,
    "stream": True,
    "metadata": {"user_id": "user_" + "a" * 64 + "_account_" + "b" * 36 + "_session_" + "c" * 36},
    "system": [{"type": "text", "text": "You are Claude Code", "cache_control": {"type": "ephemeral"}}],
    "messages": [
        {
            "role": "user",
            "content": [{"type": "text", "text": "Reply DONE", "cache_control": {"type": "ephemeral"}}],
        }
    ],
    "tools": [
        {"name": f"Tool{i}", "description": "d", "input_schema": {"type": "object"}} for i in range(12)
    ],
    "thinking": {"type": "adaptive", "display": "updates"},
    "output_config": {"effort": "high"},
    "context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]},
}
CODEX_BODY = {
    "model": "fake-model",
    "stream": True,
    "store": False,
    "include": ["reasoning.encrypted_content"],
    "input": [
        {
            "type": "message",
            "id": "msg_7f16ba07-893a-5811-9fcb-af1cd9d1c42e",
            "role": "developer",
            "content": [{"type": "input_text", "text": "instructions"}],
        },
        {
            "type": "message",
            "id": "msg_01a188ab-61a5-77e2-b315-1e0a5350c974",
            "role": "user",
            "content": [{"type": "input_text", "text": "Reply DONE"}],
        },
    ],
    "tools": [
        {"type": "function", "name": "shell", "parameters": {"type": "object"}},
        {
            "type": "namespace",
            "name": "fs",
            "tools": [{"type": "function", "name": "read_file", "parameters": {}}],
        },
    ],
    "tool_choice": "auto",
    "parallel_tool_calls": True,
    "reasoning": {"summary": "auto"},
    "prompt_cache_key": "01a188a7-083b-77c2-ab88-e67d2fc93aa0",
    "client_metadata": {"originator": "codex_exec", "session": "x"},
}


def headers(**values):
    message = email.message.Message()
    for name, value in values.items():
        message[name.replace("_", "-")] = value
    return message


def config(betas=()):
    return Config(
        {"u": Upstream("u", "anthropic", "https://example.invalid", {"fake-model": "m"})},
        beta_allowlist=tuple(betas),
    )


def test_claude_code_request_passes_and_identifiers_are_stripped():
    checked = check_request(
        CLAUDE_CODE_BODY,
        "anthropic",
        {"fake-model": "upstream-model"},
        set(),
        route_name="/v1/messages",
        max_output_tokens=4096,
    )
    assert "metadata" not in checked, "client identifier must never be forwarded"
    assert checked["max_tokens"] == 4096 and checked["model"] == "upstream-model"
    assert checked["thinking"] == {"type": "adaptive", "display": "updates"}
    assert checked["context_management"] == CLAUDE_CODE_BODY["context_management"]
    settings = request_settings(checked)
    assert settings["reasoning_effort"] == "high" and settings["thinking_type"] == "adaptive"
    check_request_profile(checked, "/v1/messages", "claude-code")
    forwarded, seen = beta_headers(
        headers(anthropic_beta=",".join(CLAUDE_CODE_BETAS)), config(CLAUDE_CODE_BETAS), "anthropic"
    )
    assert forwarded == {"anthropic-beta": ",".join(CLAUDE_CODE_BETAS)} and len(seen) == len(
        CLAUDE_CODE_BETAS
    )
    with pytest.raises(Denied, match="beta_denied"):
        beta_headers(headers(anthropic_beta=",".join(CLAUDE_CODE_BETAS)), config(), "anthropic")
    assert route("POST", "/v1/messages?beta=true") == "anthropic"
    assert route("POST", "/v1/messages/count_tokens?beta=true") == "anthropic"


@pytest.mark.parametrize(
    "change",
    [
        {"top_k": 10},
        {"context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "none"}]}},
    ],
)
def test_formal_claude_profile_rejects_unsealed_inference_knobs(change):
    body = copy.deepcopy(CLAUDE_CODE_BODY)
    body.update(change)
    checked = check_request(
        body,
        "anthropic",
        {"fake-model": "upstream-model"},
        set(),
        route_name="/v1/messages",
        max_output_tokens=4096,
    )
    with pytest.raises(Denied, match="request_profile_mismatch"):
        check_request_profile(checked, "/v1/messages", "claude-code")


@pytest.mark.parametrize(
    "target",
    [
        "/v1/responses?beta=true",
        "/v1/messages?beta=false",
        "/v1/messages?beta=true&x=1",
        "/v1/messages?BETA=true",
        "/v1/models?beta=true",
    ],
)
def test_only_the_exact_beta_query_is_accepted(target):
    with pytest.raises(Denied):
        route("POST" if "models" not in target else "GET", target)


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ({"context_management": {"edits": [{"type": "web_fetch_20250101"}]}}, "context_management_denied"),
        (
            {"context_management": {"edits": [{"type": "clear_thinking_20251015", "url": "x"}]}},
            "context_management_denied",
        ),
        ({"context_management": {"edits": [], "extra": 1}}, "context_management_denied"),
        ({"output_config": {"effort": "turbo"}}, "output_config_denied"),
        ({"output_config": {"format": "json"}}, "output_config_denied"),
        ({"thinking": {"type": "adaptive", "display": "verbose"}}, "thinking_denied"),
        ({"tools": [{"type": "web_search_20250305", "name": "web_search"}]}, "tool_type"),
        ({"mcp_servers": [{"url": "https://x"}]}, "request_key"),
    ],
)
def test_claude_code_shape_still_refuses_unknown_features(mutation, reason):
    body = {**CLAUDE_CODE_BODY, **mutation}
    with pytest.raises(Denied) as error:
        check_request(body, "anthropic", {"fake-model": "m"}, set(), route_name="/v1/messages")
    assert error.value.reason == reason


def test_codex_request_passes_and_identifiers_are_stripped():
    checked = check_request(
        CODEX_BODY, "openai", {"fake-model": "upstream-model"}, set(), route_name="/v1/responses"
    )
    assert "client_metadata" not in checked
    assert all("id" not in item for item in checked["input"]), "client message labels are stripped"
    assert checked["prompt_cache_key"] == CODEX_BODY["prompt_cache_key"]
    assert checked["store"] is False and checked["include"] == ["reasoning.encrypted_content"]
    assert checked["tools"][1]["type"] == "namespace"
    check_request_profile(checked, "/v1/responses", "codex-cli")


@pytest.mark.parametrize(
    "change",
    [
        {"parallel_tool_calls": False},
        {"truncation": "auto"},
        {"reasoning": {"summary": "detailed"}},
    ],
)
def test_formal_codex_profile_rejects_unsealed_inference_knobs(change):
    body = copy.deepcopy(CODEX_BODY)
    body.update(change)
    checked = check_request(
        body, "openai", {"fake-model": "upstream-model"}, set(), route_name="/v1/responses"
    )
    with pytest.raises(Denied, match="request_profile_mismatch"):
        check_request_profile(checked, "/v1/responses", "codex-cli")


@pytest.mark.parametrize("name", ["temperature", "top_p"])
@pytest.mark.parametrize("value", ["0.3", 2.5, True, None, -1, float("inf"), 10**1000])
def test_sampling_values_must_be_finite_numbers_in_range(name, value):
    body = copy.deepcopy(CODEX_BODY)
    body[name] = value
    with pytest.raises(Denied, match="sampling_denied"):
        check_request(
            body, "openai", {"fake-model": "upstream-model"}, set(), route_name="/v1/responses"
        )


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ({"tools": [{"type": "namespace", "name": "n", "tools": [{"type": "web_search"}]}]}, "tool_type"),
        ({"tools": [{"type": "namespace", "name": "n"}]}, "tool_type"),
        ({"tools": [{"type": "web_search_preview"}]}, "tool_type"),
        ({"prompt_cache_key": "x" * 129}, "prompt_cache_key"),
        (
            {"input": [{"type": "message", "id": "msg_x", "role": "assistant", "content": []}]},
            "foreign_item_id",
        ),
        ({"input": [{"type": "item_reference", "id": "msg_other_attempt"}]}, "foreign_item_id"),
        ({"input": [{"type": "message", "id": "bad id", "role": "user", "content": []}]}, "foreign_item_id"),
        ({"input": [{"type": "reasoning", "id": "rs_foreign", "summary": []}]}, "foreign_item_id"),
        ({"include": ["web_search_call.action.sources"]}, "include_denied"),
        ({"service_tier": "priority"}, "request_key"),
    ],
)
def test_codex_shape_still_refuses_unknown_features(mutation, reason):
    body = {**CODEX_BODY, **mutation}
    with pytest.raises(Denied) as error:
        check_request(body, "openai", {"fake-model": "m"}, set(), route_name="/v1/responses")
    assert error.value.reason == reason


# Codex 0.165.0 emits a new client label on the inline tool result. The call's
# provider-owned item id was recorded in the preceding gateway response.
CODEX_CALL = {
    "type": "function_call",
    "id": "fc_fbloop_000001",
    "call_id": "call_fbloop_000001",
    "name": "exec_command",
    "arguments": '{"cmd":"true"}',
    "status": "completed",
}
CODEX_OUTPUT = {
    "type": "function_call_output",
    "id": "fco_01a188d9-1b8e-77a3-bf21-6a4938daf488",
    "call_id": "call_fbloop_000001",
    "output": "in-container uid=1000",
}


def codex_followup(items, response_ids=("resp_fake_000001", "fc_fbloop_000001"), **kwargs):
    return check_request(
        {**CODEX_BODY, "input": items},
        "openai",
        {"fake-model": "upstream-model"},
        set(response_ids),
        route_name="/v1/responses",
        **kwargs,
    )


def test_codex_tool_followup_strips_only_client_labels():
    items = [*CODEX_BODY["input"], CODEX_CALL, CODEX_OUTPUT]
    original = copy.deepcopy(items)
    checked = codex_followup(items)
    assert checked["input"][:2] == [
        {k: v for k, v in item.items() if k != "id"} for item in CODEX_BODY["input"]
    ]
    assert checked["input"][2] == CODEX_CALL, "provider-owned id must remain bound to the attempt"
    assert checked["input"][3] == {k: v for k, v in CODEX_OUTPUT.items() if k != "id"}
    assert items == original, "validation must not mutate the client's history"


@pytest.mark.parametrize("kind", ["function_call_output", "custom_tool_call_output"])
def test_client_tool_output_label_does_not_change_inline_content(kind):
    output = {**CODEX_OUTPUT, "type": kind}
    assert codex_followup([output])["input"] == [{k: v for k, v in output.items() if k != "id"}]


@pytest.mark.parametrize(
    "items,response_ids,reason",
    [
        ([{**CODEX_CALL, "id": "fc_other_attempt"}, CODEX_OUTPUT], ("fc_fbloop_000001",), "foreign_item_id"),
        ([CODEX_CALL, CODEX_OUTPUT], (), "foreign_item_id"),
        ([{"type": "message", "role": "assistant", "id": "msg_x", "content": []}], (), "foreign_item_id"),
        ([{"type": "item_reference", "id": "fc_other_attempt"}], (), "foreign_item_id"),
        ([{"type": "reasoning", "id": "rs_foreign", "summary": []}], (), "foreign_item_id"),
        ([{**CODEX_OUTPUT, "id": "fco bad/id"}], (), "foreign_item_id"),
        ([{**CODEX_OUTPUT, "id": 7}], (), "foreign_item_id"),
        ([{k: v for k, v in CODEX_OUTPUT.items() if k != "output"}], (), "foreign_item_id"),
        ([{k: v for k, v in CODEX_OUTPUT.items() if k != "call_id"}], (), "foreign_item_id"),
        ([{**CODEX_OUTPUT, "call_id": 7}], (), "foreign_item_id"),
        ([{**CODEX_OUTPUT, "type": "local_shell_call_output"}], (), "input_type"),
    ],
)
def test_tool_client_labels_do_not_allow_foreign_state_or_malformed_items(items, response_ids, reason):
    with pytest.raises(Denied) as error:
        codex_followup(items, response_ids)
    assert error.value.reason == reason


def test_tool_output_without_client_id_still_passes():
    output = {k: v for k, v in CODEX_OUTPUT.items() if k != "id"}
    assert codex_followup([CODEX_CALL, output])["input"] == [CODEX_CALL, output]
