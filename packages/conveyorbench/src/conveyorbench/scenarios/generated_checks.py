"""Published draw contracts for generated scenarios, independent of the engine."""

from __future__ import annotations

from fractions import Fraction
from itertools import combinations, pairwise
from typing import Any

from .params import default_params

# 0.4 introduced the SURGE proportional destination mix and surge budget; 0.5 keeps both and only
# renumbers maintenance ids (docs/generator-0.5.md). Older scenarios keep the contract of their version.
_PROPORTIONAL_MIX = frozenset({"factorybench.scenarios/0.4", "conveyorbench.scenarios/0.5", "conveyorbench.scenarios/0.6"})
# 0.6 caps NOMINAL bookings at bin capacity as DISRUPT always did (docs/generator-0.6.md).
_CAPPED_NOMINAL_BOOKINGS = frozenset({"conveyorbench.scenarios/0.6"})
_LOAD_RANK_MAINTENANCE_IDS = frozenset(f"factorybench.scenarios/0.{n}" for n in range(1, 5))  # the old name: these ids are in published days


def _service_mix_ordered(
    destinations: list[dict[str, Any]], mix: dict[str, int], capacity: dict[str, int], periods: dict[str, int]
) -> bool:
    """Check each pair independently, including list-order ties, with integers."""
    for first, second in combinations(destinations, 2):
        a, b = first["id"], second["id"]
        comparison = capacity[a] * periods[b] - capacity[b] * periods[a]
        if (comparison <= 0 and mix[a] > mix[b]) or (comparison > 0 and mix[a] < mix[b]):
            return False
    return True


