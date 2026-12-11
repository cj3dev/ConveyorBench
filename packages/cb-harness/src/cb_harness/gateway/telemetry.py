"""Metadata only; integers on disk, no request/response content."""

import json
import os
import re
import tempfile
import threading
import time
from bisect import bisect_left
from collections import defaultdict
from email.utils import parsedate_to_datetime
from pathlib import Path
from uuid import uuid4

from .policy import EFFORT_LEVELS, SERVICE_TIERS, THINKING_TYPES


def encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


# Hard upper bounds for one line of requests.jsonl. Every string in a row is an enum, an
# operator label or a digest, so ordinary rows stay far below the terminal bound; a row above
# it is cut down to its accounting fields (never dropped). The attempt runner's preflight
# multiplies these bounds by the request rate (request_log_worst_case_bytes).
MAX_REQUEST_ROW_BYTES = 4096
MAX_START_ROW_BYTES = 512
MAX_SUPPRESSION_ROW_BYTES = 1024
MAX_BETA_LOG_BYTES = 1024


def _compact(value):
    """A row with every string cut to 64 characters and every list emptied."""
    if isinstance(value, dict):
        return {str(key)[:64]: _compact(item) for key, item in value.items()}
    if isinstance(value, str):
        return value[:64]
    return [] if isinstance(value, list) else value


