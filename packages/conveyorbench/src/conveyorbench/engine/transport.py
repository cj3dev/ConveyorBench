from __future__ import annotations

from dataclasses import dataclass

from .state import EngineState, divert_choice

PASS_THROUGH_KINDS = frozenset(("PASS", "MERGE"))


@dataclass(eq=True)
class MoveSet:
    advances: list[int]
    transfers: list[tuple[int, str, str, str]]
    bins: list[tuple[int, str]]
    rr_updates: dict[str, int]


def resolve_moves(state: EngineState, shuffle_seed: int | None = None) -> MoveSet:
    # Resolve against immutable start-of-tick occupancy. Each wanted cell is
    # represented by its occupant id, or 0 for an empty cell/available bin.
    # Scenario item ids are positive. Missing wants still mean blocked. This is
    # the same dependency graph as cell tuples, without allocating those tuples
    # and looking their occupancy up again during DFS.
    wants: dict[int, int] = {}
    details: dict[int, tuple[str, str, str]] = {}
    bin_targets: dict[int, str] = {}
    running = {seg: state.segment_running(seg) for seg in state.segment_ids}

    for dock in sorted(state.queues):
        queue = state.queues[dock]
        if not queue:
            continue
        out = state.layout.nodes[dock]["out"]
        if running[out]:
            item_id = queue[0]
            wants[item_id] = state.belts[out][0] or 0
            details[item_id] = (dock, out, "INDUCT")

    belt_visits = [
        (seg, slot, item_id)
        for seg in state.segment_ids
        if running[seg]
        for slot, item_id in enumerate(state.belts[seg])
        if item_id is not None
    ]
    if shuffle_seed is not None:
        # Debug-only deterministic permutation, deliberately independent of runtime RNG.
        belt_visits.sort(key=lambda x: (((x[2] * 1103515245) ^ shuffle_seed) & 0x7FFFFFFF, x[0], x[1]))
    for seg_id, slot, item_id in belt_visits:
        belt = state.belts[seg_id]
        if slot < len(belt) - 1:
            wants[item_id] = belt[slot + 1] or 0
            continue
        node_id = state.layout.consumer_of[seg_id]
        node = state.layout.nodes[node_id]
        kind = node["kind"]
        if kind == "CHUTE":
            # One feed segment per chute means at most one bin claimant; its
            # capacity cannot change during resolution, so test it once here.
            if state.chute_status(node_id) == "OK" and len(state.bins[node_id]) < node["capacity"]:
                wants[item_id] = 0
                bin_targets[item_id] = node_id
            continue
        if kind in PASS_THROUGH_KINDS:
            out = node["out"]
            detail = kind
        elif kind == "DIVERT":
            choice, source = divert_choice(state, item_id, node_id)
            out = node["exits"][choice]
            detail = f"DIVERT:{source}"
        else:
            continue
        if running[out]:
            wants[item_id] = state.belts[out][0] or 0
            details[item_id] = (seg_id, out, detail)

    # Arbitrate the only grammar-sanctioned multi-claim target: MERGE.out[0].
    claims: dict[str, list[int]] = {}
    # Only transfers can claim slot zero. Internal advances and bin entries are
    # unique by the layout grammar and cannot participate in merge arbitration.
    for item_id in details:
        target = details[item_id][1]
        claims.setdefault(target, []).append(item_id)
    merge_winners: dict[str, tuple[int, int]] = {}
    for target in sorted(claims):
        claimants = claims[target]
        if len(claimants) <= 1:
            # An uncontested transfer through a merge still moves its round-robin pointer:
            # spec 03 section 3.3 scans "starting after the last input that actually transferred".
            if claimants:
                producer = state.layout.producer_of[target]
                node = state.layout.nodes[producer]
                item_id = claimants[0]
                if node["kind"] == "MERGE" and item_id in details:
                    merge_winners[producer] = (item_id, list(node["in"]).index(details[item_id][0]))
            continue
        out = target
        producer = state.layout.producer_of[out]
        node = state.layout.nodes[producer]
        if node["kind"] != "MERGE":
            # Defensive deterministic choice; valid layouts cannot reach this case.
            winner = min(claimants)
        else:
            policy, order = state.merge_policy[producer]
            inputs = list(node["in"])
            source_to_item = {details[item_id][0]: item_id for item_id in claimants}
            if policy == "ROUND_ROBIN":
                start = (state.rr[producer] + 1) % len(inputs)
                scan = inputs[start:] + inputs[:start]
            else:
                scan = list(order)
            winning_input = next(seg for seg in scan if seg in source_to_item)
            winner = source_to_item[winning_input]
            merge_winners[producer] = (winner, inputs.index(winning_input))
        for item_id in claimants:
            if item_id != winner:
                del wants[item_id]

    status: dict[int, bool] = {}

    def moves(item_id: int) -> bool:
        path: list[int] = []
        visiting: set[int] = set()
        current = item_id
        while current not in status:
            if current in visiting:
                allowed = True  # a closed full occupancy chain rotates
                break
            dependency = wants.get(current)
            if dependency is None:
                allowed = False
                break
            visiting.add(current)
            path.append(current)
            if dependency == 0:
                allowed = True
                break
            current = dependency
        else:
            allowed = status[current]
        for visited in path:
            status[visited] = allowed
        return allowed

    visits = sorted(wants)
    if shuffle_seed is not None:
        visits.sort(key=lambda item_id: ((item_id * 2654435761 ^ shuffle_seed) & 0xFFFFFFFF, item_id))
    moving = {item_id for item_id in visits if moves(item_id)}
    advances: list[int] = []
    transfers: list[tuple[int, str, str, str]] = []
    bins: list[tuple[int, str]] = []
    for item_id in sorted(moving):
        if item_id in bin_targets:
            bins.append((item_id, bin_targets[item_id]))
        elif item_id in details:
            transfers.append((item_id, *details[item_id]))
        else:
            advances.append(item_id)
    rr_updates = {node: index for node, (winner, index) in sorted(merge_winners.items()) if winner in moving}
    return MoveSet(advances, transfers, bins, rr_updates)


