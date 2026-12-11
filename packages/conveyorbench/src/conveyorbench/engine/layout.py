from __future__ import annotations

from dataclasses import dataclass

from .errors import ScenarioError


@dataclass(frozen=True)
class Layout:
    nodes: dict[str, dict]
    segments: dict[str, dict]
    consumer_of: dict[str, str]
    producer_of: dict[str, str]
    chutes_by_dest: dict[str, tuple[str, ...]]


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _listed_inputs(node: dict) -> list[str]:
    kind = node.get("kind")
    if kind == "MERGE":
        return list(node.get("in", []))
    if kind in {"PASS", "DIVERT", "CHUTE"}:
        return [node.get("in")]
    return []


def _listed_outputs(node: dict) -> list[str]:
    kind = node.get("kind")
    if kind in {"INDUCT", "PASS", "MERGE"}:
        return [node.get("out")]
    if kind == "DIVERT":
        return list(node.get("exits", []))
    return []


def build_layout(raw: dict, destinations_raw: list[dict]) -> Layout:
    nodes_list = raw.get("nodes", [])
    segments_list = raw.get("segments", [])
    zones_list = raw.get("zones", [])
    dest_ids = [d.get("id") for d in destinations_raw]
    all_ids = [x.get("id") for x in nodes_list + segments_list + zones_list] + dest_ids
    if any(not isinstance(x, str) for x in all_ids) or len(all_ids) != len(set(all_ids)):
        raise ScenarioError(
            "layout grammar rule 7: ids across nodes, segments, zones and destinations must be globally unique"
        )

    nodes = {n["id"]: n for n in nodes_list}
    segments = {s["id"]: s for s in segments_list}

    # Shapes the simulation divides by or indexes with (spec 03 section 3.1: L >= 1, Q >= 1, C >= 1).
    # The validator makes the same checks; a zero-length segment would otherwise fail inside a tick.
    for seg_id, seg in sorted(segments.items()):
        if not _positive_int(seg.get("length")):
            raise ScenarioError(f"malformed segment {seg_id}: length must be an integer of at least 1")
    for node_id, node in sorted(nodes.items()):
        if node.get("kind") == "INDUCT" and not _positive_int(node.get("queue_capacity")):
            raise ScenarioError(f"malformed INDUCT {node_id}: queue_capacity must be an integer of at least 1")
        if node.get("kind") == "CHUTE" and not _positive_int(node.get("capacity")):
            raise ScenarioError(f"malformed CHUTE {node_id}: capacity must be an integer of at least 1")
    producer_of: dict[str, str] = {}
    consumer_of: dict[str, str] = {}

    for seg_id, seg in sorted(segments.items()):
        producer = seg.get("from")
        consumer = seg.get("to")
        if producer not in nodes or consumer not in nodes:
            raise ScenarioError(
                f"layout grammar rule 1: segment {seg_id} must have exactly one known producer and consumer"
            )
        producer_of[seg_id] = producer
        consumer_of[seg_id] = consumer

    for node_id, node in sorted(nodes.items()):
        kind = node.get("kind")
        ins = _listed_inputs(node)
        outs = _listed_outputs(node)
        degree_ok = (
            (kind == "INDUCT" and len(ins) == 0 and len(outs) == 1)
            or (kind == "PASS" and len(ins) == 1 and len(outs) == 1)
            or (kind == "MERGE" and len(ins) >= 2 and len(outs) == 1)
            or (kind == "DIVERT" and len(ins) == 1 and len(outs) >= 2 and len(outs) == len(set(outs)))
            or (kind == "CHUTE" and len(ins) == 1 and len(outs) == 0)
        )
        if not degree_ok or any(not isinstance(x, str) for x in ins + outs):
            raise ScenarioError(f"layout grammar rule 2: wrong degree for {node_id}")
        if kind == "DIVERT" and not 0 <= node.get("default_exit", -1) < len(outs):
            raise ScenarioError(f"layout grammar rule 2: default exit out of range for {node_id}")
        for seg_id in ins:
            if seg_id not in segments or consumer_of[seg_id] != node_id:
                raise ScenarioError(
                    f"layout grammar rule 1: node/segment input disagreement at {node_id}/{seg_id}"
                )
        for seg_id in outs:
            if seg_id not in segments or producer_of[seg_id] != node_id:
                raise ScenarioError(
                    f"layout grammar rule 1: node/segment output disagreement at {node_id}/{seg_id}"
                )

    for seg_id in segments:
        producer_count = sum(seg_id in _listed_outputs(n) for n in nodes.values())
        consumer_count = sum(seg_id in _listed_inputs(n) for n in nodes.values())
        if producer_count != 1 or consumer_count != 1:
            raise ScenarioError(
                f"layout grammar rule 1: segment {seg_id} has {producer_count} producers and {consumer_count} consumers"
            )

    declared: dict[str, str] = {}
    chutes_by_dest: dict[str, tuple[str, ...]] = {}
    for dest in destinations_raw:
        did = dest["id"]
        chutes = tuple(dest.get("chutes", []))
        if not chutes:
            raise ScenarioError(f"layout grammar rule 3: destination {did} has no chute")
        for chute in chutes:
            if chute in declared or chute not in nodes or nodes[chute].get("kind") != "CHUTE":
                raise ScenarioError(
                    f"layout grammar rule 3: chute {chute} must serve exactly one destination"
                )
            if nodes[chute].get("dest") != did:
                raise ScenarioError(f"layout grammar rule 3: chute {chute} destination disagrees")
            declared[chute] = did
        chutes_by_dest[did] = tuple(sorted(chutes))
    actual_chutes = {n for n, value in nodes.items() if value.get("kind") == "CHUTE"}
    if set(declared) != actual_chutes:
        raise ScenarioError("layout grammar rule 3: every chute must serve exactly one destination")

    adjacency = {node_id: [] for node_id in nodes}
    for seg in segments.values():
        adjacency[seg["from"]].append(seg["to"])
    for values in adjacency.values():
        values.sort()

    # Any strongly connected component that is cyclic must contain a merge.
    for start in sorted(nodes):
        reachable = _reachable(start, adjacency)
        component = {n for n in reachable if start in _reachable(n, adjacency)}
        cyclic = len(component) > 1 or start in adjacency[start]
        if cyclic and not any(nodes[n]["kind"] == "MERGE" for n in sorted(component)):
            raise ScenarioError("layout grammar rule 4: every cycle must pass through a MERGE")

    # Layout grammar rule 5 (chute reachability, default paths ending in a recirculation cycle) is a
    # generator/linter invariant, not a load-time rule (spec 03 section 3.1), so tiny golden layouts load.

    return Layout(nodes, segments, consumer_of, producer_of, chutes_by_dest)


def _reachable(start: str, adjacency: dict[str, list[str]]) -> set[str]:
    found: set[str] = set()
    todo = [start]
    while todo:
        node = todo.pop()
        if node in found:
            continue
        found.add(node)
        todo.extend(reversed(adjacency[node]))
    return found
