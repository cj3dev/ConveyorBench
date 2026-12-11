"""Pure request policy. Refusals carry only a bounded, redacted audit value."""

import copy
import json
import math
import re


class Denied(Exception):
    def __init__(self, reason, status=403, path="$", value=None):
        super().__init__(reason)
        self.reason, self.status, self.path = reason, status, path
        # Never retain a prompt/credential string in an exception or audit record.
        self.value = (
            f"[redacted string: {len(value)} chars]"
            if isinstance(value, str)
            else f"[{type(value).__name__}]"
            if isinstance(value, (dict, list))
            else value
        )


EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
THINKING_TYPES = ("enabled", "disabled", "adaptive")
# Provider-reported tiers (Anthropic usage.service_tier, OpenAI service_tier).
SERVICE_TIERS = frozenset({"standard", "priority", "batch", "default", "auto", "flex", "scale"})

ROUTES = {
    "/v1/messages": "anthropic",
    "/v1/messages/count_tokens": "anthropic",
    "/v1/chat/completions": "openai",
    "/v1/responses": "openai",
}
# Only stateless inference knobs; new provider features require explicit review.
COMMON = {"model", "tools", "tool_choice", "temperature", "top_p"}
# Client identifiers (Claude Code `metadata.user_id`, Codex `client_metadata`) are accepted and
# STRIPPED: never forwarded, never logged. Recorded from the 2026-10-29 fake-upstream probes.
STRIPPED_KEYS = {"metadata", "client_metadata"}
CONTEXT_EDIT_TYPE = re.compile(r"clear_(?:thinking|tool_uses)_\d{8}")
CONTEXT_EDIT_KEYS = {"type", "keep", "trigger", "clear_at_least", "clear_tool_inputs", "exclude_tools"}
THINKING_DISPLAY = ("updates", "omitted", "summarized")
PROMPT_CACHE_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# Codex labels its own user/developer messages with client ids; they are never forwarded.
CLIENT_ITEM_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
CLIENT_MESSAGE_ROLES = ("user", "developer", "system")
# Tool results are produced on the client; Codex 0.165 labels each with its own `fco_<uuid>`
# id (offline capture, 2026-10-29). Inline output plus a call id: the label is stripped.
CLIENT_OUTPUT_TYPES = ("function_call_output", "custom_tool_call_output", "local_shell_call_output")
BETA_QUERY = "?beta=true"
TOP_KEYS = {
    "/v1/messages": COMMON
    | {
        "messages",
        "system",
        "max_tokens",
        "stream",
        "stop_sequences",
        "top_k",
        "thinking",
        "metadata",
        "context_management",
        "output_config",
    },
    "/v1/messages/count_tokens": {"model", "messages", "system", "tools", "tool_choice", "thinking"},
    "/v1/chat/completions": COMMON
    | {
        "messages",
        "max_tokens",
        "max_completion_tokens",
        "stream",
        "stream_options",
        "stop",
        "n",
        "seed",
        "frequency_penalty",
        "presence_penalty",
        "logit_bias",
        "response_format",
        "parallel_tool_calls",
        "reasoning_effort",
        "store",
    },
    "/v1/responses": COMMON
    | {
        "input",
        "instructions",
        "max_output_tokens",
        "stream",
        "previous_response_id",
        "store",
        "reasoning",
        "text",
        "parallel_tool_calls",
        "truncation",
        "include",
        "client_metadata",
        "prompt_cache_key",
    },
}
CONTENT_TYPES = {
    "anthropic": {"text", "image", "document", "tool_use", "tool_result", "thinking", "redacted_thinking"},
    "chat": {"text", "image_url", "input_audio", "file", "refusal"},
    "responses": {"input_text", "output_text", "input_image", "input_file", "refusal", "summary_text"},
}
INPUT_TYPES = {
    "message",
    "function_call",
    "function_call_output",
    "custom_tool_call",
    "custom_tool_call_output",
    "reasoning",
    "item_reference",
}


def _content(value, api, path):
    if isinstance(value, str) or value is None:
        return
    if not isinstance(value, list):
        raise Denied("invalid_content", 400, path)
    for block in value:
        if (
            not isinstance(block, dict)
            or not isinstance(block.get("type"), str)
            or block["type"] not in CONTENT_TYPES[api]
        ):
            raise Denied("content_type", path=path)
        if api == "anthropic" and block.get("type") == "tool_result":
            _content(block.get("content"), api, path + ".content")
        if api == "anthropic" and block.get("type") in ("image", "document") and "source" in block:
            source = block["source"]
            if not isinstance(source, dict) or source.get("type") not in ("base64", "text", "content"):
                raise Denied("source_type", path=path + ".source")
            if source["type"] == "content":
                _content(source.get("content"), api, path + ".source.content")


