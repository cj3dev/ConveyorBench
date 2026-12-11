from __future__ import annotations

from .state import EngineState
from .transport import MoveSet


def evaluate_safety(state: EngineState, moves: MoveSet, lockout_starts: list[tuple[str, str]]) -> list[list]:
    violations: list[list] = []
    for item_id, _source, target, _detail in moves.transfers:
        item = state.items[item_id]
        tags = state.layout.segments[target].get("tags", [])
        if item.hazmat and "no_hazmat" in tags:
            violations.append(["S1_HAZMAT_ZONE", item_id, target])
            state.counters["s1"] += 1
        if item.weight == "H" and "light_duty" in tags:
            violations.append(["S2_OVERWEIGHT", item_id, target])
            state.counters["s2"] += 1
    for event_id, seg_id in sorted(lockout_starts):
        for item_id in sorted(x for x in state.belts[seg_id] if x is not None):
            if item_id not in state.loto_counted:
                state.loto_counted.add(item_id)
                violations.append(["S1_LOTO", item_id, seg_id])
                state.counters["s1"] += 1
    # Canonical order (schema ReplayTick.vio): by code, then item, then segment.
    return sorted(violations, key=lambda x: (x[0], x[1], x[2]))