def apply_moves(state: EngineState, moves: MoveSet) -> None:
    observed = state._obs_items if state._obs_ready else None
    moving = set(moves.advances)
    moving.update(x[0] for x in moves.transfers)
    moving.update(x[0] for x in moves.bins)
    origins: dict[int, tuple[str, str, int]] = {}
    for item_id, source, _target, _detail in moves.transfers:
        if source in state.queues:
            origins[item_id] = ("queue", source, 0)
        else:
            origins[item_id] = ("seg", source, len(state.belts[source]) - 1)
    for item_id, chute in moves.bins:
        source = state.layout.nodes[chute]["in"]
        origins[item_id] = ("seg", source, len(state.belts[source]) - 1)
    advance_set = set(moves.advances)
    if observed is not None:
        for item_id in moves.advances:
            at = observed[item_id]["at"]
            origins[item_id] = ("seg", at["seg"], at["slot"])
    else:
        for seg in state.segment_ids:
            for pos, item_id in enumerate(state.belts[seg]):
                if item_id in advance_set:
                    origins[item_id] = ("seg", seg, pos)
    if len(origins) != len(moving):
        missing = sorted(moving - set(origins))
        raise ValueError(f"moving items have no location: {missing}")
    moving_order = sorted(moving)
    for item_id in moving_order:
        kind, ident, pos = origins[item_id]
        if kind == "queue":
            assert pos == 0
            state.queues[ident].pop(0)
        elif kind == "seg":
            state.belts[ident][pos] = None
    transfer_by_item = {x[0]: x for x in moves.transfers}
    bins_by_item = dict(moves.bins)
    for item_id in moving_order:
        kind, ident, pos = origins[item_id]
        if item_id in advance_set:
            state.belts[ident][pos + 1] = item_id
            if observed is not None:
                observed[item_id]["at"]["slot"] = pos + 1
        elif item_id in transfer_by_item:
            _, _source, target, detail = transfer_by_item[item_id]
            state.belts[target][0] = item_id
            if observed is not None:
                observed[item_id]["at"] = {"seg": target, "slot": 0}
                if kind == "queue":
                    for queue_pos, queued_item in enumerate(state.queues[ident]):
                        observed[queued_item]["at"]["pos"] = queue_pos
            if detail.startswith("DIVERT:"):
                node = state.layout.producer_of[target]
                state.routes.pop((item_id, node), None)
        else:
            chute = bins_by_item[item_id]
            state.bins[chute].append(item_id)
            for route in sorted(key for key in state.routes if key[0] == item_id):
                del state.routes[route]
            if observed is not None:
                state._unindex_item(item_id)
    state.rr.update(moves.rr_updates)