def _client_item(item, kind):
    """Client-authored inline content whose `id` is only a client label, never a reference."""
    if kind == "message":
        return item.get("role") in CLIENT_MESSAGE_ROLES and "content" in item
    return kind in CLIENT_OUTPUT_TYPES and "output" in item and isinstance(item.get("call_id"), str)


def _history(body, style, route_name, response_ids, local_shell):
    if route_name == "/v1/responses":
        items = body.get("input", [])
        if isinstance(items, str):
            return
        if not isinstance(items, list):
            raise Denied("invalid_input", 400)
        allowed = INPUT_TYPES | CONTENT_TYPES["responses"]
        if local_shell:
            allowed |= {"local_shell_call", "local_shell_call_output"}
        for item in items:
            if not isinstance(item, dict):
                raise Denied("input_type")
            kind = item.get("type", "message" if "role" in item else None)
            if not isinstance(kind, str) or kind not in allowed:
                raise Denied("input_type")
            if "id" in item and _client_item(item, kind):
                # Inline content with a client-side label: the label is stripped before forwarding.
                if not isinstance(item["id"], str) or not CLIENT_ITEM_ID.fullmatch(item["id"]):
                    raise Denied("foreign_item_id")
            elif "id" in item and (not isinstance(item["id"], str) or item["id"] not in response_ids):
                raise Denied("foreign_item_id")
            if kind == "item_reference" and "id" not in item:
                raise Denied("foreign_item_id")
            if kind == "message":
                _content(item.get("content"), "responses", "$.input.content")
            elif kind == "reasoning":
                _content(item.get("summary", []), "responses", "$.input.summary")
            elif kind in ("function_call_output", "custom_tool_call_output"):
                _content(item.get("output"), "responses", "$.input.output")
    else:
        api = "anthropic" if style == "anthropic" else "chat"
        messages = body.get("messages", [])
        if not isinstance(messages, list):
            raise Denied("invalid_messages", 400)
        for message in messages:
            if not isinstance(message, dict):
                raise Denied("invalid_messages", 400)
            _content(message.get("content"), api, "$.messages.content")
            calls = message.get("tool_calls", [])
            if not isinstance(calls, list):
                raise Denied("tool_type")
            for call in calls:
                if not isinstance(call, dict) or call.get("type") != "function":
                    raise Denied("tool_type")
        if style == "anthropic":
            _content(body.get("system"), api, "$.system")


def route(method, target):
    # Claude Code appends exactly `?beta=true` to the Messages routes; it is the only query accepted.
    if (
        method == "POST"
        and target.endswith(BETA_QUERY)
        and ROUTES.get(target[: -len(BETA_QUERY)]) == "anthropic"
    ):
        target = target[: -len(BETA_QUERY)]
    if (
        not target.startswith("/")
        or any(x in target for x in ("..", "%", "//", "\\", "?", "#"))
        or target != target.lower()
    ):
        raise Denied("invalid_target")
    if method == "GET" and target == "/v1/models":
        return None
    if method != "POST" or target not in ROUTES:
        raise Denied("route_denied")
    return ROUTES[target]


def check_json_complexity(raw, *, max_depth=64):
    """Bound object-graph expansion before JSON decoding; accept bytes or decoded text."""
    depth, quoted, escaped = 0, False, False
    structural_tokens = 0
    quote, slash = (34, 92) if isinstance(raw, (bytes, bytearray)) else ('"', "\\")
    opens = (91, 123) if isinstance(raw, (bytes, bytearray)) else ("[", "{")
    closes = (93, 125) if isinstance(raw, (bytes, bytearray)) else ("]", "}")
    structures = (44, 58, 91, 123) if isinstance(raw, (bytes, bytearray)) else (",", ":", "[", "{")
    for char in raw:
        if not quoted and char in structures:
            structural_tokens += 1
            if structural_tokens > 200000:
                raise Denied("json_complexity", 400)
        if quoted:
            if escaped:
                escaped = False
            elif char == slash:
                escaped = True
            elif char == quote:
                quoted = False
        elif char == quote:
            quoted = True
        elif char in opens:
            depth += 1
            if depth > max_depth:
                raise Denied("json_depth", 400)
        elif char in closes:
            depth -= 1


