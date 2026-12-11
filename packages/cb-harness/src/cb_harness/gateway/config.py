"""Trusted operator configuration. Credentials are resolved once at startup."""

import datetime
import ipaddress
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Timeouts:
    connect: int = 10
    first_byte: int = 120
    idle: int = 60
    total: int = 600


@dataclass(frozen=True)
class Upstream:
    name: str
    api_style: str
    base_url: str
    models: dict[str, str]
    key: str = field(default="", repr=False)
    pricing: dict[str, dict[str, int]] | None = None
    timeouts: Timeouts = field(default_factory=Timeouts)
    ca_file: str | None = None
    allow_insecure_http: bool = False
    self_hosted: dict | None = None
    provider: str | None = None
    refund_statuses: frozenset[int] = frozenset({400, 401, 403, 404, 413, 422, 429, 529})
    pricing_source: str | None = None
    pricing_as_of: str | None = None


@dataclass(frozen=True)
class Config:
    upstreams: dict[str, Upstream]
    max_body_bytes: int = 16 * 1024 * 1024
    max_response_bytes: int = 64 * 1024 * 1024
    max_nonstream_response_bytes: int = 8 * 1024 * 1024
    max_depth: int = 64
    max_connections: int = 32
    header_timeout: int = 10
    max_preauth_per_source: int = 4
    max_connections_per_attempt: int = 4
    max_log_bytes: int = 80 * 1024 * 1024
    denial_log_burst: int = 10
    denial_log_interval: int = 60
    anthropic_tool_types: tuple[str, ...] = ("custom",)
    openai_tool_types: tuple[str, ...] = ("function", "custom", "namespace")
    strict_beta_allowlist: bool = True
    beta_allowlist: tuple[str, ...] = ()


def positive_int(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def private_host(host):
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # No DNS rebinding: HTTP names other than localhost are refused.
    if address.is_loopback:
        return True
    networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
    return any(address in ipaddress.ip_network(net) for net in networks)


def load_config(path, *, environ=None):
    env = os.environ if environ is None else environ
    with Path(path).open("rb") as stream:
        raw = tomllib.load(stream)
    upstreams = {}
    for name, entry in raw.get("upstreams", {}).items():
        style = entry["api_style"]
        if style not in ("anthropic", "openai"):
            raise ValueError("unknown API style")
        parsed = urlsplit(entry["base_url"])
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("invalid upstream URL")
        _ = parsed.port  # Validate port.
        if not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", parsed.path):
            raise ValueError("invalid upstream path prefix")
        insecure = entry.get("allow_insecure_http", False)
        if type(insecure) is not bool:
            raise ValueError("allow_insecure_http must be boolean")
        if parsed.scheme == "http" and not (insecure and private_host(parsed.hostname)):
            raise ValueError("plain HTTP requires explicit opt-in and a loopback/RFC1918/ULA address")
        key_name = entry.get("key_env", "")
        if not isinstance(key_name, str) or (key_name and key_name not in env):
            raise ValueError("missing credential environment variable")
        key = env.get(key_name, "") if key_name else ""
        if key_name and not key or any(c in key for c in "\r\n"):
            raise ValueError("invalid credential environment variable")
        models = entry["models"]
        if not models or not all(
            isinstance(k, str) and isinstance(v, str) and k and v for k, v in models.items()
        ):
            raise ValueError("model map must contain nonempty strings")
        pricing = entry.get("pricing")
        if pricing is not None:
            if not pricing or not all(isinstance(v, dict) for v in pricing.values()):
                raise ValueError("pricing requires per-model tables keyed by upstream model id")
            for model, prices in pricing.items():
                if model not in models.values():
                    raise ValueError("pricing model is not in model map")
                if set(prices) != {"input", "output", "cache_read", "cache_write", "max_input_tokens"}:
                    raise ValueError("pricing requires four rates and max_input_tokens")
                if any(type(v) is not int or v < 0 for v in prices.values()):
                    raise ValueError("pricing must be nonnegative integer micro-USD per million tokens")
                positive_int(prices["max_input_tokens"], "max_input_tokens")
        pricing_source = entry.get("pricing_source")
        pricing_as_of = entry.get("pricing_as_of")
        if (pricing_source is not None or pricing_as_of is not None) and pricing is None:
            raise ValueError("pricing_source and pricing_as_of require pricing")
        # Short labels only (never URLs, hosts or free text) so they are safe to log.
        if pricing_source is not None and not (
            isinstance(pricing_source, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", pricing_source)
        ):
            raise ValueError("pricing_source must be a short label of letters, digits, '.', '_' or '-'")
        if pricing_as_of is not None:
            if not isinstance(pricing_as_of, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pricing_as_of):
                raise ValueError("pricing_as_of must be a YYYY-MM-DD date")
            datetime.date.fromisoformat(pricing_as_of)
        hosted = entry.get("self_hosted")
        if hosted is not None:
            required = {
                "weights_id",
                "revision",
                "quantization",
                "server_name",
                "server_version",
                "hardware",
                "context_length",
                "sampling",
            }
            if not required <= hosted.keys():
                raise ValueError("incomplete self_hosted manifest")
            positive_int(hosted["context_length"], "context_length")
            if not isinstance(hosted["sampling"], dict) or not isinstance(hosted["hardware"], dict):
                raise ValueError("hardware and sampling must be tables")
            if not all(
                isinstance(hosted[k], str) and hosted[k]
                for k in required - {"hardware", "sampling", "context_length"}
            ):
                raise ValueError("self_hosted identity fields must be nonempty strings")
        timeouts = Timeouts(**entry.get("timeouts", {}))
        for item, value in vars(timeouts).items():
            positive_int(value, item)
        refunds = entry.get("refund_statuses", [400, 401, 403, 404, 413, 422, 429, 529])
        if not isinstance(refunds, list) or any(type(v) is not int or not 400 <= v <= 599 for v in refunds):
            raise ValueError("refund_statuses must be HTTP error status integers")
        upstreams[name] = Upstream(
            name,
            style,
            entry["base_url"].rstrip("/"),
            dict(models),
            key,
            pricing,
            timeouts,
            entry.get("ca_file"),
            insecure,
            hosted,
            entry.get("provider"),
            frozenset(refunds),
            pricing_source,
            pricing_as_of,
        )
    if not upstreams:
        raise ValueError("at least one upstream is required")
    settings = raw.get("gateway", {})
    for name in (
        "max_body_bytes",
        "max_response_bytes",
        "max_nonstream_response_bytes",
        "max_depth",
        "max_connections",
        "header_timeout",
        "max_preauth_per_source",
        "max_connections_per_attempt",
        "max_log_bytes",
        "denial_log_burst",
        "denial_log_interval",
    ):
        if name in settings:
            positive_int(settings[name], name)
    if settings.get("max_depth", 64) > 128:
        raise ValueError("max_depth cannot exceed 128")
    for name in ("anthropic_tool_types", "openai_tool_types", "beta_allowlist"):
        if name in settings:
            if not isinstance(settings[name], list) or not all(isinstance(v, str) for v in settings[name]):
                raise ValueError(f"{name} must be a string array")
            settings[name] = tuple(settings[name])
    if settings.get("strict_beta_allowlist", True) is not True:
        raise ValueError("strict_beta_allowlist cannot be disabled")
    return Config(upstreams, **settings)