def _proportional_mix_matches(destinations, mix, capacity, periods) -> bool:
    """Restate quotas with exact fractions, independently of the LCM builder."""
    ids = [d["id"] for d in destinations]
    service = [Fraction(capacity[d], periods[d]) for d in ids]
    total = sum(service)
    quotas = [1000 * value / total for value in service]
    shares = [quota.numerator // quota.denominator for quota in quotas]
    order = sorted(range(len(ids)), key=lambda i: (quotas[i] - shares[i], i), reverse=True)
    for i in order[: 1000 - sum(shares)]:
        shares[i] += 1
    return mix == dict(zip(ids, shares))


def generated_errors(scenario: dict[str, Any]) -> list[str]:
    provenance = scenario.get("provenance", {})
    # Hand-written fixtures use either no generator or this explicit sentinel.
    if "generator" not in provenance or (
        provenance.get("generator") == "golden" and provenance.get("split") == "golden"
    ):
        return []
    version = provenance.get("generator")
    if version not in {*(f"factorybench.scenarios/0.{n}" for n in range(1, 5)), "conveyorbench.scenarios/0.5", "conveyorbench.scenarios/0.6"}:
        return ["generated provenance has unsupported generator version"]
    errors: list[str] = []
    family, split = provenance.get("family"), provenance.get("split")
    try:
        ranges = default_params(family, split)
    except (ValueError, AttributeError):
        return ["generated provenance has unknown family or split"]
    params = provenance.get("params", {})
    allowed = set(ranges) | {"generation_attempt"}
    if family == "SURGE":
        allowed.update({"surge_windows", "surge_docks"})
    for name in sorted(params.keys() - allowed):
        errors.append(f"generated unexpected parameter {name}")
    attempt = params.get("generation_attempt")
    if type(attempt) is not int or not 0 <= attempt < 64:
        errors.append("generated generation_attempt must be an integer in [0, 63]")
    for name, (lo, hi) in ranges.items():
        value = params.get(name)
        if type(value) is not int or not lo <= value <= hi:
            errors.append(f"generated parameter {name} outside [{lo}, {hi}]")
    # Avoid arithmetic on malformed provenance while retaining all range errors.
    if errors:
        return errors
    index = provenance.get("index")
    if type(index) is not int or index < 0 or scenario["id"] != f"S-{split}-{family.lower()}-{index:03d}":
        errors.append("generated provenance index disagrees with scenario id")
    if scenario["horizon"] != 3600:
        errors.append("generated horizon must be 3600")
    if scenario["objectives"] != {
        "on_time_min_per_mille": {"EXPRESS": 980, "STANDARD": 950},
        "missort_max_per_mille": 5,
        "refused_max_per_mille": 10,
        "s1_max": 0,
    }:
        errors.append("generated objectives must equal spec 05 section 3.1")
    layout, events = scenario["layout"], scenario["events"]
    nodes, segments = layout["nodes"], layout["segments"]
    destinations = scenario["destinations"]
    docks = {n["id"] for n in nodes if n["kind"] == "INDUCT"}
    dest_ids = {d["id"] for d in destinations}

    def matches(name: str, actual: int) -> None:
        if actual != params[name]:
            errors.append(f"generated parameter {name} disagrees with content ({actual})")

    matches("docks", len(docks))
    if any(n["capacity"] != 100 for n in nodes if n["kind"] == "CHUTE"):
        errors.append("generated chute capacity must be 100")
    if any(n["queue_capacity"] != 80 for n in nodes if n["kind"] == "INDUCT"):
        errors.append("generated docks must have 80 queue slots")
    matches("diverters", sum(n["kind"] == "DIVERT" for n in nodes))
    matches("destinations", len(destinations))
    matches("express_lanes", sum(s["id"].startswith("SX") for s in segments))
    if not any(s["id"].startswith("SX") and "no_hazmat" in s["tags"] for s in segments):
        errors.append("generated express_lanes require a no_hazmat shortcut")
    matches("light_duty", sum("light_duty" in s["tags"] for s in segments))
    for seg in segments:
        name = "loop_length" if seg["id"].startswith(("SLoop", "SReturn", "SOptional")) else "main_length"
        if seg["length"] != params[name]:
            errors.append(f"generated parameter {name} disagrees with segment {seg['id']}")
    if not any(s["id"] == "SLoop" for s in segments):
        errors.append("generated parameter loop_length requires SLoop")
    duplicates = sum(len(d["chutes"]) == 2 for d in destinations)
    if not (len(destinations) + 4) // 5 <= duplicates <= 3 * len(destinations) // 10 or any(
        len(d["chutes"]) not in (1, 2) for d in destinations
    ):
        errors.append("generated two-chute destination share outside 20-30 percent")
    fault_starts = [
        e for e in events if e["kind"] in {"DIVERTER_STUCK_START", "SEGMENT_FAULT_START", "CHUTE_BLOCK_START"}
    ]
    matches("faults", len(fault_starts))
    announcements = [e for e in events if e["kind"] == "ANNOUNCE_MAINTENANCE"]
    matches("maintenance", len(announcements))
    maintained = {seg for e in announcements for seg in e["segments"]}
    maintained_chutes = {n["id"] for n in nodes if n["kind"] == "CHUTE" and n["in"] in maintained}
    stuck_nodes = [e["node"] for e in fault_starts if e["kind"] == "DIVERTER_STUCK_START"]
    if len(set(stuck_nodes)) != len(stuck_nodes):
        errors.append("generated at most one stuck fault per diverter")
    for event in fault_starts:
        if event["kind"] == "SEGMENT_FAULT_START" and event["seg"] not in {"SMain0", "SMain1", "SMain2"}:
            errors.append("generated segment-fault target must be SMain0, SMain1 or SMain2")
        if event["kind"] == "CHUTE_BLOCK_START" and event["chute"] in maintained_chutes:
            errors.append("generated chute blocks must exclude maintained feeds for the whole episode")
    ends = {e.get("event"): e for e in events if e["kind"].endswith("_END")}
    capacity = sum(n["queue_capacity"] for n in nodes if n["kind"] == "INDUCT")
    duration_cap = min(360, (capacity - 32) * 1000 // params["base_rate"])
    for start in fault_starts:
        end = ends.get(start["event"])
        if end is None or not 60 <= end["t"] - start["t"] <= duration_cap:
            errors.append("generated faults duration outside conditional range")
    from .fairness import halt_limits, halting_intervals, max_window_union

    halt_cap, recovery = halt_limits(layout, params["base_rate"])
    halts = halting_intervals(layout, events)
    if any(b - a > halt_cap for a, b in halts):
        errors.append("generated halting duration exceeds slack/queue cap")
    for start in fault_starts:
        end = ends.get(start["event"])
        if (
            end
            and any(start["t"] < b and end["t"] > a for a, b in halts)
            and not (halt_cap + 1) // 2 <= end["t"] - start["t"] <= halt_cap
        ):
            errors.append("generated halting duration outside keyed range")
    starts = [e["t"] for e in fault_starts]
    if len(set(starts)) != len(starts) or set(starts) & {e["start"] for e in announcements}:
        errors.append("generated disruption starts must be distinct")
    if max_window_union(halts, recovery) > halt_cap:
        errors.append("generated halting union exceeds rolling recovery budget")
    if announcements:
        from .lint import longest_free_flow_transit

        warning = longest_free_flow_transit(layout, destinations) + 60
        for event in announcements:
            if not 60 <= event["end"] - event["start"] <= 360:
                errors.append("generated maintenance duration outside [60, 360]")
            if not warning <= event["start"] - event["t"] <= min(event["start"], warning + 300):
                errors.append("generated maintenance lead outside conditional range")
        errors.extend(_maintenance_errors(scenario, announcements))
        if version not in _LOAD_RANK_MAINTENANCE_IDS:
            # Generator 0.5: ids follow announcement order, so an id never hints at a later window.
            ordered = sorted(announcements, key=lambda e: (e["t"], e["start"], e["end"], sorted(e["segments"])))
            if [e["event"] for e in ordered] != [f"Maint{n}" for n in range(1, len(ordered) + 1)]:
                errors.append("generated maintenance ids must be Maint1..MaintN in announcement order")
    period = params["truck_period"]
    period_range = max(600, period - 100), min(1200, period + 100)
    periods = {}
    for dest in sorted(dest_ids):
        trucks = sorted((t for t in scenario["trucks"] if t["dest"] == dest), key=lambda t: t["index"])
        gaps = [b["departs_at"] - a["departs_at"] for a, b in pairwise(trucks)]
        if not gaps or len(set(gaps)) != 1 or not period_range[0] <= gaps[0] <= period_range[1]:
            errors.append(f"generated parameter truck_period disagrees with schedule for {dest}")
        else:
            periods[dest] = gaps[0]
            if not 0 <= trucks[0]["departs_at"] < gaps[0]:
                errors.append(f"generated first departure outside [0, period) for {dest}")
    if any(t["dest"] not in dest_ids for t in scenario["trucks"]):
        errors.append("generated truck references unknown destination")
    updates = [e for e in events if e["kind"] == "TRUCK_UPDATE"]
    if len(updates) != (1 if family == "DISRUPT" else 0):
        errors.append("generated truck-update count disagrees with family")
    forecast = scenario["forecast"]
    if forecast["family"] != family:
        errors.append("generated forecast family disagrees with provenance")
    rates = forecast["base_rate_per_dock_per_1000_ticks"]
    if set(rates) != docks:
        errors.append("generated forecast docks must equal real docks")
    if sum(rates.values()) != params["base_rate"]:
        errors.append("generated parameter base_rate disagrees with forecast sum")
    mix = forecast["dest_mix_per_mille"]
    if set(mix) != dest_ids:
        errors.append("generated forecast destinations must equal real destinations")
    if sum(mix.values()) != 1000:
        errors.append("generated destination shares must sum to 1000 per mille")
    # Historical 0.1/0.2 shares were independent; 0.3 only permuted their multiset.
    if (
        family == "SURGE"
        and version in {"factorybench.scenarios/0.3", *_PROPORTIONAL_MIX}
        and set(mix) == set(periods) == dest_ids
    ):
        capacity_by_dest = {
            dest: sum(n["capacity"] for n in nodes if n["kind"] == "CHUTE" and n["dest"] == dest)
            for dest in dest_ids
        }
        if version in _PROPORTIONAL_MIX:
            if not _proportional_mix_matches(destinations, mix, capacity_by_dest, periods):
                errors.append("generated destination mix violates SURGE proportional allocation")
        elif not _service_mix_ordered(destinations, mix, capacity_by_dest, periods):
            # A construction bug must fail, not enter generate()'s guard retries.
            errors.append("generated destination mix violates SURGE service-capacity order")
    for shares, total, low, high, label in (
        (mix, 1000, 50, 150, "destination"),
        (rates, params["base_rate"], 80, 120, "dock"),
    ):
        count = len(shares)
        lower = total * low // (low + (count - 1) * high)
        upper = total * high // (high + (count - 1) * low) + 1
        if any(not lower <= value <= upper for value in shares.values()):
            errors.append(f"generated {label} share outside normalized draw bounds")
    for name in ("hazmat_per_mille", "heavy_per_mille", "express_per_mille"):
        if forecast[name] != params[name]:
            errors.append(f"generated parameter {name} disagrees with forecast")
    windows = params.get("surge_windows", [])
    if family != "SURGE":
        if windows:
            errors.append("generated surge_windows present outside SURGE")
    elif not isinstance(windows, list) or len(windows) != 2:
        errors.append("generated surge_windows must contain 2 windows")
    else:
        from .demand import surge_budget

        base = params["base_rate"]
        # Old scenarios retain the previous window contract. A version label
        # cannot silently opt out of the allocation or window checks.
        budget = (
            surge_budget(capacity, base) if version in _PROPORTIONAL_MIX else min(capacity, 240)
        )
        max_duration = min(600, budget * 1000 // (2 * base - 1000))
        for i, window in enumerate(windows):
            if not isinstance(window, list) or len(window) != 3 or any(type(v) is not int for v in window):
                errors.append("generated surge_windows must be integer [start, end, multiplier] triples")
                continue
            start, end, multiplier = window
            duration = end - start
            if not 300 <= duration <= max_duration:
                errors.append("generated surge_windows duration outside conditional range")
                continue
            peak_cap = 1000 + budget * 1000 // duration
            band = 200 + i * 1700
            if not (2000 <= multiplier <= min(3000, peak_cap * 1000 // base)) or not (
                band <= start <= min(band + 400, scenario["horizon"] - duration - 300)
            ):
                errors.append("generated surge_windows intensity/start outside conditional range")
    if family == "SURGE":
        hot = params.get("surge_docks")
        if (
            not isinstance(hot, list)
            or len(hot) != 2
            or any(not isinstance(d, str) or d not in docks for d in hot)
            or len(set(hot)) != 2
        ):
            errors.append("generated surge_docks must name two distinct real docks")
    # Invalid window shapes must not reach the arithmetic below.
    if any("surge_windows" in error for error in errors):
        return errors
    load = max([sum(rates.values())] + [sum(r * w[2] // 1000 for r in rates.values()) for w in windows])
    deltas = []
    for event in events:
        if event["kind"] in {
            "DIVERTER_STUCK_START",
            "SEGMENT_FAULT_START",
            "CHUTE_BLOCK_START",
            "LOCKOUT_START",
        }:
            deltas.append((event["t"], 1))
        elif event["kind"] in {"DIVERTER_STUCK_END", "SEGMENT_FAULT_END", "CHUTE_BLOCK_END", "LOCKOUT_END"}:
            deltas.append((event["t"], -1))
    active = concurrent = 0
    for _, delta in sorted(deltas):
        active += delta
        concurrent = max(concurrent, active)
    tier = "T1" if load < 600 and concurrent == 0 else "T3" if load > 700 or concurrent >= 3 else "T2"
    if provenance["tier"] != tier:
        errors.append(f"generated tier disagrees with spec predicate ({tier})")
    from .lint import free_flow_transit

    schedules = {(t["dest"], t["index"]): t["departs_at"] for t in scenario["trucks"]}
    for event in updates:
        departure = schedules.get((event["dest"], event["index"]), -1)
        if not 0 < departure < scenario["horizon"]:
            errors.append("generated truck updates require an initial departure within the horizon")
    arrivals = [e for e in events if e["kind"] == "ARRIVAL"]
    if len({(e["t"], e["dock"]) for e in arrivals}) != len(arrivals):
        errors.append("generated at most one arrival per dock per tick")
    dock_order = {n["id"]: i for i, n in enumerate(nodes) if n["kind"] == "INDUCT"}
    ordered = sorted(arrivals, key=lambda e: (e["t"], dock_order.get(e["dock"], len(nodes))))
    if [e["item"] for e in ordered] != list(range(1, len(arrivals) + 1)):
        errors.append("generated arrival item ids must follow tick then dock order")
    from collections import Counter

    # Spilled bookings: DISRUPT in every version, NOMINAL from 0.6.
    capped = family == "DISRUPT" or (family == "NOMINAL" and version in _CAPPED_NOMINAL_BOOKINGS)
    booking_counts = Counter()
    bin_capacity = Counter()
    for node in nodes:
        if node["kind"] == "CHUTE":
            bin_capacity[node["dest"]] += node["capacity"]
    transits = {}
    for event in ordered:
        key = event["dock"], event["dest"], event["hazmat"], event["weight"] == "H"
        if key not in transits:
            transits[key] = free_flow_transit(layout, event["dock"], event["dest"], event)
        transit = transits[key]
        departure = schedules.get((event["dest"], event["due_truck"]))
        # Some original threshold with u in [0,120] must select either
        # this truck, or an earlier truck followed only by already-full ones.
        booking_ok = (
            event["dest"] in dest_ids
            and event["dock"] in docks
            and bin_capacity[event["dest"]] > 0
            and transit is not None
            and departure is not None
        )
        if booking_ok:
            original = event["due_truck"]
            while True:
                first = schedules.get((event["dest"], original))
                previous = schedules.get((event["dest"], original - 1), -1)
                if (
                    first is not None
                    and first >= event["t"] + transit + 120
                    and previous < event["t"] + transit + 240
                ):
                    break
                if (
                    not capped
                    or original == 0
                    or booking_counts[event["dest"], original - 1] < bin_capacity[event["dest"]]
                ):
                    booking_ok = False
                    break
                original -= 1
        if capped:
            booking_counts[event["dest"], event["due_truck"]] += 1
            if booking_counts[event["dest"], event["due_truck"]] > bin_capacity[event["dest"]]:
                errors.append("generated per-truck booking capacity exceeded")
        if not booking_ok:
            errors.append(f"generated arrival {event['item']} violates booking rule")
    from .surge import surge_errors

    if all(
        e["dock"] in docks and e["dest"] in dest_ids and (e["dest"], e["due_truck"]) in schedules
        for e in arrivals
    ):
        errors.extend(surge_errors(scenario))
    return errors


def _maintenance_errors(scenario: dict[str, Any], announcements: list[dict[str, Any]]) -> list[str]:
    """Recompute busiest class-safe feeds, allowing any shuffle tie break."""
    from collections import Counter

    from .lint import free_flow_transit

    layout = scenario["layout"]
    nodes = {n["id"]: n for n in layout["nodes"]}
    feeds = [s for s in layout["segments"] if nodes.get(s["to"], {}).get("kind") == "CHUTE"]
    load = dict.fromkeys((s["id"] for s in feeds), 0)
    groups = Counter(
        (e["dock"], e["dest"], e["hazmat"], e["weight"] == "H")
        for e in scenario["events"]
        if e["kind"] == "ARRIVAL"
    )
    for (dock, dest, hazmat, heavy), count in sorted(groups.items()):
        choices = []
        for feed in feeds:
            if nodes[feed["to"]]["dest"] == dest:
                distance = free_flow_transit(
                    layout, dock, feed["to"], {"hazmat": hazmat, "weight": "H" if heavy else "L"}
                )
                if distance is not None:
                    choices.append((distance, feed["id"]))
        if choices:
            load[min(choices)[1]] += count
    eligible = {s["id"] for s in feeds if not s["tags"]}
    selected = [s for e in announcements for s in e["segments"]]
    if (
        any(len(e["segments"]) != 1 for e in announcements)
        or len(set(selected)) != len(selected)
        or not set(selected) <= eligible
    ):
        return ["generated maintenance target must be a distinct untagged chute feed"]
    if (
        selected
        and eligible - set(selected)
        and min(load[s] for s in selected) < max(load[s] for s in eligible - set(selected))
    ):
        return ["generated maintenance target must use the busiest predicted feeds"]
    # Each window must straddle one eligible initial departure for its target.
    by_id = {s["id"]: s for s in feeds}
    from .lint import longest_free_flow_transit

    warning = longest_free_flow_transit(layout, scenario["destinations"]) + 60
    for event in announcements:
        dest = nodes[by_id[event["segments"][0]]["to"]]["dest"]
        if not any(
            t["dest"] == dest
            and warning + 240 < t["departs_at"] < scenario["horizon"] - 120
            and any(event["start"] == max(warning + 1, t["departs_at"] - u) for u in range(30, 181))
            and 30 <= event["end"] - t["departs_at"] <= 180
            for t in scenario["trucks"]
        ):
            return ["generated maintenance target window disagrees with departure draw"]
    return []
