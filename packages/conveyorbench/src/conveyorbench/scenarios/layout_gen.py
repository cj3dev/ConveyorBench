"""Linear SortHub layout family with a fail-safe recirculation loop."""

from __future__ import annotations

from typing import Any

from conveyorbench.rng import KeyedRng


def _orthogonal_path(start: list[int], end: list[int], via_y: int | None = None) -> list[list[int]]:
    if via_y is not None:
        points = [start, [start[0], via_y], [end[0], via_y], end]
    elif start[0] == end[0] or start[1] == end[1]:
        points = [start, end]
    else:
        points = [start, [end[0], start[1]], end]
    return [point for i, point in enumerate(points) if i == 0 or point != points[i - 1]]


def build_layout(rng: KeyedRng, params: dict[str, int]) -> dict[str, Any]:
    """Build a concrete layout and destination table from resolved parameters."""

    required = {
        "docks",
        "diverters",
        "destinations",
        "main_length",
        "loop_length",
        "express_lanes",
        "light_duty",
    }
    missing = sorted(required - params.keys())
    if missing:
        raise ValueError(f"missing layout parameters: {', '.join(missing)}")
    if any(not isinstance(params[name], int) for name in sorted(required)):
        raise TypeError("build_layout requires resolved integer parameters")

    dock_count = params["docks"]
    divert_count = params["diverters"]
    dest_count = params["destinations"]
    express_count = params["express_lanes"]
    if not (1 <= express_count <= min(3, divert_count - 2)):
        raise ValueError("express_lanes cannot be placed in this layout")

    nodes: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    node_xy: dict[str, list[int]] = {}

    def add_node(node: dict[str, Any]) -> None:
        nodes.append(node)
        node_xy[node["id"]] = node["xy"]

    def add_segment(
        seg_id: str,
        src: str,
        dst: str,
        length: int,
        *,
        zone: str = "ZMain",
        tags: list[str] | None = None,
        via_y: int | None = None,
    ) -> None:
        segments.append(
            {
                "id": seg_id,
                "from": src,
                "to": dst,
                "length": length,
                "zone": zone,
                "tags": list(tags or []),
                "power": 1200 + 50 * length,
                "path": _orthogonal_path(node_xy[src], node_xy[dst], via_y),
            }
        )

    m0_xy = [10, 20]
    add_node({"id": "M0", "kind": "MERGE", "in": [], "out": "SMain0", "xy": m0_xy})
    for i in range(1, dock_count + 1):
        dock_id = f"IN{i}"
        seg_id = f"SIn{i}"
        y = 20 + (2 * i - dock_count - 1) * 4
        add_node({"id": dock_id, "kind": "INDUCT", "out": seg_id, "queue_capacity": 80, "xy": [0, y]})
        add_segment(seg_id, dock_id, "M0", params["main_length"])
        nodes[0]["in"].append(seg_id)

    divert_x = {i: 20 + 12 * (i - 1) for i in range(1, divert_count + 1)}
    # Express lanes from early diverters land at distinct merges before late diverters.
    landings = {divert_count - express_count + lane: lane for lane in range(1, express_count + 1)}
    origins = {lane: lane for lane in range(1, express_count + 1)}
    merge_for_target: dict[int, str] = {}
    for target, lane in sorted(landings.items()):
        merge_id = f"MX{lane}"
        merge_for_target[target] = merge_id
        add_node(
            {
                "id": merge_id,
                "kind": "MERGE",
                "in": [f"SMain{target - 1}", f"SX{lane}"],
                "out": f"SMX{lane}",
                "xy": [divert_x[target] - 6, 20],
            }
        )

    for i in range(1, divert_count + 1):
        incoming = "SMain0" if i == 1 else (f"SMX{landings[i]}" if i in landings else f"SMain{i - 1}")
        add_node(
            {
                "id": f"DV{i}",
                "kind": "DIVERT",
                "in": incoming,
                "exits": [],
                "default_exit": 0,
                "xy": [divert_x[i], 20],
            }
        )

    add_segment("SMain0", "M0", "DV1", params["main_length"])
    for i in range(1, divert_count):
        target = merge_for_target.get(i + 1, f"DV{i + 1}")
        add_segment(f"SMain{i}", f"DV{i}", target, params["main_length"])
        next(node for node in nodes if node["id"] == f"DV{i}")["exits"].append(f"SMain{i}")
        if i + 1 in landings:
            lane = landings[i + 1]
            add_segment(f"SMX{lane}", f"MX{lane}", f"DV{i + 1}", params["main_length"])
    add_segment("SLoop", f"DV{divert_count}", "M0", params["loop_length"], via_y=44)
    next(node for node in nodes if node["id"] == f"DV{divert_count}")["exits"].append("SLoop")
    nodes[0]["in"].append("SLoop")

    for lane, origin in sorted(origins.items()):
        target = divert_count - express_count + lane
        merge_id = merge_for_target[target]
        tags = ["no_hazmat"] if lane == 1 else []
        zone = "ZStaff" if tags else "ZMain"
        add_segment(
            f"SX{lane}", f"DV{origin}", merge_id, params["main_length"], zone=zone, tags=tags, via_y=10
        )
        next(node for node in nodes if node["id"] == f"DV{origin}")["exits"].append(f"SX{lane}")

    duplicate_count = rng.randint((dest_count + 4) // 5, (3 * dest_count) // 10)
    duplicated = set(range(1, duplicate_count + 1))
    destinations: list[dict[str, Any]] = []
    chute_number = 0
    total_chutes = dest_count + duplicate_count
    chute_diverters = [1 + i * (divert_count - 1) // (total_chutes - 1) for i in range(total_chutes)]
    canteen_landing = divert_count - express_count + 1
    if canteen_landing not in chute_diverters:
        # A sparse layout must still give the hazardous shortcut useful traffic.
        # Keep both end points and move the nearest interior chute feed.
        nearest = min(
            range(1, total_chutes - 1), key=lambda i: (abs(chute_diverters[i] - canteen_landing), i)
        )
        chute_diverters[nearest] = canteen_landing
    chute_segments: list[str] = []
    alternate_chute_segments: list[str] = []
    for dest_number in range(1, dest_count + 1):
        dest_id = f"D{dest_number:02d}"
        chute_ids: list[str] = []
        copies = 2 if dest_number in duplicated else 1
        for copy in range(copies):
            chute_number += 1
            chute_id = f"C{chute_number:02d}"
            seg_id = f"SC{chute_number:02d}"
            divert = chute_diverters[chute_number - 1]
            x = divert_x[divert]
            y = 4 if (chute_number % 2) else 36
            add_node(
                {
                    "id": chute_id,
                    "kind": "CHUTE",
                    "in": seg_id,
                    "capacity": 100,
                    "dest": dest_id,
                    "xy": [x, y],
                }
            )
            chute_ids.append(chute_id)
            chute_segments.append(seg_id)
            if copy:
                alternate_chute_segments.append(seg_id)
            next(node for node in nodes if node["id"] == f"DV{divert}")["exits"].append(seg_id)
        destinations.append({"id": dest_id, "chutes": chute_ids})

    for i in range(1, divert_count + 1):
        node = next(n for n in nodes if n["id"] == f"DV{i}")
        if len(node["exits"]) == 1:
            seg_id = f"SReturn{i}"
            node["exits"].append(seg_id)
            nodes[0]["in"].append(seg_id)
            add_segment(seg_id, node["id"], "M0", params["loop_length"], via_y=48 + i)

    chute_index = 0
    for dest in destinations:
        for chute_id in dest["chutes"]:
            chute_index += 1
            seg_id = f"SC{chute_index:02d}"
            divert = next(
                node["id"] for node in nodes if node["kind"] == "DIVERT" and seg_id in node["exits"]
            )
            add_segment(
                seg_id,
                divert,
                chute_id,
                params["main_length"],
                zone="ZMain",
                tags=[],
            )

    # SX1 remains exclusively the Staff canteen bridge so its zone always explains no_hazmat.
    light_candidates = (
        alternate_chute_segments
        + [f"SX{lane}" for lane in range(2, express_count + 1)]
        + [seg["id"] for seg in segments if seg["id"].startswith("SReturn")]
    )
    while len(light_candidates) < params["light_duty"]:
        # Optional recirculation exits supply the documented restriction count
        # without raising the destination draw or restricting the default loop.
        seg_id = f"SOptional{len(light_candidates)}"
        origin = f"DV{divert_count}"
        next(n for n in nodes if n["id"] == origin)["exits"].append(seg_id)
        nodes[0]["in"].append(seg_id)
        add_segment(seg_id, origin, "M0", params["loop_length"], via_y=70 + len(light_candidates))
        light_candidates.append(seg_id)
    light_ids = set(light_candidates[: params["light_duty"]])
    for seg in segments:
        if seg["id"] in light_ids:
            seg["tags"].append("light_duty")
            seg["zone"] = "ZLight"

    zones = [
        {"id": "ZMain", "name": "Sort floor", "tags": []},
        {"id": "ZStaff", "name": "Staff canteen bridge", "tags": ["no_hazmat"]},
        {"id": "ZLight", "name": "Light duty conveyor", "tags": ["light_duty"]},
    ]
    return {"layout": {"nodes": nodes, "segments": segments, "zones": zones}, "destinations": destinations}