def request_log_kept_bytes(max_bytes):
    """Bytes of request rows that survive for certain: the live file plus its one backup."""
    return 2 * (max_bytes * 3 // 16 - MAX_REQUEST_ROW_BYTES)


def request_log_worst_case_bytes(rate, seconds, *, denial_burst=10, denial_interval=60):
    """Most bytes one attempt can add to requests.jsonl in `seconds` under its rate limit.

    A request that takes a rate credit writes at most a start row, a terminal row and two
    flushed suppression rows. A request refused for lack of credit is a sampled denial: at
    most `denial_burst` terminal rows per `denial_interval`, the rest is one pending row.
    """
    credited = rate["burst"] + (rate["requests_per_minute"] * seconds + 59) // 60
    sampled = (seconds // denial_interval + 1) * denial_burst
    per_credited = MAX_START_ROW_BYTES + MAX_REQUEST_ROW_BYTES + 2 * MAX_SUPPRESSION_ROW_BYTES
    return credited * per_credited + sampled * (MAX_REQUEST_ROW_BYTES + MAX_SUPPRESSION_ROW_BYTES)


def retry_after_ms(value, response_end_ms):
    """Normalize Retry-After delta-seconds or HTTP-date; invalid means absent."""
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        value = value.lstrip("0") or "0"
        # HTTP headers are bounded, but avoid Python's huge-integer conversion limit.
        return int(value) * 1000 if len(value) < 16 else 10**19
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            return None
        return max(0, int(date.timestamp() * 1000) - response_end_ms)
    except (ValueError, TypeError, OverflowError):
        return None


class Telemetry:
    def __init__(
        self,
        directory,
        *,
        secrets=(),
        max_bytes=80 * 1024 * 1024,
        denial_burst=10,
        denial_interval=60,
        clock=time.monotonic,
    ):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        # One serving process owns this directory. Only mkstemp's exact names
        # here are crash remnants; never traverse into neighboring directories.
        for temporary in self.directory.iterdir():
            if re.fullmatch(r"\.suppressed-[a-z0-9_]{8}", temporary.name) and (
                temporary.is_file() or temporary.is_symlink()
            ):
                temporary.unlink(missing_ok=True)
        self.secrets = tuple(secret.encode() for secret in secrets if secret)
        self.lock = threading.Lock()
        self.max_bytes = max_bytes
        self.denial_burst, self.denial_interval, self.clock = denial_burst, denial_interval, clock
        self.denials = {}
        self.attempt_denials = {}
        self.pending_path = self.directory / "requests-suppressed.jsonl"
        self.pending = {}
        if self.pending_path.exists():
            try:
                for line in self.pending_path.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    self.pending[row["attempt"]] = row
            except (OSError, ValueError, KeyError):
                self._mark_incomplete()
        # Independent rotation budgets: unauthenticated traffic cannot evict an
        # attempt's request or audit rows. All eight files share the total cap.
        self.file_limits = {
            "requests.jsonl": max_bytes * 3 // 16,
            "audit.jsonl": max_bytes * 3 // 16,
            "unauthenticated.jsonl": max_bytes // 16,
            "unauthenticated-audit.jsonl": max_bytes // 16,
        }
        # A restart or a lower cap must also bound logs from earlier versions.
        for name, limit in self.file_limits.items():
            for suffix in ("", ".1"):
                path = self.directory / (name + suffix)
                try:
                    if path.stat(follow_symlinks=False).st_size > limit:
                        path.rename(str(path) + ".archive." + uuid4().hex)
                except OSError:
                    pass

    def scrub(self, raw, extra=()):
        for secret in sorted((*self.secrets, *(s.encode() for s in extra if s)), key=len, reverse=True):
            raw = raw.replace(secret, b"[REDACTED]")
            # JSON escaping can change credential representation.
            escaped = json.dumps(secret.decode(), ensure_ascii=True)[1:-1].encode()
            raw = raw.replace(escaped, b"[REDACTED]")
        return raw

    def _append(self, name, value, extra_secrets=()):
        if value is None:
            return True
        raw = self.scrub(encoded(value), extra_secrets) + b"\n"
        limit = self.file_limits[name]
        row_limit = limit
        if name == "requests.jsonl":
            row_limit = min(limit, MAX_REQUEST_ROW_BYTES)
            if len(raw) > row_limit:
                raw = self.scrub(encoded({**_compact(value), "row_compacted": True}), extra_secrets) + b"\n"
        if len(raw) > row_limit:
            if name == "requests.jsonl":
                self._mark_incomplete()
            return False
        path = self.directory / name
        try:
            size = path.stat(follow_symlinks=False).st_size if path.exists() else 0
            if size + len(raw) > limit:
                # One rotation keeps every row (summarize reads the backup). Replacing a
                # backup is the moment rows are really lost.
                if name == "requests.jsonl" and os.path.lexists(str(path) + ".1"):
                    self._mark_incomplete()
                os.replace(path, str(path) + ".1")
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "ab") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
            return True
        except OSError:
            # Disk/log failures must never interrupt inference or settlement.
            if name == "requests.jsonl":
                self._mark_incomplete()
            return False

    def _mark_incomplete(self):
        try:
            fd = os.open(
                self.directory / "requests.incomplete",
                os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW,
                0o600,
            )
            os.close(fd)
        except OSError:
            pass

    def _save_pending(self):
        # One coalesced run per attempt; counts are visible without waiting for
        # another request/interval or relying on an in-memory shutdown hook.
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=".suppressed-", dir=self.directory)
            with os.fdopen(fd, "wb") as stream:
                for row in self.pending.values():
                    raw = self.scrub(encoded(row)) + b"\n"
                    if len(raw) > MAX_SUPPRESSION_ROW_BYTES:
                        self._mark_incomplete()
                        return False
                    stream.write(raw)
            os.replace(temporary, self.pending_path)
            return True
        except OSError:
            self._mark_incomplete()
            return False
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _flush_pending(self, attempt):
        row = self.pending.get(attempt)
        if row is not None and self._append("requests.jsonl", row):
            del self.pending[attempt]
            self._save_pending()
        # A crash between append and snapshot replacement can duplicate a run;
        # summarize deduplicates by suppression_id, taking its largest count.

    def _sample_attempt(self, row, now):
        attempt = row["attempt"]
        state = self.attempt_denials.get(attempt)
        if state is None or now - state[0] >= self.denial_interval:
            state = self.attempt_denials[attempt] = [now, 0]
        if state[1] < self.denial_burst:
            state[1] += 1
            return False
        previous = self.pending.get(attempt)
        # A sampled formal denial still carries the sealed, bounded configuration that makes
        # its zero cost attributable. Preserve that identity in the aggregate and start a new
        # run if it changes; otherwise a denial flood could make the study unpublishable merely
        # by crossing the sampling threshold.
        provenance = _suppressed_provenance(row)
        if previous is not None and any(
            previous.get(key) != value
            for key, value in (
                ("status", row.get("status")),
                ("denied_reason", row.get("denied_reason")),
                ("provenance", provenance),
            )
        ):
            self._flush_pending(attempt)
            if attempt in self.pending:  # disk error; preserve the original row
                return False
            previous = None
        if previous is None:
            previous = {
                key: row.get(key)
                for key in ("attempt", "start_utc_ms", "status", "denied_reason", "latency_ms")
            }
            previous["provenance"] = provenance
            previous.update(event="denials_suppressed", suppression_id=uuid4().hex, suppressed_count=0)
            self.pending[attempt] = previous
        previous["suppressed_count"] += 1
        previous["last_start_utc_ms"] = row.get("start_utc_ms")
        previous["latency_ms"] = row.get("latency_ms")
        self._save_pending()
        return True

    def request_started(self, attempt, start, request_id):
        """Persist a permit-time boundary before forwarding, without sampling."""
        with self.lock:
            self._flush_pending(attempt)
            self._append(
                "requests.jsonl",
                {
                    "event": "request_start",
                    "attempt": attempt,
                    "start_utc_ms": start,
                    "request_id": request_id,
                },
            )

    def write(self, row, *, audit=None, extra_secrets=(), source=None):
        with self.lock:
            now = self.clock()
            # Emitted on the first traffic after each interval; no background daemon.
            for key, state in list(self.denials.items()):
                if now - state[0] >= self.denial_interval:
                    if state[2]:
                        self._append(
                            "unauthenticated.jsonl",
                            {"event": "denials_suppressed", "source": key, "suppressed_count": state[2]},
                        )
                    del self.denials[key]
            has_accounting = any(
                row.get(key) is not None
                for key in (
                    "cost_micro_usd",
                    "input_tokens",
                    "output_tokens",
                    "cache_read_tokens",
                    "cache_write_tokens",
                )
            )
            # Provider responses (including zero-cost 429/5xx) and all rows
            # carrying cost/usage are always individual request rows.
            sampleable = (
                row.get("denied_reason")
                and not has_accounting
                and row.get("upstream_status") is None
                and not row.get("provider_transport_failure")
                and row.get("request_start_utc_ms") is None
            )
            if sampleable and row.get("attempt") is not None and self._sample_attempt(row, now):
                return
            if sampleable and row.get("attempt") is None:
                key = source or "unknown"
                # Bound tracking memory even when clients rotate source addresses.
                if key not in self.denials and len(self.denials) >= 4096:
                    key = "overflow"
                state = self.denials.setdefault(key, [now, 0, 0])
                if state[1] >= self.denial_burst:
                    state[2] += 1
                    return
                state[1] += 1
            if row.get("attempt") is None:
                self._append("unauthenticated.jsonl", row, extra_secrets)
                self._append("unauthenticated-audit.jsonl", audit, extra_secrets)
            else:
                self._flush_pending(row["attempt"])
                self._append("requests.jsonl", row, extra_secrets)
                self._append("audit.jsonl", audit, extra_secrets)


