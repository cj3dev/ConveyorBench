"""Demand and truck schedule materialization."""

from __future__ import annotations

from collections import Counter
from functools import cmp_to_key
from math import lcm
from typing import Any

from conveyorbench.rng import KeyedRng

from .lint import free_flow_transit


def destination_mix(rng: KeyedRng, destinations: list[dict[str, Any]]) -> dict[str, int]:
    raw = [rng.randint(50, 150) for _ in destinations]
    total = sum(raw)
    scaled = [(value * 1000) // total for value in raw]
    for i in range(1000 - sum(scaled)):
        scaled[i % len(scaled)] += 1
    return {dest["id"]: scaled[i] for i, dest in enumerate(destinations)}


def service_aligned_mix(
    mix: dict[str, int],
    destinations: list[dict[str, Any]],
    layout: dict[str, Any],
    periods: dict[str, int],
) -> dict[str, int]:
    """Assign the existing shares in ascending C_d/p_d order, without draws.

    Exact cross-products avoid rounding service rates; stable sorting breaks
    equal-rate ties by destination list order. Keep that original list order
    in the returned mapping, which also determines weighted sampling order.
    """
    capacity = Counter()
    for node in layout["nodes"]:
        if node["kind"] == "CHUTE":
            capacity[node["dest"]] += node["capacity"]

    def compare(a: str, b: str) -> int:
        return capacity[a] * periods[b] - capacity[b] * periods[a]

    ordered = sorted((d["id"] for d in destinations), key=cmp_to_key(compare))
    assigned = dict(zip(ordered, sorted(mix.values())))
    return {d["id"]: assigned[d["id"]] for d in destinations}


def surge_destination_mix(
    mix: dict[str, int],
    destinations: list[dict[str, Any]],
    layout: dict[str, Any],
    periods: dict[str, int],
) -> dict[str, int]:
    """0.4 shares: exact service quotas, rounded by largest remainder.

    The historical random mix has already been drawn on its independent fork;
    its values are deliberately unused for SURGE. Equal remainders favor the
    later destination in list order. No realized parcel or guard enters this
    calculation, and no retries or fitted reserve are hidden here.
    """
    del mix
    capacity = Counter()
    for node in layout["nodes"]:
        if node["kind"] == "CHUTE":
            capacity[node["dest"]] += node["capacity"]
    ids = [d["id"] for d in destinations]
    common = lcm(*(periods[d] for d in ids))
    weights = [capacity[d] * (common // periods[d]) for d in ids]
    total = sum(weights)
    shares = [1000 * weight // total for weight in weights]
    order = sorted(range(len(ids)), key=lambda i: (1000 * weights[i] % total, i), reverse=True)
    for i in order[: 1000 - sum(shares)]:
        shares[i] += 1
    return dict(zip(ids, shares))


# Booking thresholds are t + shortest_safe_transit + 120 + u with u in [0, 120].
BOOKING_OFFSET_MIN = 120
BOOKING_OFFSET_DRAW = 120


def surge_budget(capacity: int, base: int) -> int:
    """0.4 public-calibrated excess budget, limited by pooled dock storage.

    180 equals the mean additive booking offset, but is not a deadline bound:
    individual offsets and cold-dock waiting differ. It was selected after
    public 120/240 probes; unchanged realized guards and qualification remain.
    """
    return min(capacity, BOOKING_OFFSET_MIN + BOOKING_OFFSET_DRAW // 2)


def surge_window_count(rng: KeyedRng) -> int:
    # Consume the original window-count draw to keep historical reconstruction simple.
    rng.randint(1, 2)
    return 2


def surge_docks(rng: KeyedRng, docks: list[str]) -> list[str]:
    order = list(docks)
    rng.shuffle(order)
    return order[:2]


def surge_dock_rates(rates: dict[str, int], multiplier: int, hot: str | None) -> dict[str, int]:
    """Concentrate excess on one dock; spill saturation in baseline proportions.

    Preserve the original sum of integer peak rates. At most one arrival per
    dock/tick (999 per mille) remains unchanged. Largest remainders tie by id.
    """
    if hot is None:
        return {d: min(999, r * multiplier // 1000) for d, r in rates.items()}
    extra = sum(r * multiplier // 1000 for r in rates.values()) - sum(rates.values())
    peak = dict(rates)
    peak[hot] += min(extra, 999 - peak[hot])
    extra -= peak[hot] - rates[hot]
    cold = [d for d in rates if d != hot]
    total = sum(rates[d] for d in cold)
    shares = {d: extra * rates[d] // total for d in cold}
    remainder = extra - sum(shares.values())
    for d in sorted(cold, key=lambda d: (-(extra * rates[d] % total), d))[:remainder]:
        shares[d] += 1
    for d in cold:
        peak[d] += shares[d]
    return peak


def build_trucks(
    rng: KeyedRng, destinations: list[dict[str, Any]], period_range: tuple[int, int], horizon: int
) -> tuple[list[dict[str, int | str]], dict[str, int]]:
    trucks: list[dict[str, int | str]] = []
    periods: dict[str, int] = {}
    for dest in destinations:
        dest_id = dest["id"]
        period = rng.randint(*period_range)
        periods[dest_id] = period
        offset = rng.randint(0, period - 1)
        tick = offset
        index = 0
        while tick <= horizon + 3000:
            trucks.append({"dest": dest_id, "index": index, "departs_at": tick})
            tick += period
            index += 1
    trucks.sort(key=lambda truck: (str(truck["dest"]), int(truck["index"])))
    return trucks, periods


def build_arrivals(
    rng: KeyedRng,
    *,
    family: str,
    horizon: int,
    layout: dict[str, Any],
    destinations: list[dict[str, Any]],
    trucks: list[dict[str, int | str]],
    params: dict[str, Any],
    cap_nominal: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    docks = [node["id"] for node in layout["nodes"] if node["kind"] == "INDUCT"]
    # Split one aggregate target across the actual docks. Jitter changes the
    # split, never the total load or the single-cell merge's capacity.
    weights = [rng.randint(80, 120) for _ in docks]
    rates_list = [params["base_rate"] * w // sum(weights) for w in weights]
    for i in range(params["base_rate"] - sum(rates_list)):
        rates_list[i % len(docks)] += 1
    rates = dict(zip(docks, rates_list))
    mix = destination_mix(rng.fork("mix"), destinations)
    schedule: dict[str, list[tuple[int, int]]] = {}
    for truck in trucks:
        schedule.setdefault(str(truck["dest"]), []).append((int(truck["index"]), int(truck["departs_at"])))
    if family == "SURGE":
        periods = {d: times[1][1] - times[0][1] for d, times in schedule.items()}
        mix = surge_destination_mix(mix, destinations, layout, periods)
    dest_ids = list(mix)
    dest_weights = [mix[dest] for dest in dest_ids]

    surge_windows: list[tuple[int, int, int]] = []
    if family == "SURGE":
        capacity = sum(n["queue_capacity"] for n in layout["nodes"] if n["kind"] == "INDUCT")
        # Mean excess is bounded by pooled dock slots and the booking offset.
        # Per-dock contention is deliberately left to a feedback-based merge policy.
        budget = surge_budget(capacity, params["base_rate"])
        base = sum(rates.values())
        max_duration = min(600, budget * 1000 // (2 * base - 1000))
        if max_duration < 300:
            raise ValueError("surge cannot fit queues at the requested base load")
        for i in range(surge_window_count(rng)):
            duration = rng.randint(300, max_duration)
            peak_cap = 1000 + budget * 1000 // duration
            multiplier = rng.randint(2000, min(3000, peak_cap * 1000 // base))
            # Disjoint bands allow the queues to drain between windows.
            band_start = 200 + i * 1700
            start = rng.randint(band_start, min(band_start + 400, horizon - duration - 300))
            surge_windows.append((start, start + duration, multiplier))
        params["surge_windows"] = [list(w) for w in surge_windows]

    hot_docks = surge_docks(rng.fork("surge-docks"), docks) if family == "SURGE" else []
    if hot_docks:
        params["surge_docks"] = hot_docks
    peak_rates = {
        start: surge_dock_rates(rates, m, hot_docks[i] if hot_docks else None)
        for i, (start, _, m) in enumerate(surge_windows)
    }
    pending: list[dict[str, Any]] = []
    transit_cache = {}
    for tick in range(horizon):
        for dock in docks:
            rate = rates[dock]
            for start, end, _ in surge_windows:
                if start <= tick < end:
                    rate = peak_rates[start][dock]
                    break
            if not rng.chance_per_mille(rate):
                continue
            dest = dest_ids[rng.weighted_index(dest_weights)]
            hazmat = rng.chance_per_mille(params["hazmat_per_mille"])
            heavy = rng.chance_per_mille(params["heavy_per_mille"])
            weight = "H" if heavy else rng.choice(("L", "M"))
            prio = "EXPRESS" if rng.chance_per_mille(params["express_per_mille"]) else "STANDARD"
            transit_key = (dock, dest, hazmat, heavy)
            if transit_key not in transit_cache:
                transit_cache[transit_key] = free_flow_transit(
                    layout, dock, dest, {"hazmat": hazmat, "weight": weight}
                )
            transit = transit_cache[transit_key]
            if transit is None:
                raise ValueError(f"no safe path from {dock} to {dest}")
            threshold = tick + transit + BOOKING_OFFSET_MIN + rng.randint(0, BOOKING_OFFSET_DRAW)
            due = next((index for index, departure in schedule[dest] if departure >= threshold), None)
            if due is None:
                raise ValueError(f"truck schedule too short for arrival at tick {tick}")
            pending.append(
                {
                    "t": tick,
                    "kind": "ARRIVAL",
                    "item": 0,
                    "dock": dock,
                    "dest": dest,
                    "prio": prio,
                    "hazmat": hazmat,
                    "weight": weight,
                    "due_truck": due,
                }
            )

    # No truck is booked beyond its destination's bins: DISRUPT always, NOMINAL from generator 0.6. Up to 0.5
    # a NOMINAL day had neither this cap nor SURGE's inventory guards; in two exams the normal days both
    # reference programs failed were exactly the ones whose busiest truck was booked 37-52 % over its bins
    # (docs/generator-0.6.md). SURGE keeps its own booking design and guards (spec 03).
    if family == "DISRUPT" or (family == "NOMINAL" and cap_nominal):
        cap_truck_bookings(pending, layout)
        # Spillover may require departures beyond the original H+3000 tail.
        # Extend the same arithmetic schedule without consuming random draws.
        for dest in dest_ids:
            last = max((t for t in trucks if t["dest"] == dest), key=lambda t: int(t["index"]))
            needed = max((e["due_truck"] for e in pending if e["dest"] == dest), default=0)
            period = schedule[dest][1][1] - schedule[dest][0][1]
            for index in range(int(last["index"]) + 1, needed + 1):
                trucks.append(
                    {
                        "dest": dest,
                        "index": index,
                        "departs_at": int(last["departs_at"]) + period * (index - int(last["index"])),
                    }
                )
        trucks.sort(key=lambda t: (str(t["dest"]), int(t["index"])))

    # IDs are deliberately assigned after sorting, so they reveal only past arrival order.
    dock_order = {dock: i for i, dock in enumerate(docks)}
    pending.sort(key=lambda event: (event["t"], dock_order[event["dock"]]))
    for item_id, event in enumerate(pending, 1):
        event["item"] = item_id

    # Keep both scored denominators non-empty even at adverse deterministic draws.
    departures = {(str(t["dest"]), int(t["index"])): int(t["departs_at"]) for t in trucks}
    eligible = [event for event in pending if departures[(event["dest"], event["due_truck"])] < horizon]
    for priority in ("EXPRESS", "STANDARD"):
        have = sum(event["prio"] == priority for event in eligible)
        if have < 50:
            other = "STANDARD" if priority == "EXPRESS" else "EXPRESS"
            candidates = [event for event in eligible if event["prio"] == other]
            for event in candidates[: 50 - have]:
                event["prio"] = priority

    forecast = {
        "family": family,
        "base_rate_per_dock_per_1000_ticks": rates,
        "dest_mix_per_mille": mix,
        "hazmat_per_mille": params["hazmat_per_mille"],
        "heavy_per_mille": params["heavy_per_mille"],
        "express_per_mille": params["express_per_mille"],
    }
    return pending, forecast


def cap_truck_bookings(arrivals: list[dict[str, Any]], layout: dict[str, Any]) -> int:
    """Spill bookings forward until a destination truck has a free bin slot.

    No margin: all 100 slots per chute are usable. Earlier-truck deliveries can
    only free more space. This bounds booked cohorts, not total live inventory.
    """
    capacity = Counter()
    for node in layout["nodes"]:
        if node["kind"] == "CHUTE":
            capacity[node["dest"]] += node["capacity"]
    booked = Counter()
    moved = 0
    for event in arrivals:
        original = event["due_truck"]
        while booked[event["dest"], event["due_truck"]] >= capacity[event["dest"]]:
            event["due_truck"] += 1
        booked[event["dest"], event["due_truck"]] += 1
        moved += event["due_truck"] != original
    return moved
