"""Single-process registry; flock coordinates offline mint with the serving process."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

MAX_RESPONSE_IDS = 4096
REQUEST_SETTING_NAMES = frozenset(
    {
        "temperature_milli",
        "top_p_milli",
        "reasoning_effort",
        "thinking_type",
        "thinking_budget_tokens",
        "service_tier_requested",
    }
)
REQUEST_PROFILES = frozenset({"fake-agent", "claude-code", "codex-cli"})


class CorruptLedger(ValueError):
    """Invalid durable state; never silently reset reservations."""


@dataclass
class Attempt:
    attempt_id: str
    upstream: str
    models: list[str]
    spend_cap_micro_usd: int
    expires_at: int
    rate: dict
    max_output_tokens: int = 4096
    request_settings: dict = None
    request_profile: str = None
    blocked: bool = False
    spent: int = 0
    metered_spent: int = 0
    active: int = 0
    credit: float = 0
    last: float = 0
    tombstone: bool = False
    token_digest: str = field(default="", init=False, repr=False)
    response_ids: dict = None  # insertion-ordered set, least recently used first

    def __post_init__(self):
        self.response_ids = {}


@dataclass(eq=False, frozen=True)
class Permit:
    attempt: Attempt
    reserve: int


class TokenRegistry:
    def __init__(self, path, *, clock=time.time, monotonic=time.monotonic):
        self.path = Path(path)
        self.clock = clock
        self.monotonic = monotonic
        self.lock = threading.RLock()
        self.attempts = {}
        self.permits = set()
        self._cache = None
        self._stamp = None
        with self._locked():
            # All writers hold this same lock, so matching temporary files are
            # crash remnants, never an in-progress offline mint or settlement.
            for temporary in self.path.parent.iterdir():
                if re.fullmatch(re.escape(self.path.name) + r"\.[a-z0-9_]{8}\.tmp", temporary.name):
                    temporary.unlink(missing_ok=True)
            if not self.path.exists():
                self._write({"tokens": {}})
            self._read()

    @contextmanager
    def _locked(self):
        # A stable inode coordinates mint and serving across ledger replacement.
        fd = os.open(str(self.path) + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as stream:
            os.fchmod(stream.fileno(), 0o600)
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            yield

    def _signature(self):
        info = self.path.stat(follow_symlinks=False)
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, encoding="utf-8") as stream:
                data = json.load(stream)
            if not isinstance(data, dict) or set(data) != {"tokens"} or not isinstance(data["tokens"], dict):
                raise ValueError
            for digest, item in data["tokens"].items():
                if not isinstance(digest, str) or len(digest) != 64 or not isinstance(item, dict):
                    raise ValueError
                attempt = Attempt(**{k: v for k, v in item.items() if k != "response_ids"})
                if (
                    not isinstance(attempt.attempt_id, str)
                    or not attempt.attempt_id
                    or not isinstance(attempt.upstream, str)
                    or not attempt.upstream
                    or not isinstance(attempt.models, list)
                    or not attempt.models
                    or not all(isinstance(m, str) for m in attempt.models)
                    or any(
                        type(v) is not int or v < 0
                        for v in (
                            attempt.spent,
                            attempt.metered_spent,
                            attempt.spend_cap_micro_usd,
                            attempt.expires_at,
                        )
                    )
                    or attempt.metered_spent > attempt.spent
                    or type(attempt.max_output_tokens) is not int
                    or attempt.max_output_tokens <= 0
                    or not self._valid_request_settings(attempt.request_settings)
                    or attempt.request_profile is not None
                    and attempt.request_profile not in REQUEST_PROFILES
                    or type(attempt.blocked) is not bool
                    or type(attempt.tombstone) is not bool
                    or not isinstance(attempt.rate, dict)
                    or set(attempt.rate) != {"requests_per_minute", "burst", "max_concurrent"}
                    or any(type(v) is not int or v <= 0 for v in attempt.rate.values())
                    or not isinstance(item.get("response_ids", []), list)
                    or any(not isinstance(v, str) or len(v) > 512 for v in item.get("response_ids", []))
                ):
                    raise ValueError
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            raise CorruptLedger("corrupt token ledger") from None
        self._cache, self._stamp = data, self._signature()
        return data

    def _write(self, data):
        fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, sort_keys=True, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self._cache, self._stamp = data, self._signature()

    @contextmanager
    def _file(self):
        with self._locked():
            data = self._read()
            # Expiry frees conversation state, never the identity or final spend.
            # A permit remains active through its settlement's durable write.
            active = {p.attempt.token_digest for p in self.permits}
            for digest, item in data["tokens"].items():
                if item["expires_at"] <= self.clock() and digest not in active:
                    item["tombstone"] = True
                item["response_ids"] = (
                    []
                    if item.get("tombstone")
                    else list(dict.fromkeys(item.get("response_ids", [])))[-MAX_RESPONSE_IDS:]
                )
            for digest, attempt in list(self.attempts.items()):
                if attempt.expires_at <= self.clock() and digest not in active:
                    del self.attempts[digest]
            try:
                yield data
                self._write(data)
            except BaseException:
                self._stamp = None  # A failed mutation must never become the auth cache.
                raise

    def _snapshot(self):
        if self._signature() != self._stamp:
            with self._locked():
                self._read()
        return self._cache

    @staticmethod
    def _valid_request_settings(settings):
        return (
            settings is None
            or isinstance(settings, dict)
            and set(settings) <= REQUEST_SETTING_NAMES
            and all(type(value) in (str, int) for value in settings.values())
        )

    def mint(
        self,
        attempt_id,
        upstream,
        models,
        spend_cap_micro_usd,
        expires_at,
        rate,
        *,
        max_output_tokens=4096,
        request_settings=None,
        request_profile=None,
    ):
        if (
            not isinstance(attempt_id, str)
            or not attempt_id
            or len(attempt_id) > 128
            or not isinstance(upstream, str)
            or not upstream
            or not models
            or not all(isinstance(m, str) and m for m in models)
        ):
            raise ValueError("invalid attempt/upstream/models")
        if type(spend_cap_micro_usd) is not int or spend_cap_micro_usd < 0:
            raise ValueError("spend cap must be a nonnegative integer")
        if type(expires_at) is not int or expires_at <= self.clock():
            raise ValueError("expiry must be a future UTC epoch second")
        limits = {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2, **rate}
        if set(limits) != {"requests_per_minute", "burst", "max_concurrent"} or any(
            type(v) is not int or v <= 0 for v in limits.values()
        ):
            raise ValueError("invalid rate limits")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be a positive integer")
        if not self._valid_request_settings(request_settings):
            raise ValueError("invalid request settings")
        if request_profile is not None and request_profile not in REQUEST_PROFILES:
            raise ValueError("invalid request profile")
        if request_profile is not None and request_settings is None:
            raise ValueError("a request profile needs sealed request settings")
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.lock, self._file() as data:
            if any(item["attempt_id"] == attempt_id for item in data["tokens"].values()) or any(
                p.attempt.attempt_id == attempt_id for p in self.permits
            ):
                raise ValueError("attempt id already registered; use a new attempt id")
            data["tokens"][digest] = {
                "attempt_id": attempt_id,
                "upstream": upstream,
                "models": sorted(set(models)),
                "spend_cap_micro_usd": spend_cap_micro_usd,
                "expires_at": expires_at,
                "rate": limits,
                "max_output_tokens": max_output_tokens,
                "request_settings": None if request_settings is None else dict(request_settings),
                "request_profile": request_profile,
                "spent": 0,
                "metered_spent": 0,
                "response_ids": [],
            }
        return token

    def revoke(self, attempt_id):
        """Tombstone every token of an attempt. Identity and final spend are kept; only new
        authentication is refused (an in-flight request still settles)."""
        found = False
        with self.lock, self._file() as data:
            for item in data["tokens"].values():
                if item["attempt_id"] == attempt_id:
                    item["tombstone"], found = True, True
            for attempt in self.attempts.values():
                if attempt.attempt_id == attempt_id:
                    attempt.tombstone = True
        return found

    def authenticate(self, token):
        if not isinstance(token, str) or len(token) > 512:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.lock:
            item = self._snapshot()["tokens"].get(digest)
            if item is None or item.get("tombstone") or self.clock() >= item["expires_at"]:
                return None
            if digest not in self.attempts:
                fields = {k: v for k, v in item.items() if k != "response_ids"}
                attempt = Attempt(**fields)
                attempt.token_digest = digest
                attempt.credit = attempt.rate["burst"]
                attempt.last = self.monotonic()
                attempt.response_ids.update(dict.fromkeys(item.get("response_ids", [])[-MAX_RESPONSE_IDS:]))
                self.attempts[digest] = attempt
            return self.attempts[digest]

    def take_rate(self, attempt):
        """Consume one authenticated request credit, including later policy denials."""
        with self.lock:
            if self.clock() >= attempt.expires_at:
                return "expired_token"
            now = self.monotonic()
            attempt.credit = min(
                attempt.rate["burst"],
                attempt.credit + max(0, now - attempt.last) * attempt.rate["requests_per_minute"] / 60,
            )
            attempt.last = now
            if attempt.credit < 1:
                return "rate_exceeded"
            attempt.credit -= 1
            return None

    def acquire(self, attempt, *, reserve=0, rate_checked=False, response_ids=()):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("reserve must be a nonnegative integer")
        with self.lock:
            if self.clock() >= attempt.expires_at:
                return "expired_token"
            if attempt.blocked:
                return "upstream_accounting_blocked"
            if attempt.spent >= attempt.spend_cap_micro_usd:
                return "budget_exhausted"
            if attempt.active >= attempt.rate["max_concurrent"]:
                return "concurrency_exceeded"
            if not rate_checked:
                denial = self.take_rate(attempt)
                if denial:
                    return denial
            # Persist the full debit before granting permission to contact upstream.
            # An interrupted worker/restart retains it as a pessimistic final charge.
            ids = self._recent_ids(attempt, response_ids)
            self._persist(attempt, spent=attempt.spent + reserve, response_ids=ids)
            attempt.spent += reserve
            attempt.response_ids = ids
            attempt.active += 1
            permit = Permit(attempt, reserve)
            self.permits.add(permit)
            return permit

    @staticmethod
    def _recent_ids(attempt, response_ids):
        ids = dict(attempt.response_ids)
        for response_id in sorted(set(response_ids)):
            ids.pop(response_id, None)
            ids[response_id] = None
        return dict.fromkeys(list(ids)[-MAX_RESPONSE_IDS:])

    def _persist(
        self,
        attempt,
        *,
        spent=None,
        metered_spent=None,
        response_ids=None,
        blocked=None,
        settling=False,
    ):
        with self._file() as data:
            item = data["tokens"].get(attempt.token_digest)
            if item is None:
                if not settling:
                    raise CorruptLedger("unknown token identity")
                # An operator removed the entry while this request was in flight.
                # Restore accounting under its original identity, still revoked.
                item = {
                    name: getattr(attempt, name)
                    for name in (
                        "attempt_id",
                        "upstream",
                        "models",
                        "spend_cap_micro_usd",
                        "expires_at",
                        "rate",
                        "max_output_tokens",
                        "request_settings",
                        "request_profile",
                    )
                }
                item["tombstone"] = True
                data["tokens"][attempt.token_digest] = item
            if settling and attempt.active == 1 and self.clock() >= attempt.expires_at:
                item["tombstone"] = True
            item["spent"] = attempt.spent if spent is None else spent
            item["metered_spent"] = (
                attempt.metered_spent if metered_spent is None else metered_spent
            )
            item["blocked"] = attempt.blocked if blocked is None else blocked
            item["response_ids"] = (
                []
                if item.get("tombstone")
                else list(attempt.response_ids if response_ids is None else response_ids)
            )

    def release(self, permit, *, cost=None, metered=False, response_ids=(), blocked=False):
        if cost is not None and (type(cost) is not int or cost < 0):
            raise ValueError("cost must be a nonnegative integer")
        if type(metered) is not bool:
            raise ValueError("metered must be boolean")
        with self.lock:
            if permit not in self.permits:
                return False
            attempt = permit.attempt
            spent = attempt.spent + (permit.reserve if cost is None else cost) - permit.reserve
            metered_spent = attempt.metered_spent + (cost or 0) if metered else attempt.metered_spent
            ids = self._recent_ids(attempt, response_ids)
            # On persistence failure retain the debit; the permit is still released once.
            try:
                self._persist(
                    attempt,
                    spent=spent,
                    metered_spent=metered_spent,
                    response_ids=ids,
                    blocked=attempt.blocked or blocked,
                    settling=True,
                )
            finally:
                self.permits.remove(permit)
                attempt.active = max(0, attempt.active - 1)
            attempt.spent = spent
            attempt.metered_spent = metered_spent
            attempt.response_ids = ids
            attempt.blocked |= blocked
            return True

    def known_responses(self, attempt):
        with self.lock:
            return set(attempt.response_ids)
