"""Top-level deterministic scenario generator."""

from __future__ import annotations

import base64
import re
from typing import Any

from conveyorbench.canon import canonical_json
from conveyorbench.rng import MAX_KEY_BYTES, KeyedRng, check_hmac_key

from .demand import build_arrivals, build_trucks
from .disruptions import build_disruptions
from .layout_gen import build_layout
from .lint import lint
from .params import default_params

HORIZON = 3600
GENERATOR_VERSION = "conveyorbench.scenarios/0.6"
# Versions whose NOMINAL days may book a truck beyond its bins; kept so old days can be reconstructed.
UNCAPPED_BOOKING_VERSIONS = frozenset({*(f"factorybench.scenarios/0.{n}" for n in range(1, 5)), "conveyorbench.scenarios/0.5"})

# The public practice key. Everyone has it, so a day generated with it is public by construction.
# devset.py re-exports it as DEV_KEY; the bytes define the 24 practice days and must never change.
PUBLIC_PRACTICE_KEY = b"factorybench-public-dev-key-2026.1"
HIDDEN_SPLITS = frozenset({"hidden-id", "hidden-shift"})
MIN_HIDDEN_KEY_BYTES = 32


def check_key_for_split(key: bytes, split: str, *, public_practice: bool = False) -> None:
    """Refuse a key that would make an exam split anyone can regenerate.

    - The public practice key generates the `dev` split only. The one exception is stated by the
      caller: `public_practice=True` with split `hidden-shift` makes a PUBLIC practice day drawn from
      the shift column (`cb gen --split hidden-shift`, task/TASK.md section 5). Such a day carries the
      public key id in its provenance and is never an exam day. `hidden-id` has no such use (its
      ranges are the dev ranges), so there it is always refused.
    - A hidden split needs a key of at least 32 bytes.
    - No key may exceed 64 bytes (conveyorbench.rng.MAX_KEY_BYTES explains why).
    """
    key = check_hmac_key(key, what="key")
    # HMAC pads a short key with zero bytes, so the practice key followed by zero bytes is the same key.
    is_public = key.ljust(MAX_KEY_BYTES, b"\x00") == PUBLIC_PRACTICE_KEY.ljust(MAX_KEY_BYTES, b"\x00")
    if public_practice and not (is_public and split == "hidden-shift"):
        raise ValueError("public_practice is only for the public practice key on the hidden-shift split")
    if split in HIDDEN_SPLITS and not public_practice:
        if is_public:
            raise ValueError(
                f"the public practice key must not generate the {split} split: "
                "anyone could regenerate those days"
            )
        if len(key) < MIN_HIDDEN_KEY_BYTES:
            raise ValueError(f"a key for the {split} split must be at least {MIN_HIDDEN_KEY_BYTES} bytes")
    elif split not in HIDDEN_SPLITS and split != "dev" and is_public:
        raise ValueError(f"the public practice key must not generate the {split} split")


def _event_key(event: dict[str, Any]) -> tuple[int, int, str, str, int]:
    kind = event["kind"]
    if kind.endswith("_END"):
        group = 0
    elif kind.endswith("_START"):
        group = 1
    elif kind == "TRUCK_UPDATE":
        group = 2
    elif kind == "ANNOUNCE_MAINTENANCE":
        group = 3
    else:
        group = 4
    if kind == "ARRIVAL":
        return event["t"], group, "", "", int(event["item"])
    target = str(event.get("node", event.get("seg", event.get("chute", event.get("dest", "")))))
    return event["t"], group, target, str(event.get("event", "")), 0


def _max_concurrent(events: list[dict[str, Any]]) -> int:
    deltas: list[tuple[int, int]] = []
    for event in events:
        kind = event["kind"]
        if kind in {"DIVERTER_STUCK_START", "SEGMENT_FAULT_START", "CHUTE_BLOCK_START", "LOCKOUT_START"}:
            deltas.append((event["t"], 1))
        elif kind in {"DIVERTER_STUCK_END", "SEGMENT_FAULT_END", "CHUTE_BLOCK_END", "LOCKOUT_END"}:
            deltas.append((event["t"], -1))
    current = maximum = 0
    for _, delta in sorted(deltas, key=lambda pair: (pair[0], pair[1])):
        current += delta
        maximum = max(maximum, current)
    return maximum