COST_BASES = frozenset(
    {
        "unpriced",
        "not_charged",
        "metered_usage_estimate",
        "reservation_upper_bound",
        "reservation_settlement_unconfirmed",
    }
)
_LABEL = re.compile(r"[A-Za-z0-9._:/@+-]{1,128}")
_SOURCE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HEX16 = re.compile(r"[0-9a-f]{16}")


def _text(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else "invalid"


def _choice(value, allowed, extra=()):
    return value if isinstance(value, str) and (value in allowed or value in extra) else "invalid"


def _configuration(row):
    """Group key and identity for a row's provenance; None without validated settings.

    Every field is checked against a fixed enum, integer or shape; anything else
    becomes "invalid". Model ids and the pricing source are the only free-form fields:
    operator labels bounded by character set and length.
    """
    provenance = row.get("provenance")
    if not isinstance(provenance, dict) or not isinstance(provenance.get("settings"), dict):
        return None
    settings = provenance["settings"]
    budget = settings.get("thinking_budget_tokens")
    pricing_id = provenance.get("pricing_id")
    as_of = provenance.get("pricing_as_of", "unknown")
    source = provenance.get("pricing_source", "unknown")
    identity = {
        "model_configured": _text(provenance.get("model_configured"), _LABEL),
        "pricing_id": None if pricing_id is None else _text(pricing_id, _HEX16),
        "pricing_source": "unknown" if source == "unknown" else _text(source, _SOURCE),
        "pricing_as_of": "unknown" if as_of == "unknown" else _text(as_of, _DATE),
        "service_tier_effective": _choice(
            provenance.get("service_tier_effective"), SERVICE_TIERS, ("unknown",)
        ),
        "service_tier_requested": _choice(settings.get("service_tier_requested"), (), ("unrequested",)),
        "reasoning_effort": _choice(settings.get("reasoning_effort"), EFFORT_LEVELS, ("unrequested",)),
        "thinking_type": _choice(settings.get("thinking_type"), THINKING_TYPES, ("unrequested",)),
        "thinking_budget_tokens": budget
        if type(budget) is int and 0 < budget < 10**12
        else "unrequested"
        if budget == "unrequested"
        else "invalid",
    }
    return json.dumps(identity, sort_keys=True), identity


def _suppressed_provenance(row):
    """Minimal validated provenance needed to aggregate a sampled denial."""
    configuration = _configuration(row)
    if configuration is None:
        return None
    _, identity = configuration
    basis = row["provenance"].get("cost_basis")
    basis = basis if isinstance(basis, str) and basis in COST_BASES else "invalid"
    return {
        "model_configured": identity["model_configured"],
        "pricing_id": identity["pricing_id"],
        "pricing_source": identity["pricing_source"],
        "pricing_as_of": identity["pricing_as_of"],
        "service_tier_effective": identity["service_tier_effective"],
        "settings": {
            "service_tier_requested": identity["service_tier_requested"],
            "reasoning_effort": identity["reasoning_effort"],
            "thinking_type": identity["thinking_type"],
            "thinking_budget_tokens": identity["thinking_budget_tokens"],
        },
        "usage_complete": False,
        "reasoning_tokens": None,
        "cost_basis": basis,
    }


def _new_group(identity):
    return {
        **identity,
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "usage_complete_requests": 0,
        "usage_incomplete_requests": 0,
        "cost_known_requests": 0,
        "cost_unknown_requests": 0,
        "cost_known_subtotal_micro_usd": 0,
        "reasoning_reported_requests": 0,
        "reasoning_unreported_requests": 0,
        "reasoning_tokens_observed_subtotal": 0,
        "cost_bases": {},
    }


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _accumulate(group, row, count=1):
    provenance = row["provenance"]
    group["requests"] += count
    for name in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
        group[name] += (_count(row.get(name)) or 0) * count
    group[
        "usage_complete_requests" if provenance.get("usage_complete") is True else "usage_incomplete_requests"
    ] += count
    basis = provenance.get("cost_basis")
    basis = basis if isinstance(basis, str) and basis in COST_BASES else "invalid"
    group["cost_bases"][basis] = group["cost_bases"].get(basis, 0) + count
    cost = _count(row.get("cost_micro_usd"))
    # A request denied before any permit was charged exactly zero, even though its row
    # carries no cost field; zero stays a known zero, absence stays unknown.
    if cost is None and basis == "not_charged":
        cost = 0
    if cost is None:
        group["cost_unknown_requests"] += count
    else:
        group["cost_known_requests"] += count
        group["cost_known_subtotal_micro_usd"] += cost * count
    reasoning = _count(provenance.get("reasoning_tokens"))
    if reasoning is None:
        group["reasoning_unreported_requests"] += count
    else:
        group["reasoning_reported_requests"] += count
        group["reasoning_tokens_observed_subtotal"] += reasoning * count


def _finish(group):
    """Totals are null (never a partial sum) when any request's value is unknown."""
    group["cost_complete"] = group["cost_unknown_requests"] == 0
    group["cost_micro_usd"] = group["cost_known_subtotal_micro_usd"] if group["cost_complete"] else None
    group["reasoning_complete"] = group["reasoning_unreported_requests"] == 0
    group["reasoning_tokens"] = (
        group["reasoning_tokens_observed_subtotal"] if group["reasoning_complete"] else None
    )
    return group


def _utc(ms):
    if type(ms) is not int:
        return None
    try:
        stamp = time.gmtime(ms // 1000)
        if not 1 <= stamp.tm_year <= 9999:
            return None
        return (
            f"{stamp.tm_year:04d}-{stamp.tm_mon:02d}-{stamp.tm_mday:02d}"
            f"T{stamp.tm_hour:02d}:{stamp.tm_min:02d}:{stamp.tm_sec:02d}Z"
        )
    except (OverflowError, OSError, ValueError):
        return None


def summarize(log, *, attempt_ends=None, max_provider_wait_ms=60_000, ledger=None):
    """Count provider-caused waits, separately from gateway-enforced limits.

    A provider failure is upstream 429/5xx or a reset/remote disconnect after contact
    (provider_transport_failure=true). Gateway-enforced first-byte, idle and total timeouts
    are caller-attributable limits: a request can deliberately remain silent, so they never
    become evidence for an infrastructure retry.
    All first-byte, idle and total deadlines are gateway_timeout.
    Its wait begins at response_end_utc_ms and ends at the earliest subsequent permit-time request
    start (the retry), bounded by the explicit attempt end and by response end + cap. The cap
    is Retry-After bounded by max_provider_wait_ms (default 60 s), or that maximum when absent.
    A failure that no later request follows counts zero: idle time is the caller's, not a wait.
    A 429 for a request above the model's declared input limit (input_over_declared_limit)
    counts zero too and is reported as upstream_429_oversized.
    Overlapping intervals count once. Unsampled request_start events preserve
    boundaries even before completion; gateway limits never enter throttle_ms.

    Without an attempt end or a later start, the terminal wait is zero and flagged.
    Legacy rows use start + latency for response end and flag uncertain starts.
    Gateway 429/deadline intervals retain their separate start-to-next-row/end rule.
    With ledger (TokenRegistry, ledger dict or path), compare logged cost with
    durable spend per attempt, including attempts missing entirely from logs;
    cost_matches_ledger/cost_mismatch are null without a ledger or for unpriced
    attempts. A request_start without a completion flags rows_incomplete.

    "configurations" splits requests by (model, reasoning/thinking settings,
    reported service tier, pricing id), so a mid-attempt change of model or
    effort stays visible instead of averaging into one total. Cost there is the
    metered estimate (cost_bases says how each request was costed), never an
    invoice. cost_micro_usd / reasoning_tokens there are null unless every request
    in the group reported them; the *_known_subtotal / *_observed_subtotal and
    known/unknown request counts keep the partial evidence. Rows without validated
    settings count as unattributed_requests. The attempt-level cost_micro_usd keeps
    its older rule (sum of priced rows) and does not flag mixed known/unknown rows.
    """
    if type(max_provider_wait_ms) is not int or max_provider_wait_ms <= 0:
        raise ValueError("max_provider_wait_ms must be a positive integer")
    incomplete = False
    if isinstance(log, (str, Path)):
        path = Path(log)
        backup = Path(str(path) + ".1")
        archives = sorted(path.parent.glob(path.name + ".archive.*")) + sorted(
            path.parent.glob(path.name + ".1.archive.*")
        )
        # A backup next to the live file is one rotation: both are read below and nothing is
        # lost. The writer leaves requests.incomplete when it replaces a backup or drops a row.
        incomplete = bool(archives) or (path.parent / "requests.incomplete").exists()
        paths = [*archives, backup, path]
        if path.name == "requests.jsonl":
            paths.append(path.parent / "requests-suppressed.jsonl")
        rows = []
        for source in paths:
            if source.exists():
                with source.open(encoding="utf-8") as stream:
                    for line in stream:
                        if line.strip():
                            try:
                                rows.append(json.loads(line))
                            except ValueError:
                                incomplete = True
    else:
        rows = list(log)
    # Snapshot/append handover is idempotent, including after restart.
    runs = {}
    ordinary = []
    for row in rows:
        identity = row.get("suppression_id")
        if identity:
            if identity not in runs or row["suppressed_count"] > runs[identity]["suppressed_count"]:
                runs[identity] = row
        else:
            ordinary.append(row)
    groups = defaultdict(list)
    for row in [*ordinary, *runs.values()]:
        if row.get("attempt") is not None:
            groups[row["attempt"]].append(row)
    spends = defaultdict(int)
    if ledger is not None:
        if isinstance(ledger, (str, Path)):
            with Path(ledger).open(encoding="utf-8") as stream:
                ledger = json.load(stream)
        elif not isinstance(ledger, dict):
            # Read durable state, not the registry's possibly stale in-memory attempts.
            with ledger.lock, ledger._locked():
                ledger = ledger._read()
        for item in ledger["tokens"].values():
            spends[item["attempt_id"]] += item["spent"]
            groups[item["attempt_id"]]  # Include a kill before the first logged row.
    result = {}
    for attempt, entries in sorted(groups.items()):
        entries.sort(key=lambda item: item["start_utc_ms"])
        # A completed row and its start event share a request_id. New denied
        # requests have an explicit null permit start and cannot end a wait.
        starts = {}
        for row in entries:
            start = row.get("request_start_utc_ms", row["start_utc_ms"])
            if start is not None and row.get("event") != "denials_suppressed":
                starts[row.get("request_id") or ("legacy", id(row))] = start
        boundaries = sorted((start, str(identity)) for identity, start in starts.items())
        start_times = [start for start, _ in boundaries]
        started_ids = {row["request_id"] for row in entries if row.get("event") == "request_start"}
        entries = [row for row in entries if row.get("event") != "request_start"]
        completed_ids = {row.get("request_id") for row in entries if row.get("event") != "denials_suppressed"}
        totals = {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cost_micro_usd": None,
            "ledger_spend_micro_usd": spends.get(attempt) if ledger is not None else None,
            "cost_matches_ledger": None,
            "cost_mismatch": None,
            "throttle_ms": 0,
            "throttle_incomplete": False,
            "gateway_limit_ms": 0,
            "gateway_limit_incomplete": False,
            "rows_incomplete": incomplete or bool(started_ids - completed_ids),
            "suppressed_denials": 0,
            "denied": 0,
            # Per reason, over the live file, its backup and the suppression snapshot alike.
            "denied_by_reason": {},
            "gateway_429": 0,
            "upstream_429": 0,
            "upstream_429_oversized": 0,
            "upstream_5xx": 0,
            "budget_overshoot_micro_usd": 0,
            "first_request_utc": _utc(min((r["start_utc_ms"] for r in entries), default=None)),
            "last_request_utc": _utc(
                max((r.get("last_start_utc_ms", r["start_utc_ms"]) for r in entries), default=None)
            ),
            # Highest attempt debit seen at any settlement. It includes other in-flight
            # reservations, so it is evidence of nothing but itself: actual spend is
            # only ever ledger_spend_micro_usd, when a final ledger was supplied.
            "observed_debit_highwater_micro_usd": None,
            "unattributed_requests": 0,
            "configurations": [],
        }
        configurations = {}
        priced = []
        provider_intervals = []
        for index, row in enumerate(entries):
            suppressed = row.get("suppressed_count", 0)
            count = suppressed if row.get("event") == "denials_suppressed" else 1
            totals["requests"] += count
            totals["suppressed_denials"] += suppressed
            for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
                totals[key] += row.get(key) or 0
            reason = row.get("denied_reason")
            totals["denied"] += count * int(reason is not None)
            if reason is not None:
                reason = _text(reason, _SOURCE)
                totals["denied_by_reason"][reason] = totals["denied_by_reason"].get(reason, 0) + count
            gateway_429 = row.get("status") == 429 and row.get("upstream_status") is None
            gateway_timeout = row.get("denied_reason") == "gateway_timeout"
            gateway_limit = gateway_429 or gateway_timeout
            totals["gateway_429"] += count * int(gateway_429)
            totals["upstream_429"] += int(row.get("upstream_status") == 429)
            status = row.get("upstream_status") or 0
            totals["upstream_5xx"] += int(500 <= status < 600)
            totals["budget_overshoot_micro_usd"] = max(
                totals["budget_overshoot_micro_usd"], row.get("budget_overshoot_micro_usd", 0)
            )
            if row.get("cost_micro_usd") is not None:
                priced.append(row["cost_micro_usd"])
            configuration = _configuration(row)
            if configuration is None:
                totals["unattributed_requests"] += count
            else:
                key, identity = configuration
                group = configurations.setdefault(key, _new_group(identity))
                _accumulate(group, row, count)
                debit = row["provenance"].get("ledger_debit_observed_micro_usd")
                if type(debit) is int and debit >= 0:
                    totals["observed_debit_highwater_micro_usd"] = max(
                        totals["observed_debit_highwater_micro_usd"] or 0, debit
                    )
            # A 429 for a request above the model's declared input limit answers the request,
            # not the provider's condition: the caller chose its size.
            oversized = status == 429 and row.get("input_over_declared_limit") is True
            totals["upstream_429_oversized"] += int(oversized)
            provider_throttle = not (gateway_timeout or oversized) and (
                status == 429
                or 500 <= status < 600
                or (
                    row.get("provider_contacted") is True
                    and row.get("provider_transport_failure") is True
                    and row.get("denied_reason") == "upstream_connection"
                )
            )
            if provider_throttle:
                start = row.get("response_end_utc_ms")
                if start is None:
                    start = row["start_utc_ms"] + (row.get("latency_ms") or 0)
                if "request_start_utc_ms" not in row:
                    totals["throttle_incomplete"] = True
                cap = row.get("retry_after_ms")
                cap = min(max_provider_wait_ms, cap) if cap is not None else max_provider_wait_ms
                end = start + max(0, cap)
                retry = None
                next_index = bisect_left(start_times, start)
                # Exclude this failure's own zero-latency start boundary.
                while next_index < len(boundaries):
                    candidate, identity = boundaries[next_index]
                    own_id = str(row.get("request_id") or ("legacy", id(row)))
                    if identity != own_id:
                        retry = candidate
                        break
                    next_index += 1
                ended = attempt_ends is not None and attempt in attempt_ends
                if retry is None:
                    # Nothing was sent after this failure: the time that followed was the
                    # caller's own idle time, not a wait on the provider. Before the attempt
                    # end is known a retry may still come, so the total is flagged.
                    end = start
                    totals["throttle_incomplete"] |= not ended
                else:
                    end = min(end, retry, attempt_ends[attempt]) if ended else min(end, retry)
                provider_intervals.append((start, max(start, end)))
            if gateway_limit:
                if index + 1 < len(entries):
                    end = entries[index + 1]["start_utc_ms"]
                elif attempt_ends and attempt in attempt_ends:
                    end = attempt_ends[attempt]
                else:
                    end = row.get("last_start_utc_ms", row["start_utc_ms"]) + (row.get("latency_ms") or 0)
                    totals["gateway_limit_incomplete"] = True
                totals["gateway_limit_ms"] += max(0, end - row["start_utc_ms"])
        totals["configurations"] = [_finish(configurations[key]) for key in sorted(configurations)]
        previous_end = 0
        for start, end in sorted(provider_intervals):
            totals["throttle_ms"] += max(0, end - max(start, previous_end))
            previous_end = max(previous_end, end)
        totals["cost_micro_usd"] = (
            sum(priced)
            if priced
            else 0
            if all(
                row.get("denied_reason")
                and row.get("upstream_status") is None
                and row.get("request_start_utc_ms") is None
                for row in entries
            )
            else None
        )
        if ledger is not None and totals["cost_micro_usd"] is not None:
            totals["cost_matches_ledger"] = totals["cost_micro_usd"] == spends.get(attempt)
            totals["cost_mismatch"] = not totals["cost_matches_ledger"]
        result[attempt] = totals
    return result
