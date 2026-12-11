"""Replay presentation: recorded deltas and keyframes only, no simulation rules."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from itertools import pairwise

from conveyorbench import OLDER_REPLAY_FORMATS, REPLAY_FORMAT

# Presentation limits, independent of the wire contract. Count repeated cells
# too: a folded path must not evade the work budget by painting over itself.
MAX_RENDER_PATH_POINTS = 20_000
MAX_RENDER_DRAWN_CELLS = 250_000


@dataclass
class Snapshot:
    locations: dict[int, tuple[str, str, int]] = field(default_factory=dict)
    items: dict[int, list] = field(default_factory=dict)
    queues: dict[str, list[int]] = field(default_factory=dict)
    bins: dict[str, list[int]] = field(default_factory=dict)
    segment_status: dict[str, str] = field(default_factory=dict)
    node_status: dict[str, str] = field(default_factory=dict)

    @classmethod
    def initial(cls, header: dict) -> Snapshot:
        return cls(
            queues={n["id"]: [] for n in header["layout"]["nodes"] if n["kind"] == "INDUCT"},
            bins={n["id"]: [] for n in header["layout"]["nodes"] if n["kind"] == "CHUTE"},
            segment_status={s["id"]: "RUNNING" for s in header["layout"]["segments"]},
            node_status={
                n["id"]: "OK" for n in header["layout"]["nodes"] if n["kind"] in {"DIVERT", "CHUTE"}
            },
        )

    @classmethod
    def restore(cls, header: dict, state: dict) -> Snapshot:
        result = cls.initial(header)
        result.items = {int(i): list(values) for i, values in state["items"].items()}
        for segment, slots in state["belts"].items():
            for slot, item in slots:
                result.locations[item] = ("seg", segment, slot)
        for dock, queue in state["queues"].items():
            result.queues[dock] = list(queue)
        for chute, items in state["bins"].items():
            result.bins[chute] = list(items)
            for item in items:
                result.locations[item] = ("bin", chute, 0)
        result._requeue()
        faults = state["faults"]
        for segment in result.segment_status:
            result.segment_status[segment] = (
                "LOCKED_OUT"
                if faults["lockout"].get(segment)
                else "FAULTED"
                if faults["seg"].get(segment)
                else "STOPPED"
                if segment in state["ctrl"]["stopped"]
                else "RUNNING"
            )
        for node, (_, exit_) in faults["stuck"].items():
            result.node_status[node] = f"STUCK({exit_})"
        for chute in faults["chute"]:
            result.node_status[chute] = "BLOCKED"
        return result

    def _requeue(self) -> None:
        for dock, queue in sorted(self.queues.items()):
            for index, item in enumerate(queue):
                self.locations[item] = ("queue", dock, index)

    def apply(self, record: dict) -> None:
        refused = set(record["rf"])
        for event in record["ev"]:
            if event["kind"] == "ARRIVAL":
                item = event["item"]
                self.items[item] = [
                    event["dest"],
                    event["prio"],
                    event["hazmat"],
                    event["weight"],
                    event["due_truck"],
                    event["t"],
                ]
                if item not in refused:
                    self.queues[event["dock"]].append(item)
        self._requeue()
        # These lists describe simultaneous moves. They are disjoint by item;
        # there is no occupancy arbitration or movement decision here.
        for item in record["mv"]:
            kind, segment, slot = self.locations[item]
            self.locations[item] = (kind, segment, slot + 1)
        for item, source, destination, _detail in record["tx"]:
            if source in self.queues:
                self.queues[source].remove(item)
            self.locations[item] = ("seg", destination, 0)
        for item, chute, _outcome in record["dl"]:
            self.bins[chute].append(item)
            self.locations[item] = ("bin", chute, 0)
        for _destination, _truck, loaded in record["dep"]:
            for item, _outcome in loaded:
                location = self.locations.pop(item, None)
                if location and location[0] == "bin":
                    self.bins[location[1]].remove(item)
        self._requeue()
        for kind, target, status, *detail in record["st"]:
            if kind == "seg":
                self.segment_status[target] = status
            elif kind in {"div", "chute"}:
                self.node_status[target] = f"STUCK({detail[0]})" if status == "STUCK" else status


def refuse_other_formats(found) -> None:
    """Only the current replay format is read. An older file gets a message that says so."""
    if found == REPLAY_FORMAT:
        return
    if isinstance(found, str) and found in OLDER_REPLAY_FORMATS:
        raise ValueError(
            f"replay is in the older format {found}; this version reads {REPLAY_FORMAT} only "
            "(its footer is sealed into the hash chain). Run the episode again to record it in the current format"
        )
    raise ValueError("unsupported replay format")


def _header(records: list[dict]) -> dict:
    if not records or records[0].get("type") != "header":
        raise ValueError(f"replay must begin with an {REPLAY_FORMAT} header")
    refuse_other_formats(records[0].get("format"))
    return records[0]


def tick_record(records: list[dict], tick: int) -> dict:
    for record in records:
        if record["type"] == "tick" and record["t"] == tick:
            return record
    raise ValueError(f"tick {tick} is not recorded in this replay")


def state_at(records: list[dict], tick: int) -> Snapshot:
    header = _header(records)
    tick_record(records, tick)
    selected = None
    for index, record in enumerate(records):
        if record["type"] == "keyframe" and record["t"] <= tick:
            selected = index, record
    if selected is not None:
        index, frame = selected
        snapshot = Snapshot.restore(header, frame["state"])
        following = records[index + 1 :]
    else:
        snapshot = Snapshot.initial(header)
        following = records[1:]
    for record in following:
        if record["type"] == "tick" and record["t"] <= tick:
            snapshot.apply(record)
    return snapshot


def location_text(location: tuple[str, str, int]) -> str:
    kind, target, slot = location
    if kind == "bin":
        return f"bin {target}"
    return f"{target}[{slot}]" if kind == "seg" else f"queue {target}[{slot}]"


def glyph(values: list) -> str:
    return "h" if values[2] else "H" if values[3] == "H" else "E" if values[1] == "EXPRESS" else "."


def _line_point(start, end, index):
    """Random access to the integer Bresenham line, including its endpoints."""
    x, y = start
    dx, dy = abs(end[0] - x), abs(end[1] - y)
    sx, sy = (1 if x < end[0] else -1), (1 if y < end[1] else -1)
    if dx >= dy:
        return x + sx * index, y + sy * ((index * dy + dx // 2) // dx if dx else 0)
    return x + sx * ((index * dx + dy // 2) // dy), y + sy * index


def _line(start, end, bounds=None):
    """Clip in index space before rasterization; never walk invisible cells."""
    length = max(abs(end[0] - start[0]), abs(end[1] - start[1]))
    first, stop = 0, length + 1
    if bounds is not None:
        left, right, top, bottom = bounds
        for axis, lower, upper in ((0, left, right), (1, top, bottom)):
            sign = 1 if end[axis] >= start[axis] else -1
            low, high = (lower, upper) if sign == 1 else (-upper, -lower)

            def coordinate(index, sign=sign, axis=axis):
                return sign * _line_point(start, end, index)[axis]

            first = max(first, bisect_left(range(length + 1), low, key=coordinate))
            stop = min(stop, bisect_left(range(length + 1), high + 1, key=coordinate))
    for index in range(first, stop):
        yield _line_point(start, end, index)


def render(records: list[dict], tick: int, around: str | None = None) -> str:
    header = _header(records)
    snapshot = state_at(records, tick)
    nodes = {n["id"]: n for n in header["layout"]["nodes"]}
    segments = sorted(header["layout"]["segments"], key=lambda s: s["id"])
    point_count = sum(len(s.get("path") or (None, None)) for s in segments)
    if point_count > MAX_RENDER_PATH_POINTS:
        raise ValueError(f"render resource limit: path points exceed {MAX_RENDER_PATH_POINTS}")
    if around and around not in nodes:
        raise ValueError(f"unknown node {around!r}")
    # Cap the displayed grid while preserving the authoritative positions in the
    # text ledger. Explicit --around requests a fixed local viewport.
    all_xy = [n["xy"] for n in nodes.values()]
    all_xy += [point for s in segments for point in s.get("path", [])]
    min_x, max_x = min(p[0] for p in all_xy), max(p[0] for p in all_xy)
    min_y, max_y = min(p[1] for p in all_xy), max(p[1] for p in all_xy)
    scale = max(1, (max_x - min_x + 119) // 120, (max_y - min_y + 39) // 40) if not around else 1
    origin = nodes[around]["xy"] if around else [min_x, min_y]

    def project(point):
        return (point[0] - origin[0]) // scale, (point[1] - origin[1]) // scale

    bounds = (-18, 18, -8, 8) if around else (0, (max_x - min_x) // scale, 0, (max_y - min_y) // scale)
    left, right, top, bottom = bounds
    canvas = {}
    paths = {}
    drawn = 0

    def draw(point, character):
        nonlocal drawn
        if left <= point[0] <= right and top <= point[1] <= bottom:
            drawn += 1
            if drawn > MAX_RENDER_DRAWN_CELLS:
                raise ValueError(f"render resource limit: drawn cells exceed {MAX_RENDER_DRAWN_CELLS}")
            canvas[point] = character

    for segment in segments:
        points = segment.get("path") or [nodes[segment["from"]]["xy"], nodes[segment["to"]]["xy"]]
        edges, ends = [], []
        distance = 0
        for start, end in pairwise(points):
            a, b = project(start), project(end)
            edges.append((a, b, distance))
            distance += max(abs(b[0] - a[0]), abs(b[1] - a[1]))
            ends.append(distance)
            char = (
                "-"
                if a[1] == b[1]
                else "|"
                if a[0] == b[0]
                else "/"
                if (b[0] - a[0]) * (b[1] - a[1]) < 0
                else "\\"
            )
            marker = {"STOPPED": "s", "FAULTED": "!", "LOCKED_OUT": "X"}.get(
                snapshot.segment_status[segment["id"]], char
            )
            for point in _line(a, b, bounds):
                draw(point, marker)
        paths[segment["id"]] = edges, ends, distance
    for node in sorted(nodes.values(), key=lambda n: n["id"]):
        marker = {"INDUCT": "I", "MERGE": "M", "DIVERT": "D", "PASS": "+", "CHUTE": "C"}[node["kind"]]
        status = snapshot.node_status.get(node["id"], "OK")
        draw(project(node["xy"]), "!" if status != "OK" else marker)
    by_segment = {s["id"]: s for s in segments}
    for item, (kind, target, slot) in sorted(snapshot.locations.items()):
        if kind == "seg":
            edges, ends, distance = paths[target]
            index = (2 * slot + 1) * distance // (2 * by_segment[target]["length"])
            a, b, offset = edges[bisect_left(ends, index)]
            draw(_line_point(a, b, index - offset), glyph(snapshot.items[item]))
    lines = [f"{header['scenario_id']} after tick {tick}; grid scale={scale}"]
    if around:
        lines.append(f"Around {around} at {origin}")
    lines.extend(
        "".join(canvas.get((x, y), " ") for x in range(left, right + 1)).rstrip()
        for y in range(top, bottom + 1)
    )
    lines.append(
        "Nodes: "
        + "; ".join(f"{n['id']}={n['kind']}@{n['xy']}" for n in sorted(nodes.values(), key=lambda n: n["id"]))
    )
    lines.append("Belts:")
    for segment in segments:
        lines.append(
            f"  {segment['id']}: {segment['from']} -> {segment['to']} "
            f"{snapshot.segment_status[segment['id']]} tags={','.join(segment['tags']) or '-'}"
        )
    lines.append("Items:")
    for item, location in sorted(snapshot.locations.items()):
        lines.append(f"  item {item}: {location_text(location)} {glyph(snapshot.items[item])}")
    lines.append("Chutes:")
    for chute, items in sorted(snapshot.bins.items()):
        lines.append(f"  {chute}: {len(items)}/{nodes[chute]['capacity']} {snapshot.node_status[chute]}")
    for node, status in sorted(snapshot.node_status.items()):
        if status != "OK":
            lines.append(f"  {node}: {status}")
    lines.append(
        "Legend: h=hazmat H=heavy E=express .=standard (precedence h,H,E,.) "
        "I=induct M=merge D=divert +=pass C=chute s=stopped !=faulted/stuck/blocked X=locked"
    )
    lines.append("Overlaps share a grid cell; the item ledger gives exact belt slots.")
    return "\n".join(lines)


def _tick_facts(record: dict) -> list[str]:
    t = record["t"]
    lines = []
    for event in record["ev"]:
        lines.append(f"t={t} event: " + repr(dict(sorted(event.items()))))
    for item, source, destination, detail in record["tx"]:
        lines.append(f"t={t} item {item}: {source} -> {destination}; source {detail}")
    for item in record["mv"]:
        lines.append(f"t={t} item {item}: advanced one slot")
    for item, chute, outcome in record["dl"]:
        lines.append(f"t={t} item {item}: entered bin {chute}; {outcome}")
    for dest, truck, loaded in record["dep"]:
        lines.append(f"t={t} departure {dest} truck {truck}: {loaded}")
    for item in record["rf"]:
        lines.append(f"t={t} item {item}: REFUSED")
    for code, item, segment in record["vio"]:
        lines.append(f"t={t} {code}: item {item}, segment {segment}")
    for status in record["st"]:
        lines.append(f"t={t} status: {status}")
    for index, code, _body in record["act"]["rej"]:
        lines.append(f"t={t} action {index}: {code}")
    for note, anchor in record["note"]:
        lines.append(f"t={t} note: {note}; anchor={anchor}")
    return lines


def explain(
    records: list[dict], *, item: int | None = None, violation: int | None = None, tick: int | None = None
) -> str:
    header = _header(records)
    if tick is not None:
        record = tick_record(records, tick)
        snapshot = state_at(records, tick)
        return "\n".join(
            [
                f"{header['scenario_id']} tick {tick} (after all phases)",
                *_tick_facts(record),
                f"Active items: {len(snapshot.locations)}; accepted actions: {len(record['act']['ok'])}",
            ]
        )
    if violation is not None:
        violations = ((r, v) for r in records if r["type"] == "tick" for v in r["vio"])
        selected = next((pair for index, pair in enumerate(violations) if index == violation), None)
        if selected is None:
            raise ValueError(f"violation {violation} is not recorded (indices start at 0)")
        record, (code, affected, segment_id) = selected
        segment = next(s for s in header["layout"]["segments"] if s["id"] == segment_id)
        zone = next(z for z in header["layout"]["zones"] if z["id"] == segment["zone"])
        return "\n".join(
            [
                f"Violation {violation}: t={record['t']} {code}; item {affected}; segment {segment_id}",
                f"Zone: {zone['name']}; segment tags: {segment['tags']}",
                "Recorded tick context:",
                *_tick_facts(record),
            ]
        )
    if item is None:
        raise ValueError("select an item, violation or tick")
    snapshot = Snapshot.initial(header)
    lines = [f"{header['scenario_id']} item {item}"]
    found = False
    terminal = False
    waiting = None

    def flush_wait(end):
        nonlocal waiting
        if waiting is not None:
            start, location = waiting
            lines.append(f"t={start}..{end} wait at {location_text(location)}; no movement recorded")
            waiting = None

    last_tick = -1
    for record in records:
        if record["type"] != "tick":
            continue
        t = record["t"]
        last_tick = t
        before = snapshot.locations.get(item)
        snapshot.apply(record)
        after = snapshot.locations.get(item)
        for event in record["ev"]:
            if event["kind"] == "ARRIVAL" and event["item"] == item:
                found = True
                lines.append(
                    f"t={t} arrived at {event['dock']}; dest={event['dest']} "
                    f"prio={event['prio']} hazmat={event['hazmat']} weight={event['weight']}"
                )
        if before is not None and before == after:
            if waiting is None:
                waiting = (t, before)
        else:
            flush_wait(t - 1)
        for moved, source, destination, detail in record["tx"]:
            if moved == item:
                lines.append(f"t={t} {source} -> {destination}; source {detail}")
        if item in record["mv"]:
            lines.append(f"t={t} advanced to {location_text(after)}")
        for delivered, chute, outcome in record["dl"]:
            if delivered == item:
                lines.append(f"t={t} entered bin {chute}; {outcome}")
                terminal |= outcome == "MISSORTED"
        for dest, truck, loaded in record["dep"]:
            for departed, outcome in loaded:
                if departed == item:
                    description = (
                        "removed to manual handling"
                        if outcome == "MANUAL"
                        else f"departed {dest} truck {truck}"
                    )
                    lines.append(f"t={t} {outcome}; {description}")
                    terminal = True
        if item in record["rf"]:
            lines.append(f"t={t} REFUSED")
            terminal = True
        for code, affected, segment in record["vio"]:
            if affected == item:
                lines.append(f"t={t} {code} on {segment}")
    flush_wait(last_tick)
    if not found:
        raise ValueError(f"item {item} has no recorded arrival")
    if not terminal:
        footer = next((r for r in reversed(records) if r["type"] == "footer"), None)
        values = snapshot.items[item]
        eligible = any(
            truck["dest"] == values[0]
            and truck["index"] == values[4]
            and truck["departs_at"] < header["horizon"]
            for truck in header["trucks"]
        )
        outcome = "UNDELIVERED" if footer and eligible else "no final outcome recorded"
        lines.append(
            f"After tick {last_tick}: {outcome}; "
            f"location={location_text(snapshot.locations[item]) if item in snapshot.locations else 'gone'}"
        )
    return "\n".join(lines)