def parse_body(raw, *, max_depth=64, max_bytes=16 * 1024 * 1024, max_string_bytes=None):
    if len(raw) > max_bytes:
        raise Denied("body_too_large", 413)
    if max_string_bytes is None:
        max_string_bytes = max_bytes
    check_json_complexity(raw, max_depth=max_depth)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("nonfinite number")

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("nonfinite number")
        return result

    try:
        result = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=pairs,
            parse_constant=invalid_constant,
            parse_float=finite_float,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise Denied("invalid_json", 400) from None
    if not isinstance(result, dict):
        raise Denied("json_object_required", 400)
    stack = [result]
    string_bytes = 0
    try:
        while stack:
            value = stack.pop()
            if isinstance(value, str):
                string_bytes += len(value.encode("utf-8"))
                if string_bytes > max_string_bytes:
                    raise Denied("json_string_bytes", 400)
            elif isinstance(value, dict):
                stack.extend(value.keys())
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    except UnicodeError:
        raise Denied("invalid_json", 400) from None
    return result


def check_request(
    body,
    style,
    models,
    response_ids,
    *,
    route_name="",
    anthropic_tool_types=("custom",),
    openai_tool_types=("function", "custom", "namespace"),
    max_output_tokens=4096,
):
    route_name = route_name or ("/v1/messages" if style == "anthropic" else "/v1/responses")
    if route_name not in TOP_KEYS or ROUTES.get(route_name) != style:
        raise Denied("route_denied")
    if body.keys() - TOP_KEYS[route_name]:
        raise Denied("request_key")
    if "include" in body and body["include"] != ["reasoning.encrypted_content"]:
        raise Denied("include_denied")
    requested = body.get("model")
    if not isinstance(requested, str) or requested not in models:
        raise Denied("model_denied", path="$.model", value=requested)
    for name in ("temperature", "top_p"):
        value = body.get(name)
        if name in body and (
            type(value) not in (int, float)
            or not 0 <= value <= 2
            or type(value) is float
            and not math.isfinite(value)
        ):
            raise Denied("sampling_denied", 400, path="$." + name, value=value)
    for key in ("mcp_servers", "container", "web_search_options", "conversation", "prompt", "background"):
        if key in body:
            raise Denied("server_feature", path=f"$.{key}", value=body[key])
    previous = body.get("previous_response_id")
    if "previous_response_id" in body and (not isinstance(previous, str) or previous not in response_ids):
        raise Denied("foreign_response_id", path="$.previous_response_id", value=previous)
    tools = body.get("tools", [])
    if not isinstance(tools, list):
        raise Denied("invalid_tools", 400, "$.tools", tools)
    allowed = (
        (set(anthropic_tool_types) & {"custom"})
        if style == "anthropic"
        else (set(openai_tool_types) & {"function", "custom", "local_shell", "namespace"})
    )
    if route_name == "/v1/chat/completions":
        allowed &= {"function"}
    for index, tool in enumerate(tools):
        if not isinstance(tool, dict) or (
            (not isinstance(tool.get("type"), str) or tool["type"] not in allowed)
            and not (style == "anthropic" and "type" not in tool)
        ):
            raise Denied("tool_type", path=f"$.tools[{index}].type", value=tool)
        if tool.get("type") == "namespace":
            # Codex groups local function tools under a namespace; nothing else may hide inside.
            members = tool.get("tools")
            if not isinstance(members, list) or any(
                not isinstance(m, dict) or m.get("type") != "function" for m in members
            ):
                raise Denied("tool_type", path=f"$.tools[{index}].tools", value=members)
    if "tool_choice" in body:
        choice = body["tool_choice"]
        if isinstance(choice, str):
            if choice not in {"auto", "none", "required"}:
                raise Denied("tool_choice_type")
        elif isinstance(choice, dict):
            kinds = {"auto", "any", "none", "tool"} if style == "anthropic" else allowed
            if not isinstance(choice.get("type"), str) or choice["type"] not in kinds:
                raise Denied("tool_choice_type")
        else:
            raise Denied("tool_choice_type")
    _history(body, style, route_name, response_ids, "local_shell" in allowed)
    stack = [(body, "$")]
    while stack:
        value, path = stack.pop()
        if isinstance(value, list):
            stack.extend((child, f"{path}[{i}]") for i, child in enumerate(value))
        elif isinstance(value, dict):
            kind = value.get("type", "")
            source = value.get("source")
            if isinstance(source, dict) and source.get("type") in ("url", "file"):
                raise Denied("remote_source", path=path + ".source", value=source)
            for key, child in value.items():
                # Paths contain structural keys only, never attacker-controlled text.
                safe_key = (
                    key
                    if key
                    in (
                        "input",
                        "messages",
                        "content",
                        "source",
                        "type",
                        "tools",
                        "image_url",
                        "file_id",
                        "file_url",
                        "url",
                        "audio_url",
                        "video_url",
                    )
                    else "[field]"
                )
                child_path = f"{path}.{safe_key}"
                if key == "file_id" and child is not None:
                    raise Denied("remote_file", path=child_path, value=child)
                if key in ("image_url", "file_url", "audio_url", "video_url") or (
                    key == "url" and kind in ("image_url", "input_image", "input_file")
                ):
                    address = child.get("url") if isinstance(child, dict) else child
                    if isinstance(address, str) and not address.startswith("data:"):
                        raise Denied("remote_url", path=child_path, value=address)
                stack.append((child, child_path))
    result = copy.deepcopy(body)
    for key in STRIPPED_KEYS:
        result.pop(key, None)
    if route_name == "/v1/responses" and isinstance(result.get("input"), list):
        for item in result["input"]:
            if isinstance(item, dict) and _client_item(
                item, item.get("type", "message" if "role" in item else None)
            ):
                item.pop("id", None)
    result["model"] = models[requested]
    if style == "openai":
        result["store"] = False
    if "prompt_cache_key" in result and not (
        isinstance(result["prompt_cache_key"], str) and PROMPT_CACHE_KEY.fullmatch(result["prompt_cache_key"])
    ):
        raise Denied("prompt_cache_key", 400)
    if "context_management" in result:
        management = result["context_management"]
        edits = management.get("edits") if isinstance(management, dict) else None
        if (
            not isinstance(management, dict)
            or management.keys() - {"edits"}
            or not isinstance(edits, list)
            or len(edits) > 8
            or any(
                not isinstance(edit, dict)
                or edit.keys() - CONTEXT_EDIT_KEYS
                or not isinstance(edit.get("type"), str)
                or not CONTEXT_EDIT_TYPE.fullmatch(edit["type"])
                for edit in edits
            )
        ):
            raise Denied("context_management_denied")
    if "output_config" in result:
        output_config = result["output_config"]
        if (
            not isinstance(output_config, dict)
            or output_config.keys() - {"effort"}
            or ("effort" in output_config and output_config["effort"] not in EFFORT_LEVELS)
        ):
            raise Denied("output_config_denied")
    if "n" in result and (type(result["n"]) is not int or result["n"] != 1):
        raise Denied("multiple_completions")
    if route_name != "/v1/messages/count_tokens":
        keys = (
            ("max_output_tokens",)
            if route_name == "/v1/responses"
            else (("max_tokens",) if style == "anthropic" else ("max_tokens", "max_completion_tokens"))
        )
        present = [key for key in keys if key in result]
        if len(present) > 1:
            raise Denied("ambiguous_output_bound", 400)
        key = present[0] if present else keys[-1]
        bound = result.get(key, max_output_tokens)
        if type(bound) is not int or bound <= 0:
            raise Denied("invalid_output_bound", 400)
        result[key] = min(bound, max_output_tokens)
        if style == "anthropic" and "thinking" in result:
            thinking = result["thinking"]
            if (
                not isinstance(thinking, dict)
                or thinking.get("type") not in ("enabled", "disabled", "adaptive")
                or thinking.keys() - {"type", "budget_tokens", "display"}
                or ("display" in thinking and thinking["display"] not in THINKING_DISPLAY)
            ):
                raise Denied("thinking_denied")
            if "budget_tokens" in thinking and (
                type(thinking["budget_tokens"]) is not int or not 0 < thinking["budget_tokens"] < result[key]
            ):
                raise Denied("thinking_budget")
    if "reasoning" in result:
        reasoning = result["reasoning"]
        if not isinstance(reasoning, dict) or reasoning.keys() - {"effort", "summary"}:
            raise Denied("reasoning_denied")
        if "effort" in reasoning and reasoning["effort"] not in EFFORT_LEVELS:
            raise Denied("reasoning_denied")
    if "reasoning_effort" in result and result["reasoning_effort"] not in EFFORT_LEVELS:
        raise Denied("reasoning_denied")
    if route_name == "/v1/chat/completions" and result.get("stream"):
        options = result.setdefault("stream_options", {})
        if not isinstance(options, dict):
            raise Denied("invalid_stream_options", 400)
        options["include_usage"] = True
    return result


