"""Release-side scenario-set checks: frozen sets, keyed determinism strata and public replay overlap.

A frozen set is the ``SCENARIO-HASHES.sha256`` text written by ``devset.write_dev_set`` (and by the
private hidden-set generator): one ``<scenario id>  <canonical scenario sha256>`` line per scenario,
sorted by id, LF-terminated. Only that canonical form is accepted, so the set hash is simply the
SHA-256 of the file bytes and two parties can compare it without re-normalising anything.

Evaluation against a frozen set rejects duplicates, out-of-set ids, hash mismatches and missing
ids before any controller runs. The public replay gate rejects any replay whose header names an
exam scenario by id or hash, or carries an exam layout/truck schedule under another name.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import re
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyorbench.canon import canonical_hash
from conveyorbench.rng import check_hmac_key

_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
_SHA = re.compile(r"[0-9a-f]{64}")
_EXAM_ID = re.compile(r"S-(hidden-id|hidden-shift|canary)-")
MAX_SET_BYTES = 4 * 2**20
MAX_HEADER_BYTES = 8 * 2**20  # one header line: layout + trucks of a legitimate scenario stay far below
SAMPLE_DOMAIN = b"fb-eval/determinism-sample/0.1\x00"


class ScenarioSetRejected(ValueError):
    """The scenarios handed to the evaluator are not exactly the registered frozen set."""

    def __init__(self, reason: str, scenarios: Iterable[str]) -> None:
        self.reason = reason
        self.scenarios = sorted(set(scenarios))
        super().__init__(f"{reason}: {', '.join(self.scenarios)}")


@dataclass(frozen=True, slots=True)
class FrozenSet:
    entries: Mapping[str, str]  # scenario id -> canonical scenario sha256
    set_sha256: str


def set_text(entries: Mapping[str, str]) -> str:
    """The canonical frozen-set text; ``set_sha256`` is the SHA-256 of its ASCII bytes."""
    return "".join(f"{sid}  {entries[sid]}\n" for sid in sorted(entries))


def set_sha256(entries: Mapping[str, str]) -> str:
    return hashlib.sha256(set_text(entries).encode("ascii")).hexdigest()


def parse_frozen_set(data: bytes) -> FrozenSet:
    if not data or len(data) > MAX_SET_BYTES:
        raise ValueError("frozen set is empty or too large")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError("frozen set is not ASCII") from error
    if not text.endswith("\n"):
        raise ValueError("frozen set must end with a newline")
    entries: dict[str, str] = {}
    for number, line in enumerate(text[:-1].split("\n"), start=1):
        sid, sep, digest = line.partition("  ")
        if not sep or not _ID.fullmatch(sid) or not _SHA.fullmatch(digest):
            raise ValueError(f"frozen set line {number} is not '<id>  <sha256>'")
        if sid in entries:
            raise ValueError(f"frozen set lists {sid} twice")
        entries[sid] = digest
    if len(set(entries.values())) != len(entries):
        raise ValueError("frozen set lists one scenario hash under two ids")
    if set_text(entries) != text:
        raise ValueError("frozen set is not sorted by scenario id")
    return FrozenSet(entries, hashlib.sha256(data).hexdigest())


def frozen_set_from(entries: Mapping[str, str]) -> FrozenSet:
    """An expected-scenarios mapping (id -> canonical sha256), validated like the file form."""
    return parse_frozen_set(set_text(entries).encode("ascii"))


def load_frozen_set(path: str | Path) -> FrozenSet:
    with open(path, "rb") as stream:
        return parse_frozen_set(stream.read(MAX_SET_BYTES + 1))


def check_against_frozen_set(scenarios: Sequence[tuple[str, str]], frozen: FrozenSet) -> None:
    """``scenarios`` holds (id, canonical sha256) of every loaded scenario, in any order.

    The evaluated set must equal the frozen set exactly: a subset would shrink the denominator,
    an extra scenario would be unregistered, and a changed day under a known id is a silent change.
    """
    ids = [sid for sid, _ in scenarios]
    counts: dict[str, int] = {}
    for sid in ids:
        counts[sid] = counts.get(sid, 0) + 1
    checks = (
        ("duplicate_scenario", [sid for sid, n in counts.items() if n > 1]),
        ("out_of_set", [sid for sid in counts if sid not in frozen.entries]),
        ("hash_mismatch", [sid for sid, digest in scenarios if frozen.entries.get(sid, digest) != digest]),
        ("missing_from_evaluation", [sid for sid in frozen.entries if sid not in counts]),
    )
    for reason, bad in checks:
        if bad:
            raise ScenarioSetRejected(reason, bad)


# -- determinism strata --------------------------------------------------------------------------


class _Sampled(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def stratum(self) -> tuple[str, str]: ...

    @property
    def sha256(self) -> str: ...


def keyed_rank(key: bytes, scenario_sha256: str) -> bytes:
    """Within-stratum order: HMAC of the release secret, domain-separated from the controller seed."""
    # A key over 64 bytes would be replaced by its SHA-256, the published commitment (conveyorbench.rng).
    key = check_hmac_key(key, what="release secret")
    return hmac.new(key, SAMPLE_DOMAIN + bytes.fromhex(scenario_sha256), hashlib.sha256).digest()


def strata(jobs: Iterable[_Sampled]) -> dict[tuple[str, str], list[str]]:
    groups: dict[tuple[str, str], list[str]] = {}
    for job in jobs:
        groups.setdefault(job.stratum, []).append(job.id)
    return {name: sorted(ids) for name, ids in sorted(groups.items())}


def stratified_order(jobs: Sequence[_Sampled], key: bytes | None) -> list[list[_Sampled]]:
    """Strata sorted by (split, family); members by keyed rank, or by id when no key is given."""
    groups: dict[tuple[str, str], list[_Sampled]] = {}
    for job in jobs:
        groups.setdefault(job.stratum, []).append(job)
    order = (lambda j: (keyed_rank(key, j.sha256), j.id)) if key is not None else (lambda j: j.id)
    return [sorted(groups[name], key=order) for name in sorted(groups)]


# -- public replay overlap gate ------------------------------------------------------------------


def retired_replay_hashes(path: str | Path) -> frozenset[str]:
    """Exact public retired replay bytes; exempts names only, never active exam overlap."""
    path = Path(path)
    if not path.exists():
        return frozenset()
    result = set()
    for line in path.read_text(encoding="ascii").splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or not name or not _SHA.fullmatch(digest):
            raise ValueError("invalid retired replay hash registry")
        result.add(digest)
    return frozenset(result)


def layout_digest(layout: object, destinations: object, trucks: object) -> str:
    """Identifies a day's static plant and truck plan independent of its id and arrivals."""
    return canonical_hash({"destinations": destinations, "layout": layout, "trucks": trucks})