def _generate_once(
    family: str,
    *,
    key: bytes,
    key_id: str,
    index: int,
    split: str = "dev",
    params: dict[str, int] | None = None,
    attempt: int = 0,
    public_practice: bool = False,
) -> dict[str, Any]:
    """Generate one fully materialized, schema-shaped SortHub scenario."""

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", key_id):
        raise ValueError("key_id must match [A-Za-z][A-Za-z0-9_-]{0,31}")
    if not key:
        raise ValueError("key must not be empty")
    check_key_for_split(key, split, public_practice=public_practice)
    family = family.upper()
    if index < 0:
        raise ValueError("index must be non-negative")
    ranges = default_params(family, split)
    overrides = dict(params or {})
    unknown = sorted(overrides.keys() - ranges.keys())
    if unknown:
        raise ValueError(f"unknown parameters: {', '.join(unknown)}")
    # Keep the random stream namespace stable across generator corrections (0.2 to 0.5).
    # The generator identity and complete content hash identify the changed set.
    root = KeyedRng(key, f"factorybench/0.1/{split}/{family}/{index}")
    if attempt:
        root = root.fork(f"retry-{attempt}")
    param_rng = root.fork("params")
    intensity_rng = root.fork("disrupt-intensity")
    resolved: dict[str, Any] = {}
    for name, bounds in ranges.items():
        value = overrides.get(name, param_rng.randint(*bounds))
        if family == "DISRUPT" and name not in overrides:
            if name == "faults":
                choices = list(range(bounds[0], bounds[1] + 1))
                value = choices[intensity_rng.weighted_index([n * n for n in choices])]
            elif name == "maintenance":
                value = intensity_rng.weighted_index([1, 3, 6])
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"parameter {name} must be an integer")
        if not bounds[0] <= value <= bounds[1]:
            raise ValueError(f"parameter {name}={value} outside {bounds}")
        resolved[name] = value

    resolved["generation_attempt"] = attempt
    built = build_layout(root.fork("layout"), resolved)
    layout = built["layout"]
    destinations = built["destinations"]
    period_range = (max(600, resolved["truck_period"] - 100), min(1200, resolved["truck_period"] + 100))
    trucks, _periods = build_trucks(root.fork("trucks"), destinations, period_range, HORIZON)
    arrivals, forecast = build_arrivals(
        root.fork("demand"),
        family=family,
        horizon=HORIZON,
        layout=layout,
        destinations=destinations,
        trucks=trucks,
        params=resolved,
        cap_nominal=GENERATOR_VERSION not in UNCAPPED_BOOKING_VERSIONS,
    )
    disruptions = build_disruptions(
        root.fork("disruptions"),
        arrivals=arrivals,
        family=family,
        horizon=HORIZON,
        layout=layout,
        destinations=destinations,
        trucks=trucks,
        params=resolved,
    )
    events = sorted(arrivals + disruptions, key=_event_key)
    base_load = sum(forecast["base_rate_per_dock_per_1000_ticks"].values())
    load_factor = max(
        [base_load]
        + [
            sum(rate * w[2] // 1000 for rate in forecast["base_rate_per_dock_per_1000_ticks"].values())
            for w in resolved.get("surge_windows", [])
        ]
    )
    concurrent = _max_concurrent(events)
    tier = (
        "T1"
        if load_factor < 600 and concurrent == 0
        else ("T3" if load_factor > 700 or concurrent >= 3 else "T2")
    )
    scenario = {
        "format": "fb-scenario/0.1",
        "id": f"S-{split}-{family.lower()}-{index:03d}",
        "task": "sorthub",
        "rules_version": "0.1.0",
        "provenance": {
            "generator": GENERATOR_VERSION,
            "family": family,
            "split": split,
            "tier": tier,
            "key_id": key_id,
            "index": index,
            "params": resolved,
        },
        "horizon": HORIZON,
        "layout": layout,
        "destinations": destinations,
        "trucks": trucks,
        "objectives": {
            "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
            "missort_max_per_mille": 5,
            "refused_max_per_mille": 10,
            "s1_max": 0,
        },
        "forecast": forecast,
        "events": events,
    }
    material = canonical_json(scenario)
    tokens = [key]
    for encoded in (base64.b64encode(key), base64.urlsafe_b64encode(key), base64.b32encode(key)):
        tokens.extend((encoded, encoded.rstrip(b"=")))
    try:
        tokens.append(canonical_json(key.decode("utf-8"))[1:-1])
    except UnicodeDecodeError:
        pass
    if key.hex().encode() in material.lower() or any(token in material for token in tokens):
        raise ValueError("key material found in canonical scenario bytes")
    problems = lint(scenario)
    if problems:
        raise ValueError("generated invalid scenario: " + "; ".join(problems))
    return scenario


def generate(
    family: str,
    *,
    key: bytes,
    key_id: str,
    index: int,
    split: str = "dev",
    params: dict[str, int] | None = None,
    public_practice: bool = False,
) -> dict[str, Any]:
    """Generate a draw passing necessary bounds and family design guards.

    Rejected candidates use independent keyed streams; the accepted candidate's
    zero-based generation_attempt records the rejection count. This does not
    replace the release's reference-controller feasibility filter.

    The key is checked against the split first (check_key_for_split): the public
    practice key generates `dev` only, unless `public_practice=True` declares a
    public shift-column practice day; hidden splits need a key of 32 to 64 bytes.
    """
    check_key_for_split(key, split, public_practice=public_practice)
    for attempt in range(64):
        try:
            return _generate_once(
                family,
                key=key,
                key_id=key_id,
                index=index,
                split=split,
                params=params,
                attempt=attempt,
                public_practice=public_practice,
            )
        except ValueError as error:
            prefix = "generated invalid scenario: "
            if not str(error).startswith(prefix) or not all(
                problem.startswith(("feasibility:", "generated SURGE "))
                for problem in str(error)[len(prefix) :].split("; ")
            ):
                raise
    raise ValueError("no candidate passes feasibility bounds/design guards after 64 deterministic attempts")