def request_settings(checked):
    """Bounded provenance settings from an already validated request body.

    Values are enum members or integers only; "unrequested" means the caller
    did not send the knob, so the provider default applies and the effective
    setting is unknown. Call only on check_request output (never raw input),
    so prompts, tools, system text and unvalidated strings cannot enter it.
    """
    reasoning = checked.get("reasoning")
    effort = reasoning.get("effort") if isinstance(reasoning, dict) else checked.get("reasoning_effort")
    output_config = checked.get("output_config")
    if effort is None and isinstance(output_config, dict):
        effort = output_config.get("effort")  # Anthropic effort lives in output_config
    thinking = checked.get("thinking") if isinstance(checked.get("thinking"), dict) else {}
    budget = thinking.get("budget_tokens")

    def milli(name):
        # Sampling knobs as bounded integers (x1000); anything but a finite 0..2 number is unrequested.
        value = checked.get(name)
        if type(value) in (int, float) and not isinstance(value, bool) and 0 <= value <= 2:
            return round(value * 1000)
        return "unrequested"

    return {
        "temperature_milli": milli("temperature"),
        "top_p_milli": milli("top_p"),
        "reasoning_effort": effort if effort in EFFORT_LEVELS else "unrequested",
        "thinking_type": thinking.get("type") if thinking.get("type") in THINKING_TYPES else "unrequested",
        "thinking_budget_tokens": budget if type(budget) is int and budget > 0 else "unrequested",
        # The gateway rejects service_tier (request_key), so it is never requested.
        "service_tier_requested": "unrequested",
    }


