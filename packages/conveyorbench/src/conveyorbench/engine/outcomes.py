from __future__ import annotations

from .state import EngineState


def classify_bin_entries(state: EngineState, bins: list[tuple[int, str]]) -> list[list]:
    deliveries: list[list] = []
    for item_id, chute in sorted(bins):
        missorted = state.items[item_id].dest != state.layout.nodes[chute]["dest"]
        label = "MISSORTED" if missorted else "OK"
        if missorted and item_id not in state.outcomes:
            state.outcomes[item_id] = "MISSORTED"
            state.counters["missorted"] += 1
        deliveries.append([item_id, chute, label])
    return deliveries


def process_departures(state: EngineState, tick: int) -> list[list]:
    records: list[list] = []
    due = sorted(
        (dest, index)
        for (dest, index), departs_at in state.trucks.items()
        if departs_at == tick and (dest, index) not in state.departed
    )
    for dest, index in due:
        loaded: list[list] = []
        for chute in state.scenario.destinations[dest]:
            for item_id in state.bins[chute]:
                item = state.items[item_id]
                if item.dest != dest or state.outcomes.get(item_id) == "MISSORTED":
                    loaded.append([item_id, "MANUAL"])
                else:
                    outcome = "ON_TIME" if index <= item.due_truck else "LATE"
                    state.outcomes[item_id] = outcome
                    state.counters["on_time" if outcome == "ON_TIME" else "late"] += 1
                    loaded.append([item_id, outcome])
            state.bins[chute] = []
        state.departed.add((dest, index))
        records.append([dest, index, sorted(loaded)])
    return records


def finalize_undelivered(state: EngineState) -> None:
    for item_id, item in sorted(state.items.items()):
        if item_id in state.outcomes:
            continue
        if (item.dest, item.due_truck) in state.trucks and state.trucks[
            (item.dest, item.due_truck)
        ] < state.scenario.horizon:
            state.outcomes[item_id] = "UNDELIVERED"
