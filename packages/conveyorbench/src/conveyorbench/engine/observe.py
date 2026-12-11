from __future__ import annotations

from .state import EngineState, divert_choice


def observation(state: EngineState, tick: int, feedback: list[dict]) -> dict:
    if not state._obs_ready:
        for dock in sorted(state.queues):
            for pos, item_id in enumerate(state.queues[dock]):
                state._index_item(item_id, {"queue": dock, "pos": pos})
        for seg in state.segment_ids:
            for slot, item_id in enumerate(state.belts[seg]):
                if item_id is not None:
                    state._index_item(item_id, {"seg": seg, "slot": slot})
        state._obs_ready = True
    items = []
    indexed = state._obs_items
    for item_id in state._obs_ids:
        template = indexed[item_id]
        item = template.copy()
        item["at"] = template["at"].copy()
        items.append(item)
    decisions = []
    for seg in state.segment_ids:
        item_id = state.belts[seg][-1]
        if item_id is None:
            continue
        node_id = state.layout.consumer_of[seg]
        node = state.layout.nodes[node_id]
        if node["kind"] == "DIVERT":
            exit_index, source = divert_choice(state, item_id, node_id)
            decisions.append(
                {
                    "item": item_id,
                    "node": node_id,
                    "exits": list(node["exits"]),
                    "pending": {"exit": exit_index, "source": source},
                }
            )
    decisions.sort(key=lambda value: value["item"])
    segments = []
    for seg_id in state.segment_ids:
        effective = state.segment_state(seg_id)
        if effective != "RUNNING" or not state.ctrl_run[seg_id]:
            segments.append(
                {
                    "id": seg_id,
                    "state": effective,
                    "ctrl_run": state.ctrl_run[seg_id],
                    "fault": bool(state.segment_faults[seg_id]),
                    "lockout": bool(state.lockouts[seg_id]),
                }
            )
    nodes = []
    for node_id in state.node_ids:
        node = state.layout.nodes[node_id]
        if node["kind"] == "DIVERT" and state.stuck[node_id]:
            nodes.append({"id": node_id, "health": "STUCK", "stuck_exit": state.stuck_exit(node_id)})
        elif node["kind"] == "MERGE" and state.merge_policy[node_id][0] == "PRIORITY":
            nodes.append({"id": node_id, "policy": "PRIORITY", "order": list(state.merge_policy[node_id][1])})
    chutes = [
        {
            "id": chute,
            "fill": len(state.bins[chute]),
            "capacity": state.layout.nodes[chute]["capacity"],
            "status": state.chute_status(chute),
        }
        for chute in sorted(state.bins)
    ]
    queues = [
        {"dock": dock, "len": len(state.queues[dock]), "capacity": state.layout.nodes[dock]["queue_capacity"]}
        for dock in sorted(state.queues)
    ]
    trucks = [
        {"dest": d, "index": i, "departs_at": t}
        for (d, i), t in sorted(state.trucks.items())
        if (d, i) not in state.departed
    ]
    announcements = [
        dict(state.announcements[event], segments=list(state.announcements[event]["segments"]))
        for event in sorted(state.announcements, key=lambda x: (state.announcements[x]["start"], x))
    ]
    return {
        "tick": tick,
        "items": items,
        "decisions": decisions,
        "segments": segments,
        "nodes": nodes,
        "chutes": chutes,
        "queues": queues,
        "trucks": trucks,
        "announcements": announcements,
        "feedback": [dict(entry) for entry in feedback],
        "counters": dict(state.counters),
    }
