"""Bounded, one-request-per-connection stdlib HTTP inference proxy."""

import contextlib
import hashlib
import hmac
import http.client
import io
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import uuid4

from .policy import (
    ROUTES,
    Denied,
    beta_headers,
    check_request,
    check_request_profile,
    parse_body,
    request_settings,
    route,
)
from .telemetry import MAX_BETA_LOG_BYTES, encoded, retry_after_ms
from .tokens import CorruptLedger
from .usage import Usage, declared_input_limit, pricing_snapshot, reservation

REQUEST_HEADERS = {"content-type", "accept", "anthropic-version", "user-agent", "idempotency-key"}
SETTLE_SECONDS = 30  # drain(): wait for cancelled workers to unwind before finalising them
RESPONSE_HEADERS = {"content-type", "retry-after", "request-id", "x-request-id"}
RATE_HEADER = re.compile(
    r"(?:x-ratelimit|anthropic-ratelimit)-(?:limit|remaining|reset)(?:-[a-z-]+)?$|anthropic-ratelimit-(?:requests|tokens|input-tokens|output-tokens)-(?:limit|remaining|reset)$"
)


def source_of(client_address):
    """Per-source key: the peer IP, or the one local owner of a Unix socket."""
    return client_address[0] if client_address else "unix"


class ConnectionLimits:
    """Bound idle header readers separately from authenticated connection owners."""

    def __init__(self, config):
        self.config = config
        self.lock = threading.Lock()
        self.preauth, self.attempts, self.owners = {}, {}, {}

    def admit(self, connection, source):
        with self.lock:
            if self.preauth.get(source, 0) >= self.config.max_preauth_per_source:
                return "source_connection_cap"
            self.preauth[source] = self.preauth.get(source, 0) + 1
            self.owners[connection] = (False, source)
        return None

    def _drop(self, connection):
        owner = self.owners.pop(connection, None)
        if owner:
            authenticated, key = owner
            counts = self.attempts if authenticated else self.preauth
            counts[key] -= 1
            if not counts[key]:
                del counts[key]

    def authenticate(self, connection, attempt):
        with self.lock:
            if self.attempts.get(attempt.attempt_id, 0) >= self.config.max_connections_per_attempt:
                return "attempt_connection_cap"
            self._drop(connection)
            self.attempts[attempt.attempt_id] = self.attempts.get(attempt.attempt_id, 0) + 1
            self.owners[connection] = (True, attempt.attempt_id)
        return None

    def release(self, connection):
        with self.lock:
            self._drop(connection)


class GatewayServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(
        self,
        address,
        config,
        registry,
        telemetry,
        *,
        clock=time.time,
        monotonic=time.monotonic,
        timer_factory=threading.Timer,
    ):
        self.unix_path = None
        if address[0] == "::1":
            self.address_family = socket.AF_INET6
        elif address[0] == "unix":
            # One attempt per gateway: a 0600 socket inside an operator-owned directory.
            self.address_family = socket.AF_UNIX
            self.unix_path = str(address[1])
            address = self.unix_path
        self.config, self.registry, self.telemetry = config, registry, telemetry
        self.clock, self.monotonic, self.timer_factory = clock, monotonic, timer_factory
        self.active, self.active_lock = set(), threading.Lock()
        self.slots = threading.BoundedSemaphore(config.max_connections)
        self.connections = ConnectionLimits(config)
        super().__init__(address, Handler)

    def server_bind(self):
        if self.unix_path is None:
            super().server_bind()
            return
        # Never reuse a foreign path: only a stale socket file is replaced.
        try:
            mode = os.lstat(self.unix_path).st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None:
            if not stat.S_ISSOCK(mode):
                raise OSError("listen path exists and is not a socket")
            os.unlink(self.unix_path)
        self.socket.bind(self.unix_path)
        self.unix_bound = True
        os.chmod(self.unix_path, 0o600)
        self.server_address = self.unix_path
        self.server_name, self.server_port = "unix", 0

    def register(self, handler):
        with self.active_lock:
            self.active.add(handler)

    def unregister(self, handler):
        with self.active_lock:
            self.active.discard(handler)

    def drain(self, timeout, *, settle=SETTLE_SECONDS):
        """Let in-flight requests finish for `timeout` seconds, then cancel the rest.

        Every permitted request ends with exactly one terminal row: a completed one as usual, a
        cancelled one as `gateway_shutdown` with its reservation retained as the charge.
        Cancellation is sticky and synchronised with the transition into upstream I/O, so no
        upstream work starts after it. A worker that still has not settled `settle` seconds after
        its sockets were shut is finalised from here, once, with the same conservative accounting
        (its own finalisation then becomes a no-op). Returns (cancelled, forced).
        """
        deadline = time.monotonic() + max(0, timeout)
        while time.monotonic() < deadline:
            with self.active_lock:
                if not self.active:
                    return 0, 0
            time.sleep(0.05)
        with self.active_lock:
            pending = list(self.active)
        for handler in pending:
            handler.cancel()
        deadline = time.monotonic() + settle
        while time.monotonic() < deadline:
            with self.active_lock:
                if not self.active:
                    break
            time.sleep(0.05)
        with self.active_lock:
            stuck = list(self.active)
        forced = 0
        for handler in stuck:
            forced += int(handler.force_finalize())
        return len(pending), forced

    def server_close(self):
        super().server_close()
        if self.unix_path is not None and getattr(self, "unix_bound", False):
            self.unix_bound = False
            with contextlib.suppress(OSError):
                os.unlink(self.unix_path)

    def process_request(self, request, client_address):
        limits = getattr(self, "connections", None)
        reason = limits.admit(request, source_of(client_address)) if limits else None
        if not reason and not self.slots.acquire(blocking=False):
            reason = "global_connection_cap"
            if limits:
                limits.release(request)
        if reason:
            start = int(self.clock() * 1000)
            row = {
                "start_utc_ms": start,
                "attempt": None,
                "route": None,
                "model_requested": None,
                "model_upstream": None,
                "upstream": None,
                "status": 429,
                "upstream_status": None,
                "latency_ms": 0,
                "time_to_first_byte_ms": None,
                "input_tokens": None,
                "output_tokens": None,
                "cache_read_tokens": None,
                "cache_write_tokens": None,
                "cost_micro_usd": None,
                "output_tokens_per_second_milli": None,
                "denied_reason": reason,
                "bytes_in": 0,
                "bytes_out": 0,
                "beta_values": [],
                "beta_values_dropped": 0,
                "beta_values_dropped_sha256": None,
            }
            self.telemetry.write(
                row,
                source=source_of(client_address),
                audit={
                    "start_utc_ms": start,
                    "attempt": None,
                    "reason": reason,
                    "excerpt": "$: [connection limit]",
                },
            )
            with contextlib.suppress(OSError):
                request.settimeout(1)
                request.sendall(
                    b"HTTP/1.1 429 Too Many Requests\r\nConnection: close\r\nRetry-After: 1\r\nContent-Type: application/json\r\n\r\n"
                    + encoded(
                        {"error": {"message": "cb-gateway: denied: " + reason, "type": "rate_limit_error"}}
                    )
                )
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            if limits:
                limits.release(request)
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release(request)
            self.slots.release()

    def handle_error(self, request, client_address):
        # Never let stdlib print a request/exception containing upstream credentials.
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "cb-gateway"
    sys_version = ""

    def log_message(self, *args):
        pass

    def log_error(self, message, *args):
        if message.startswith("Request timed out"):
            self.header_expired = True

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)

    def handle(self):
        self.started = self.server.monotonic()
        self.start_utc_ms = int(self.server.clock() * 1000)
        self.status = 400
        self.upstream_status = None
        self.attempt = None
        self.upstream = None
        self.model_requested = None
        self.denial = None
        self.bytes_in = self.bytes_out = 0
        self.first_byte_ms = None
        self.usage = Usage()
        self.cost = None
        self.permit = None
        self.contacted = False
        self.request_id = uuid4().hex
        self.request_start_utc_ms = None
        self.response_end_utc_ms = None
        self.retry_after = None
        self.provider_transport_failure = False
        self.provider_overload = False
        self.accounting_blocked = False
        self.expected_model = None
        self.settings = None  # Set only after check_request validated the body.
        self.cost_basis = None  # Set at settlement; _provenance derives it for permit-less requests.
        self.settlement_confirmed = None
        self.client_gone = False
        self.response_started = False
        self.header_expired = False
        self.header_deadline = self.started + self.server.config.header_timeout
        self.beta_values = []
        self.beta_values_dropped = 0
        self.beta_values_dropped_sha256 = None
        self.input_over_declared_limit = None
        self.safe_route = None
        self.requestline = ""
        self.request_version = "HTTP/1.1"
        self.command = ""
        self.cancelled = False
        self._abort = None
        self.cancel_lock = threading.Lock()
        self._finalized = False
        register = getattr(self.server, "register", None)
        if register:
            register(self)
        self.connection.settimeout(self.server.config.header_timeout)
        timer = self.server.timer_factory(self.server.config.header_timeout, self._header_timeout)
        timer.daemon = True
        self.header_timer = timer
        timer.start()
        try:
            self.handle_one_request()
        except (OSError, ValueError, http.client.HTTPException):
            self.denial = self.denial or Denied("client_disconnected", 400)
        finally:
            timer.cancel()
            self._finalize()

    def _finalize(self):
        """Settle the permit, release the connection slot and record the row, exactly once.

        Called from the worker's own unwinding and, as a last resort, from drain() for a worker
        that did not unwind after its sockets were shut; whichever runs first wins.
        """
        with self.cancel_lock:
            if self._finalized:
                return
            self._finalized = True
        if self.header_expired:
            self.denial = Denied("header_timeout", 408)
            self.status = 408
        if self.permit is not None:
            measured = self.usage.cost(self.upstream, self.expected_model)
            priced = self.upstream.pricing is not None and not self.upstream.self_hosted
            if not priced:
                self.cost = None
            elif not self.contacted or self._upstream_rejected():
                self.cost = 0
                self.cost_basis = "not_charged"
            elif (
                self._upstream_success()
                and measured is not None
                and not self.accounting_blocked
                and not self.cancelled
            ):
                self.cost, self.cost_basis = measured, "metered_usage_estimate"
            else:
                self.cost, self.cost_basis = self.permit.reserve, "reservation_upper_bound"
            try:
                self.settlement_confirmed = False
                self.server.registry.release(
                    self.permit,
                    cost=self.cost,
                    metered=self.cost_basis in ("metered_usage_estimate", "not_charged"),
                    blocked=self.accounting_blocked,
                    response_ids=self.usage.ids
                    if self.upstream_status and 200 <= self.upstream_status < 300
                    else (),
                )
                self.settlement_confirmed = True
            except (OSError, CorruptLedger):
                self.attempt.blocked = True
                self.cost = self.permit.reserve
                self.cost_basis = "reservation_settlement_unconfirmed"
                self.denial = Denied("registry_unavailable", 503)
        limits = getattr(self.server, "connections", None)
        if limits:
            limits.release(self.connection)
        self._record()
        self.close_connection = True
        unregister = getattr(self.server, "unregister", None)
        if unregister:
            unregister(self)

    def cancel(self):
        """Terminate this request at gateway shutdown: upstream and client sockets are shut, the
        row records `gateway_shutdown`, and the reservation stays charged (never a partial meter).

        The flag is set under the same lock that _forward takes to install its abort hook, so
        either the hook is seen here or _forward sees the flag before any upstream I/O."""
        with self.cancel_lock:
            self.cancelled = True
            abort = self._abort
        if abort is not None:
            abort()
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def force_finalize(self):
        """Drain's last resort for a worker still active after cancellation and settle: record the
        terminal row with the reservation as the charge. Returns False when the worker got there first."""
        with self.cancel_lock:
            if self._finalized:
                return False
            self.cancelled = True
        if self.denial is None or self.denial.reason != "gateway_shutdown":
            self.denial = Denied("gateway_shutdown", 503)
            if not self.response_started:
                self.status = 503
        self._finalize()
        return True

    def _header_timeout(self):
        if getattr(self, "headers_finished", False):
            return
        self.header_expired = True
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RD)

    def _headers_expired(self):
        if self.server.monotonic() >= self.header_deadline:
            self.header_expired = True
        return self.header_expired

    def handle_one_request(self):
        # Own request-line timeouts as well: stdlib otherwise closes silently.
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if self._headers_expired():
                raise Denied("header_timeout", 408)
            if len(self.raw_requestline) > 65536:
                raise Denied("headers_too_large", 431)
            if not self.raw_requestline:
                raise Denied("incomplete_headers", 400)
            if self.parse_request():
                self._dispatch()
                self.wfile.flush()
        except TimeoutError:
            self.header_expired = True
            self._deny(Denied("header_timeout", 408))
        except Denied as denial:
            self._deny(denial)

    def parse_request(self):
        words = self.raw_requestline.decode("iso-8859-1").split()
        self.raw_target = words[1] if len(words) >= 2 else ""
        block = bytearray()
        try:
            if not self.raw_requestline.endswith(b"\r\n"):
                raise Denied("incomplete_headers", 400)
            for _ in range(100):
                line = self.rfile.readline(65537)
                if self._headers_expired():
                    raise Denied("header_timeout", 408)
                if not line.endswith(b"\r\n"):
                    raise Denied("incomplete_headers", 400)
                block.extend(line)
                if len(block) > 65536:
                    raise Denied("headers_too_large", 431)
                if line == b"\r\n":
                    break
            else:
                raise Denied("headers_too_large", 431)
        except TimeoutError:
            self.header_expired = True
            self._deny(Denied("header_timeout", 408))
            return False
        except Denied as denial:
            self._deny(denial)
            return False
        self.headers_finished = True
        self.header_timer.cancel()
        if self._headers_expired():
            self._deny(Denied("header_timeout", 408))
            return False
        original = self.rfile
        try:
            self.rfile = io.BytesIO(block)
            ok = super().parse_request()
        finally:
            self.rfile = original
        return ok

    def _upstream_success(self):
        return self.upstream_status is not None and 200 <= self.upstream_status < 300

    def _upstream_rejected(self):
        if self.upstream_status in (408, 503):
            return self.provider_overload
        return self.upstream_status in self.upstream.refund_statuses

    def _identify_overload(self, raw):
        # Small, complete JSON bodies only; never classify generic proxy prose.
        if self.upstream_status not in (408, 503) or len(raw) > 16384:
            return
        try:
            body = json.loads(raw)
            error = body.get("error") if isinstance(body, dict) else None
            if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                return
            if self.upstream.provider == "anthropic" and self.upstream.api_style == "anthropic":
                self.provider_overload = (
                    body.get("type") == "error" and error.get("type") == "overloaded_error"
                )
            elif self.upstream.provider == "openai" and self.upstream.api_style == "openai":
                self.provider_overload = (
                    error.get("type") == "service_unavailable_error"
                    and error.get("code") == "server_is_overloaded"
                )
        except (ValueError, UnicodeError, RecursionError):
            pass

    def _collect_beta_values(self):
        # Only authenticated requests reach here. The HTTP parser already bounds
        # the entire header block to 64 KiB; scan without expanding comma runs.
        # A caller-chosen string never enters the log: a value is recorded only when the
        # operator allowlisted it. Every other distinct value is counted and folded, in
        # encounter order, into one SHA-256, so the row size does not depend on the caller.
        allowed = self.server.config.beta_allowlist
        seen = set()
        dropped = hashlib.sha256()
        encoded_bytes = 2  # JSON list brackets; include escaping, quotes and commas.
        for name in ("anthropic-beta", "openai-beta"):
            for raw in self.headers.get_all(name, []):
                for match in re.finditer(r"(?:^|,)([^,]*)", raw):
                    value = match[1].strip()
                    if value in seen:
                        continue
                    seen.add(value)
                    size = len(self.server.telemetry.scrub(encoded(value))) + bool(self.beta_values)
                    if (
                        value in allowed
                        and len(self.beta_values) < 32
                        and encoded_bytes + size <= MAX_BETA_LOG_BYTES
                    ):
                        self.beta_values.append(value)
                        encoded_bytes += size
                    else:
                        self.beta_values_dropped += 1
                        dropped.update(encoded(value) + b"\n")
        if self.beta_values_dropped:
            self.beta_values_dropped_sha256 = dropped.hexdigest()

    def _provenance(self):
        """Additive, bounded attempt metadata; null when the request never passed validation.

        Not an invoice: cost is the gateway's metered estimate from provider-reported
        usage and the operator's rates (or a reservation upper bound; see cost_basis).
        "unknown" means the provider did not report the value.
        ledger_debit_observed is the attempt's total debit when this request settled:
        it includes other in-flight reservations, so it is a high-water observation,
        never this request's or the attempt's actual spend.
        """
        settings = self.settings
        expected_model = self.expected_model
        upstream = self.upstream
        if settings is None:
            # A formal token makes authenticated pre-permit denials fully attributable known-zero
            # requests. Their malformed proposal never becomes provenance; the sealed settings and
            # sole registered model do. This keeps the denial auditable without letting one bad
            # request make the complete study permanently unpublishable.
            if self.attempt is None or self.attempt.request_profile is None:
                return None
            upstream = upstream or self.server.config.upstreams.get(self.attempt.upstream)
            if upstream is None or len(self.attempt.models) != 1:
                return None
            public_model = self.attempt.models[0]
            expected_model = upstream.models.get(public_model)
            if expected_model is None:
                return None
            settings = {
                "temperature_milli": "unrequested",
                "top_p_milli": "unrequested",
                "reasoning_effort": "unrequested",
                "thinking_type": "unrequested",
                "thinking_budget_tokens": "unrequested",
                "service_tier_requested": "unrequested",
                **(self.attempt.request_settings or {}),
            }
        u = self.usage
        snapshot = pricing_snapshot(upstream, expected_model)
        basis = self.cost_basis
        if basis is None:
            # No permit was granted, so nothing was forwarded or charged. That is
            # an exact zero even when this model has no price table: pricing is only
            # needed after a request can reach the provider.
            basis = "not_charged" if self.permit is None else "unpriced"
        confirmed = self.settlement_confirmed is True
        return {
            "version": 1,
            "model_configured": expected_model,
            "settings": settings,
            "service_tier_effective": u.service_tier or "unknown",
            "reasoning_tokens": u.reasoning_tokens,
            "usage_complete": bool(u.complete and u.input_seen and u.output_seen),
            "cost_basis": basis,
            "ledger_settlement": "confirmed"
            if confirmed
            else "unconfirmed"
            if self.settlement_confirmed is False
            else "no_permit",
            "ledger_debit_observed_micro_usd": self.attempt.spent if confirmed else None,
            **(snapshot or {"pricing_id": None}),
        }

    def _record(self):
        latency = max(0, int((self.server.monotonic() - self.started) * 1000))
        duration = max(1, latency - (self.first_byte_ms or 0))
        u = self.usage
        row = {
            "start_utc_ms": self.start_utc_ms,
            "attempt": self.attempt.attempt_id if self.attempt else None,
            "route": self.safe_route,
            "model_requested": self.model_requested,
            "model_upstream": u.model,
            "upstream": self.upstream.name if self.upstream else None,
            "status": self.status,
            "upstream_status": self.upstream_status,
            "request_id": self.request_id,
            "request_start_utc_ms": self.request_start_utc_ms,
            "response_end_utc_ms": self.response_end_utc_ms,
            "provider_contacted": self.contacted,
            "provider_transport_failure": self.provider_transport_failure,
            "retry_after_ms": retry_after_ms(self.retry_after, self.response_end_utc_ms)
            if self.response_end_utc_ms is not None
            else None,
            "latency_ms": latency,
            "time_to_first_byte_ms": self.first_byte_ms,
            "input_tokens": u.input if u.observed else None,
            "output_tokens": u.output if u.observed else None,
            "cache_read_tokens": u.cache_read if u.observed else None,
            "cache_write_tokens": u.cache_write if u.observed else None,
            "cost_micro_usd": self.cost,
            "output_tokens_per_second_milli": u.output * 1_000_000 // duration if u.observed else None,
            "denied_reason": self.denial.reason if self.denial else None,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "beta_values": self.beta_values,
            "beta_values_dropped": self.beta_values_dropped,
            "beta_values_dropped_sha256": self.beta_values_dropped_sha256,
            "input_over_declared_limit": self.input_over_declared_limit,
            "budget_overshoot_micro_usd": max(0, self.attempt.spent - self.attempt.spend_cap_micro_usd)
            if self.attempt
            else 0,
            "provenance": self._provenance(),
        }
        audit = None
        if self.denial:
            excerpt = encoded({"path": self.denial.path[:1024], "value": self.denial.value}).decode()[:1024]
            audit = {
                "start_utc_ms": self.start_utc_ms,
                "attempt": row["attempt"],
                "route": self.safe_route,
                "reason": self.denial.reason,
                "excerpt": excerpt,
            }
        self.server.telemetry.write(row, audit=audit, source=source_of(self.client_address))

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler parser refusals also enter the audit trail.
        self._deny(Denied("malformed_http", code))

    def _reply(self, status, body, headers=None):
        self.status = status
        self.send_response_only(status)
        for key, value in (headers or {"content-type": "application/json"}).items():
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.response_started = True
        if body:
            self.wfile.write(body)
            self.wfile.flush()
            self.bytes_out += len(body)
        self.close_connection = True

    def _deny(self, denial):
        self.denial = denial
        if self.response_started:
            return  # SSE already sent: close without a success terminator.
        message = f"cb-gateway: denied: {denial.reason}"
        style = (
            self.upstream.api_style if self.upstream else (ROUTES.get(getattr(self, "path", "")) or "openai")
        )
        if style == "anthropic":
            error = {
                "type": "error",
                "error": {
                    "type": "permission_error" if denial.status == 403 else "invalid_request_error",
                    "message": message,
                },
            }
        else:
            error = {"error": {"message": message, "type": "invalid_request_error", "code": denial.reason}}
        self._reply(
            denial.status,
            encoded(error),
            {"content-type": "application/json", "Retry-After": "1"} if denial.status == 429 else None,
        )

    def _dispatch(self):
        try:
            self._request()
        except Denied as denial:
            self._deny(denial)
        except CorruptLedger:
            self._deny(Denied("registry_unavailable", 503))
        except TimeoutError:
            self._deny(Denied("upstream_timeout", 504))
        except (OSError, http.client.HTTPException):
            self._deny(Denied("upstream_connection", 502))

    def _request(self):
        # Header timeout is an absolute deadline, cancelled only after the parser finishes.
        if self._headers_expired():
            raise Denied("header_timeout", 408)
        if any("\n" in v or "\r" in v for v in self.headers.values()):
            raise Denied("folded_header", 400)
        authorization = self.headers.get_all("Authorization", [])
        api_keys = self.headers.get_all("x-api-key", [])
        if len(authorization) + len(api_keys) != 1:
            raise Denied("invalid_token", 401)
        if authorization:
            if not authorization[0].startswith("Bearer "):
                raise Denied("invalid_token", 401)
            token = authorization[0][7:]
        else:
            token = api_keys[0]
        self.attempt = self.server.registry.authenticate(token)
        if self.attempt is None:
            raise Denied("invalid_token", 401)
        rate_denial = self.server.registry.take_rate(self.attempt)
        if rate_denial:
            raise Denied(rate_denial, 401 if rate_denial == "expired_token" else 429)
        limits = getattr(self.server, "connections", None)
        if limits:
            denial = limits.authenticate(self.connection, self.attempt)
            if denial:
                raise Denied(denial, 429)
        self._collect_beta_values()
        self.upstream = self.server.config.upstreams.get(self.attempt.upstream)
        if self.upstream is None:
            raise Denied("upstream_denied")
        self.usage.api_style = self.upstream.api_style
        if self.header_expired:
            raise Denied("header_timeout", 408)
        style = route(self.command, self.raw_target)
        self.path = self.path.removesuffix("?beta=true")  # route() accepted exactly this query
        self.safe_route = self.path
        if style is not None and style != self.upstream.api_style:
            raise Denied("api_style_denied")
        # Framing is validated even for local models; never accept ambiguous framing.
        if self.headers.get_all("Transfer-Encoding"):
            raise Denied("transfer_encoding", 400)
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]+", lengths[0])):
            raise Denied("invalid_content_length", 400)
        length = (
            int(lengths[0])
            if lengths and len(lengths[0]) < 12
            else (self.server.config.max_body_bytes + 1 if lengths else None)
        )
        if length is not None and length > self.server.config.max_body_bytes:
            raise Denied("body_too_large", 413)
        models = {k: v for k, v in self.upstream.models.items() if k in self.attempt.models}
        if self.command == "GET":
            if length:
                raise Denied("get_body", 400)
            # The beta allowlist holds for the model listing as for POST: a zero-cost request
            # must not carry, or be logged with, flags the operator did not list.
            beta_headers(self.headers, self.server.config, self.upstream.api_style)
            self._acquire(0)
            self._reply(
                200,
                encoded(
                    {
                        "object": "list",
                        "data": [
                            {"id": name, "object": "model", "owned_by": "conveyorbench"}
                            for name in sorted(models)
                        ],
                    }
                ),
            )
            return
        if length is None:
            raise Denied("content_length_required", 411)
        if (
            self.headers.get_content_type() != "application/json"
            or len(self.headers.get_all("Content-Type", [])) != 1
        ):
            raise Denied("json_content_type", 415)
        for name in sorted(REQUEST_HEADERS | {"anthropic-beta", "openai-beta"}):
            if len(self.headers.get_all(name, [])) > 1:
                raise Denied("duplicate_header", 400)
        # The body has a fixed total deadline too, so a byte trickle cannot retain a slot.
        self.connection.settimeout(self.upstream.timeouts.idle)
        body_timer = self.server.timer_factory(self.upstream.timeouts.total, self._body_timeout)
        body_timer.daemon = True
        body_timer.start()
        try:
            raw = self.rfile.read(length)
            self.bytes_in = len(raw)
            if len(raw) != length:
                raise Denied("incomplete_body", 400)
        except TimeoutError:
            raise Denied("body_timeout", 408) from None
        finally:
            body_timer.cancel()
        body = parse_body(
            raw, max_depth=self.server.config.max_depth, max_bytes=self.server.config.max_body_bytes
        )
        beta, _ = beta_headers(self.headers, self.server.config, style)
        checked = check_request(
            body,
            style,
            models,
            self.server.registry.known_responses(self.attempt),
            route_name=self.path,
            anthropic_tool_types=self.server.config.anthropic_tool_types,
            openai_tool_types=self.server.config.openai_tool_types,
            max_output_tokens=self.attempt.max_output_tokens,
        )
        self.expected_model = checked["model"]
        self.settings = request_settings(checked)
        count_only = (
            self.attempt.request_profile == "claude-code"
            and self.path == "/v1/messages/count_tokens"
        )
        mismatched = (
            []
            if count_only
            else sorted(
                name
                for name, expected in (self.attempt.request_settings or {}).items()
                if self.settings.get(name) != expected
            )
        )
        if mismatched:
            name = mismatched[0]
            attempted = self.settings.get(name)
            # The audit row retains the attempted scalar, while the bounded provenance group uses
            # the sealed settings. Nothing was forwarded under the rejected configuration; letting
            # its proposal become an observed configuration would let one denial poison publication.
            self.settings = {**self.settings, **self.attempt.request_settings}
            raise Denied("settings_mismatch", 403, path="$." + name, value=attempted)
        if count_only:
            # Token counting performs no generation, so the native client's request need not
            # restate every generation setting. Attribute its zero-cost row to the attempt's
            # sealed configuration rather than rejecting the compatibility probe.
            self.settings = {**self.settings, **(self.attempt.request_settings or {})}
        if self.attempt.request_profile is not None:
            check_request_profile(checked, self.path, self.attempt.request_profile)
        if (
            self.upstream.pricing is not None
            and not self.upstream.self_hosted
            and self.expected_model not in self.upstream.pricing
        ):
            raise Denied("unpriced_model")
        self.model_requested = body["model"]
        headers = {name: self.headers[name] for name in sorted(REQUEST_HEADERS) if name in self.headers}
        headers.update(beta)
        if "idempotency-key" in headers:
            headers["idempotency-key"] = hmac.new(
                token.encode(), headers["idempotency-key"].encode(), "sha256"
            ).hexdigest()
        # Neither caller credentials nor caller-controlled routing headers cross the boundary.
        if self.upstream.key:
            headers["x-api-key" if style == "anthropic" else "Authorization"] = (
                self.upstream.key if style == "anthropic" else f"Bearer {self.upstream.key}"
            )
        headers["Accept-Encoding"] = "identity"
        wire = encoded(checked)
        limit = declared_input_limit(self.upstream, self.expected_model)
        self.input_over_declared_limit = None if limit is None else len(wire) > limit
        bound = next(
            (
                checked[k]
                for k in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if k in checked
            ),
            0,
        )
        reserve = (
            0
            if self.path == "/v1/messages/count_tokens"
            else reservation(self.upstream, self.expected_model, len(wire), bound)
        )
        referenced_ids = []
        if self.path == "/v1/responses":
            if "previous_response_id" in checked:
                referenced_ids.append(checked["previous_response_id"])
            if isinstance(checked.get("input"), list):
                referenced_ids.extend(item["id"] for item in checked["input"] if "id" in item)
        self._acquire(reserve, response_ids=referenced_ids)
        self._forward(wire, headers)

    def _acquire(self, reserve, *, response_ids=()):
        try:
            permit = self.server.registry.acquire(
                self.attempt, reserve=reserve, rate_checked=True, response_ids=response_ids
            )
        except (OSError, CorruptLedger):
            self.attempt.blocked = True
            raise Denied("registry_unavailable", 503) from None
        if isinstance(permit, str):
            raise Denied(permit, 401 if permit == "expired_token" else 429)
        self.permit = permit
        self.request_start_utc_ms = int(self.server.clock() * 1000)
        self.server.telemetry.request_started(
            self.attempt.attempt_id, self.request_start_utc_ms, self.request_id
        )

    def _check_usage(self):
        if self.upstream.pricing is None or self.upstream.self_hosted:
            return
        if self.usage.models - {self.expected_model}:
            self.accounting_blocked = True
            raise Denied("upstream_model_mismatch", 502)
        measured = self.usage.cost(self.upstream, self.expected_model)
        if measured is not None and measured > self.permit.reserve:
            self.accounting_blocked = True
            raise Denied("upstream_usage_exceeds_reservation", 502)

    def _body_timeout(self):
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RD)

    def _forward(self, body, headers):
        upstream = self.upstream
        url = urlsplit(upstream.base_url)
        prefix = url.path.rstrip("/")
        suffix = self.path[3:] if prefix.endswith("/v1") else self.path
        target = prefix + suffix
        timeout = min(upstream.timeouts.connect, upstream.timeouts.total)
        if url.scheme == "https":
            connection = http.client.HTTPSConnection(
                url.hostname,
                url.port,
                timeout=timeout,
                context=ssl.create_default_context(cafile=upstream.ca_file),
            )
        else:
            connection = http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)
        expired = threading.Event()
        total_deadline = self.server.monotonic() + upstream.timeouts.total
        response_holder = []
        phase = "connect"

        def timeout_denial():
            # A caller can deliberately choose a request that stays silent until either stream
            # timeout. Treat every gateway-enforced timeout as the caller's bounded request,
            # never as proof of a provider outage that can earn an infrastructure retry.
            gateway_limit = (
                expired.is_set()
                or self.server.monotonic() >= total_deadline
                or phase in ("first_byte", "idle")
            )
            self.provider_transport_failure = (
                not gateway_limit and self.contacted and phase in ("first_byte", "idle")
            )
            return Denied("gateway_timeout" if gateway_limit else "upstream_timeout", 504)

        upstream_sock = []  # the one stable reference, set right after connect; never re-read

        def abort():
            # Sticky first: a worker that is between I/O calls sees `expired` and unwinds even
            # when no socket exists yet. Then shut the socket through the stable reference, so
            # ownership moving from the connection to the response (getresponse detaches it for a
            # Connection: close reply) can never turn this into a dereference of None.
            expired.set()
            sock = upstream_sock[0] if upstream_sock else None
            if sock is not None:
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    sock.shutdown(socket.SHUT_RDWR)

        timer = self.server.timer_factory(upstream.timeouts.total, abort)
        timer.daemon = True
        timer.start()
        with self.cancel_lock:
            if self.cancelled:
                # Cancelled between the permit/start row and here: no upstream work may start.
                timer.cancel()
                raise Denied("gateway_shutdown", 503)
            self._abort = abort
        try:
            connection.connect()
            upstream_sock.append(connection.sock)
            if expired.is_set():
                raise Denied("upstream_timeout", 504)  # cancelled during connect: mapped below
            connection.sock.settimeout(min(upstream.timeouts.first_byte, upstream.timeouts.total))
            self.contacted = True
            phase = "first_byte"
            connection.request("POST", target, body=body, headers=headers)
            response = connection.getresponse()
            response_holder.append(response)
            if expired.is_set():
                raise Denied("upstream_timeout", 504)
            phase = "idle"
            self.first_byte_ms = max(0, int((self.server.monotonic() - self.started) * 1000))
            self.upstream_status = response.status
            self.retry_after = response.getheader("Retry-After")
            if 300 <= response.status < 400:
                raise Denied("upstream_redirect", 502)
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise Denied("upstream_encoding", 502)
            is_sse = (
                response.getheader("Content-Type", "").split(";")[0].strip().lower() == "text/event-stream"
            )
            maximum = self.server.config.max_response_bytes
            if not is_sse:
                maximum = min(maximum, self.server.config.max_nonstream_response_bytes)
            content_length = response.getheader("Content-Length")
            if content_length is not None and (
                not content_length.isdecimal() or len(content_length) > 12 or int(content_length) > maximum
            ):
                raise Denied("response_too_large", 502)
            if connection.sock:
                connection.sock.settimeout(upstream.timeouts.idle)
            # HTTPConnection can transfer ownership of a close-delimited socket to the response.
            elif response.fp and response.fp.raw:
                response.fp.raw._sock.settimeout(upstream.timeouts.idle)
            allowed = {}
            for name, value in response.getheaders():
                lower = name.lower()
                if lower in RESPONSE_HEADERS or RATE_HEADER.fullmatch(lower):
                    if "\r" in value or "\n" in value:
                        raise Denied("upstream_headers", 502)
                    allowed[lower] = self.server.telemetry.scrub(value.encode()).decode()
            if is_sse:
                try:
                    self._reply(response.status, b"", allowed)
                except OSError:
                    self.client_gone = True
                    self.denial = Denied("client_disconnected", 400)
                self._stream(response, maximum, expired)
                self.response_end_utc_ms = int(self.server.clock() * 1000)
            else:
                data = bytearray()
                while True:
                    chunk = response.read1(min(65536, maximum + 1 - len(data)))
                    if expired.is_set():
                        raise Denied("upstream_timeout", 504)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > maximum:
                        raise Denied("response_too_large", 502)
                self.response_end_utc_ms = int(self.server.clock() * 1000)
                if self._upstream_success():
                    self.usage.parse(data, final=True, max_depth=self.server.config.max_depth)
                    self._check_usage()
                self._identify_overload(data)
                safe = self.server.telemetry.scrub(bytes(data))
                try:
                    self._reply(response.status, safe, allowed)
                except OSError:
                    self.client_gone = True
                    self.denial = Denied("client_disconnected", 400)
        except Denied as denial:
            if self.cancelled:
                raise Denied("gateway_shutdown", 503) from None
            if denial.reason == "upstream_timeout":
                raise timeout_denial() from None
            raise
        except (OSError, http.client.HTTPException) as exc:
            if self.cancelled:
                raise Denied("gateway_shutdown", 503) from None
            if expired.is_set() or isinstance(exc, TimeoutError):
                raise timeout_denial() from None
            # Only a reset or close before the response headers is a provider wait. Inside a 200 body it does not
            # count in V0.1 (spec 06 s3.4), whether the provider closes gracefully or resets.
            self.provider_transport_failure = (
                self.contacted
                and self.upstream_status is None
                and isinstance(exc, (ConnectionError, http.client.RemoteDisconnected))
            )
            raise Denied("upstream_connection", 502) from None
        finally:
            self._abort = None
            if self.response_end_utc_ms is None:
                self.response_end_utc_ms = int(self.server.clock() * 1000)
            timer.cancel()
            for response in response_holder:
                response.close()
            connection.close()

    def _stream(self, response, maximum, expired):
        pending = bytearray()
        received = 0
        while True:
            chunk = response.read1(min(16384, maximum + 1 - received))
            if expired.is_set():
                raise Denied("upstream_timeout", 504)
            if not chunk:
                break
            received += len(chunk)
            if received > maximum:
                raise Denied("response_too_large", 502)
            pending.extend(chunk)
            # Forward complete SSE events immediately, with a bounded event buffer.
            while True:
                match = re.search(rb"\r?\n\r?\n", pending)
                if match is None:
                    break
                if match.end() > min(maximum, 1024 * 1024):
                    raise Denied("sse_event_too_large", 502)
                event = bytes(pending[: match.end()])
                del pending[: match.end()]
                self._event(event)
            if len(pending) > min(maximum, 1024 * 1024):
                raise Denied("sse_event_too_large", 502)
        if pending:
            self._event(bytes(pending))

    def _event(self, event):
        values = [line[5:].lstrip() for line in event.splitlines() if line.startswith(b"data:")]
        if values and self._upstream_success():
            self.usage.parse(b"\n".join(values), max_depth=self.server.config.max_depth)
            self._check_usage()
        if self.client_gone:
            return
        safe = self.server.telemetry.scrub(event)
        try:
            self.wfile.write(safe)
            self.wfile.flush()
            self.bytes_out += len(safe)
        except OSError:
            self.client_gone = True
            self.denial = Denied("client_disconnected", 400)
