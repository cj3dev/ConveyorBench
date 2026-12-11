"""Bounded metadata extraction for JSON and SSE, independent of completion content."""

import hashlib
import json

from .policy import SERVICE_TIERS, Denied, check_json_complexity
from .telemetry import encoded


def pricing_snapshot(upstream, model):
    """Identity and rates of the operator's price table used for this model.

    The id is a content hash: the config carries no effective date, so rates
    can be compared across requests but not dated.
    """
    prices = (upstream.pricing or {}).get(model)
    if prices is None or upstream.self_hosted:
        return None
    rates = {key: prices[key] for key in sorted(prices)}
    digest = hashlib.sha256(encoded({"upstream": upstream.name, "model": model, "rates": rates}))
    return {
        "pricing_id": digest.hexdigest()[:16],
        "rates_micro_usd_per_mtok": rates,
        # Operator-declared labels; "unknown" when the config carries none.
        "pricing_source": upstream.pricing_source or "unknown",
        "pricing_as_of": upstream.pricing_as_of or "unknown",
    }


class Usage:
    def __init__(self):
        self.input = self.output = self.cache_read = self.cache_write = 0
        self.observed = False
        self.input_seen = self.output_seen = False
        self.complete = False
        self.api_style = "openai"
        self.model = None
        self.models = set()
        self.ids = set()
        self.service_tier = None
        self.reasoning_tokens = None  # None: provider did not report it (not zero).

    def observe(self, value):
        if not isinstance(value, dict):
            return
        if isinstance(value.get("id"), str) and len(value["id"]) <= 512:
            self.ids.add(value["id"])
        if isinstance(value.get("model"), str):
            self.model = value["model"][:256].encode("utf-8", errors="replace").decode("utf-8")
            self.models.add(value["model"])
        if value.get("type") in ("message_stop", "response.completed", "response.incomplete"):
            self.complete = True
        if value.get("type") in ("response.completed", "response.incomplete"):
            # A response.created usage snapshot is not the terminal accounting.
            self.input_seen = self.output_seen = False
        if value.get("type") == "message_start":
            self.api_style = "anthropic"
        for key in ("message", "response"):
            self.observe(value.get(key))
        # Only protocol item locations confer ownership, never tool arguments or echoes.
        for item in value.get("output", []) if isinstance(value.get("output"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and len(item["id"]) <= 512:
                self.ids.add(item["id"])
        item = value.get("item")
        if (
            str(value.get("type", "")).startswith("response.output_item.")
            and isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and len(item["id"]) <= 512
        ):
            self.ids.add(item["id"])
        usage = value.get("usage")
        for holder in (value, usage):
            if isinstance(holder, dict) and "service_tier" in holder:
                tier = holder["service_tier"]
                # The latest report wins; an unrecognised one resets to unknown rather
                # than leaving an earlier (possibly stale) tier standing.
                self.service_tier = tier if isinstance(tier, str) and tier in SERVICE_TIERS else None
        if not isinstance(usage, dict):
            return
        self.observed = True
        if self.api_style == "openai":
            self.input_seen = self.output_seen = False

        def count(*keys):
            for key in keys:
                v = usage.get(key)
                if type(v) is int and v >= 0:
                    if key in ("input_tokens", "prompt_tokens"):
                        self.input_seen = True
                    if key in ("output_tokens", "completion_tokens"):
                        self.output_seen = True
                    return v
            return 0

        self.input = max(self.input, count("input_tokens", "prompt_tokens"))
        self.output = max(self.output, count("output_tokens", "completion_tokens"))
        self.cache_read = max(self.cache_read, count("cache_read_input_tokens"))
        self.cache_write = max(self.cache_write, count("cache_creation_input_tokens"))
        for name in ("output_tokens_details", "completion_tokens_details"):
            details = usage.get(name, {})
            reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
            if type(reasoning) is int and reasoning >= 0:
                self.reasoning_tokens = max(self.reasoning_tokens or 0, reasoning)
        for name in ("input_tokens_details", "prompt_tokens_details"):
            details = usage.get(name, {})
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            if type(cached) is int and cached >= 0:
                self.cache_read = max(self.cache_read, cached)

    def parse(self, raw, *, final=False, max_depth=64):
        if raw.strip() == b"[DONE]":
            self.complete = True
            return
        try:
            # Match json.loads' byte-encoding support, then bound structures in
            # decoded text so UTF-16/32 cannot bypass quoting/escape tracking.
            text = raw.decode(json.detect_encoding(raw))
            try:
                check_json_complexity(text, max_depth=max_depth)
            except Denied as denial:
                raise Denied("upstream_" + denial.reason, 502) from None
            self.observe(json.loads(text))
            if final:
                self.complete = True
        except (ValueError, UnicodeError, RecursionError):
            pass

    def cost(self, upstream, model=None):
        if (
            not upstream.pricing
            or upstream.self_hosted
            or not (self.complete and self.input_seen and self.output_seen)
        ):
            return None
        model = model or self.model
        if model not in upstream.pricing or self.models != {model}:
            return None
        # OpenAI input includes cached tokens; Anthropic input excludes cache reads/writes.
        ordinary = max(0, self.input - self.cache_read) if upstream.api_style == "openai" else self.input
        prices = upstream.pricing[model]
        numerator = (
            ordinary * prices["input"]
            + self.output * prices["output"]
            + self.cache_read * prices["cache_read"]
            + self.cache_write * prices["cache_write"]
        )
        return (numerator + 999_999) // 1_000_000


def declared_input_limit(upstream, model):
    """The model's declared input limit, or None when the operator config states none.

    Compared with the request's wire bytes, as in reservation(): a token is at least one byte,
    so a body within the limit in bytes is within it in tokens.
    """
    if upstream.self_hosted:
        limit = upstream.self_hosted.get("context_length")
    else:
        limit = ((upstream.pricing or {}).get(model) or {}).get("max_input_tokens")
    return limit if type(limit) is int and limit > 0 else None


def reservation(upstream, model, request_bytes, max_output_tokens):
    if upstream.pricing is None or upstream.self_hosted:
        return 0
    prices = upstream.pricing[model]
    # Includes cache-write premiums. Context bound covers stored references and
    # compressed multimodal input whose token count can exceed its wire bytes.
    inputs = max(request_bytes, prices["max_input_tokens"])
    numerator = inputs * max(prices[k] for k in ("input", "cache_read", "cache_write"))
    numerator += max_output_tokens * prices["output"]
    return (numerator + 999_999) // 1_000_000