def check_request_profile(checked, route_name, profile):
    """Enforce the pinned native client's remaining inference-affecting request shape.

    The formal plan separately seals settings returned by :func:`request_settings`. These
    route-specific fields are required/forbidden here because the pinned CLIs need a few fixed
    values that are not useful leaderboard axes. A new CLI shape must be reviewed and versioned;
    a build-hour process cannot silently select a different seed, penalty, truncation or context
    policy with the attempt token.
    """

    def deny(path, value=None):
        raise Denied("request_profile_mismatch", 403, path=path, value=value)

    if profile == "claude-code":
        if route_name == "/v1/messages/count_tokens":
            return
        if route_name != "/v1/messages":
            deny("$route", route_name)
        expected_management = {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]}
        if checked.get("context_management") != expected_management:
            deny("$.context_management", checked.get("context_management"))
        thinking = checked.get("thinking")
        if not isinstance(thinking, dict) or thinking.get("display") != "updates":
            deny("$.thinking.display", thinking)
        for name in ("top_k", "stop_sequences"):
            if name in checked:
                deny("$." + name, checked[name])
        return

    if profile == "codex-cli":
        if route_name != "/v1/responses":
            deny("$route", route_name)
        if checked.get("parallel_tool_calls") is not True:
            deny("$.parallel_tool_calls", checked.get("parallel_tool_calls"))
        reasoning = checked.get("reasoning")
        if not isinstance(reasoning, dict) or reasoning.get("summary") != "auto":
            deny("$.reasoning.summary", reasoning)
        for name in ("text", "truncation"):
            if name in checked:
                deny("$." + name, checked[name])
        return

    if profile != "fake-agent":
        deny("$profile", profile)
    forbidden = {
        "/v1/messages": ("top_k", "stop_sequences", "context_management"),
        "/v1/chat/completions": (
            "stop",
            "seed",
            "frequency_penalty",
            "presence_penalty",
            "logit_bias",
            "response_format",
            "parallel_tool_calls",
        ),
        "/v1/responses": ("text", "parallel_tool_calls", "truncation"),
    }.get(route_name, ())
    for name in forbidden:
        if name in checked:
            deny("$." + name, checked[name])
    thinking = checked.get("thinking")
    if isinstance(thinking, dict) and "display" in thinking:
        deny("$.thinking.display", thinking["display"])
    reasoning = checked.get("reasoning")
    if isinstance(reasoning, dict) and "summary" in reasoning:
        deny("$.reasoning.summary", reasoning["summary"])


def beta_headers(headers, config, style=None):
    forwarded, seen = {}, []
    for name in ("anthropic-beta", "openai-beta"):
        values = headers.get_all(name, [])
        if values and name != ("anthropic-beta" if style == "anthropic" else "openai-beta"):
            raise Denied("beta_provider")
        for raw in values:
            for value in raw.split(","):
                value = value.strip()
                seen.append(value)
                if value not in config.beta_allowlist:
                    raise Denied("beta_denied", path=f"headers.{name}", value=value)
        if values:
            forwarded[name] = ",".join(values)
    return forwarded, seen