@dataclass(frozen=True, slots=True)
class ExamIdentity:
    ids: frozenset[str]
    sha256s: frozenset[str]
    layouts: frozenset[str]


def exam_identity(frozen: FrozenSet | None = None, scenarios: Iterable[Mapping] = ()) -> ExamIdentity:
    """Everything a public replay must not match. ``scenarios`` adds layout digests (private side)."""
    ids = set(frozen.entries) if frozen else set()
    sha256s = set(frozen.entries.values()) if frozen else set()
    layouts = set()
    for raw in scenarios:
        ids.add(raw["id"])
        sha256s.add(canonical_hash(raw))
        layouts.add(layout_digest(raw["layout"], raw["destinations"], raw["trucks"]))
    return ExamIdentity(frozenset(ids), frozenset(sha256s), frozenset(layouts))


def read_replay_header(path: str | Path) -> dict:
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as stream:
        line = stream.readline(MAX_HEADER_BYTES + 1)
    if len(line) > MAX_HEADER_BYTES or not line.endswith(b"\n"):
        raise ValueError("replay header line is missing, unterminated or too large")
    header = json.loads(line)
    if not isinstance(header, dict) or header.get("type") != "header":
        raise ValueError("first replay record is not a header")
    return header


def public_replay_overlaps(
    paths: Iterable[str | Path], exam: ExamIdentity, *, retired_replay_hashes: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    """Map each offending replay path to its reasons; an unreadable header fails closed."""
    findings: dict[str, list[str]] = {}
    for path in sorted(str(p) for p in paths):
        try:
            header = read_replay_header(path)
        except (OSError, EOFError, ValueError, zlib.error) as error:
            findings[path] = [f"unreadable_header: {type(error).__name__}"]
            continue
        reasons = []
        sid, digest = header.get("scenario_id"), header.get("scenario_sha256")
        if not isinstance(sid, str) or not isinstance(digest, str):
            reasons.append("header_without_scenario_identity")
        else:
            if _EXAM_ID.match(sid):
                with open(path, "rb") as stream:
                    replay_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                if replay_hash not in retired_replay_hashes:
                    reasons.append("exam_split_id")
            if sid in exam.ids:
                reasons.append("exam_scenario_id")
            if digest in exam.sha256s:
                reasons.append("exam_scenario_sha256")
        if exam.layouts:
            try:
                plan = layout_digest(header["layout"], header["destinations"], header["trucks"])
            except (KeyError, TypeError, ValueError):
                reasons.append("header_without_layout")
            else:
                if plan in exam.layouts:
                    reasons.append("exam_layout_and_trucks")
        if reasons:
            findings[path] = reasons
    return findings


def public_scenario_overlaps(paths: Iterable[str | Path], exam: ExamIdentity) -> dict[str, list[str]]:
    """Check public practice/retired scenario content as well as displayed replays."""
    findings = {}
    for path in sorted(str(p) for p in paths):
        try:
            with open(path, "rb") as stream:
                data = stream.read(MAX_HEADER_BYTES + 1)
            if len(data) > MAX_HEADER_BYTES:
                raise ValueError("scenario too large")
            raw = json.loads(data)
            digest = canonical_hash(raw)
            layout = layout_digest(raw["layout"], raw["destinations"], raw["trucks"])
            sid = raw["id"]
            reasons = []
            if sid in exam.ids:
                reasons.append("exam_scenario_id")
            if digest in exam.sha256s:
                reasons.append("exam_scenario_sha256")
            if layout in exam.layouts:
                reasons.append("exam_layout_and_trucks")
        except (OSError, ValueError, KeyError, TypeError):
            reasons = ["unreadable_public_scenario"]
        if reasons:
            findings[path] = reasons
    return findings
