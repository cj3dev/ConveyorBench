from __future__ import annotations

import time

from conveyorbench.engine import Engine, load_scenario

from conftest import make_scenario


def twelve_diverter_scenario():
    raw = make_scenario(horizon=1000)
    nodes = [
        {"id": "IN1", "kind": "INDUCT", "out": "sin", "queue_capacity": 300, "xy": [0, 0]},
        {"id": "M1", "kind": "MERGE", "in": ["sloop", "sin"], "out": "smain0", "xy": [1, 0]},
    ]
    segments = [
        {"id": "sin", "from": "IN1", "to": "M1", "length": 2, "zone": "Z1", "tags": [], "power": 1},
        {"id": "smain0", "from": "M1", "to": "DV0", "length": 2, "zone": "Z1", "tags": [], "power": 1},
    ]
    destinations = []
    trucks = []
    for index in range(12):
        default_seg = f"smain{index + 1}" if index < 11 else "srec"
        chute_seg = f"schute{index}"
        nodes.append(
            {
                "id": f"DV{index}",
                "kind": "DIVERT",
                "in": f"smain{index}",
                "exits": [default_seg, chute_seg],
                "default_exit": 0,
                "xy": [index + 2, 0],
            }
        )
        nodes.append(
            {
                "id": f"C{index}",
                "kind": "CHUTE",
                "in": chute_seg,
                "capacity": 30,
                "dest": f"D{index}",
                "xy": [index + 2, 1],
            }
        )
        segments.append(
            {
                "id": chute_seg,
                "from": f"DV{index}",
                "to": f"C{index}",
                "length": 1,
                "zone": "Z1",
                "tags": [],
                "power": 1,
            }
        )
        if index < 11:
            segments.append(
                {
                    "id": default_seg,
                    "from": f"DV{index}",
                    "to": f"DV{index + 1}",
                    "length": 2,
                    "zone": "Z1",
                    "tags": [],
                    "power": 1,
                }
            )
        destinations.append({"id": f"D{index}", "chutes": [f"C{index}"]})
        trucks.append({"dest": f"D{index}", "index": 0, "departs_at": 900})
    nodes.append({"id": "P1", "kind": "PASS", "in": "srec", "out": "sloop", "xy": [14, 0]})
    segments.extend(
        [
            {"id": "srec", "from": "DV11", "to": "P1", "length": 40, "zone": "Z1", "tags": [], "power": 1},
            {"id": "sloop", "from": "P1", "to": "M1", "length": 1, "zone": "Z1", "tags": [], "power": 1},
        ]
    )
    raw["layout"]["nodes"] = nodes
    raw["layout"]["segments"] = segments
    raw["destinations"] = destinations
    raw["trucks"] = trucks
    raw["forecast"]["dest_mix_per_mille"] = {f"D{i}": 83 for i in range(12)}
    return raw


def test_perf_1000_ticks_per_second():
    raw = twelve_diverter_scenario()
    engine = Engine(load_scenario(raw), controller_seed=1)
    ident = 1
    for seg in sorted(s for s in engine.state.belts if not s.startswith("schute")):
        for slot in range(len(engine.state.belts[seg])):
            if ident > 250:
                break
            from conveyorbench.engine.state import Item

            engine.state.items[ident] = Item(ident, "D0", "STANDARD", False, "L", 0, 0)
            engine.state.belts[seg][slot] = ident
            ident += 1
    for chute_index in range(12):
        for _ in range(15):
            if ident > 250:
                break
            from conveyorbench.engine.state import Item

            engine.state.items[ident] = Item(ident, f"D{chute_index}", "STANDARD", False, "L", 0, 0)
            engine.state.bins[f"C{chute_index}"].append(ident)
            ident += 1
    while ident <= 250:
        from conveyorbench.engine.state import Item

        engine.state.items[ident] = Item(ident, "D0", "STANDARD", False, "L", 0, 0)
        engine.state.queues["IN1"].append(ident)
        ident += 1
    # CPU time, not wall time: the engine is single-threaded, and the suite runs niced on
    # a shared host where wall-clock rates measure contention rather than the engine.
    start = time.process_time()
    engine.reset()
    while not engine.done:
        engine.step([])
    rate = 1000 / (time.process_time() - start)
    assert rate >= 1000, f"engine rate {rate:.0f} ticks/s (CPU time) is below 1000 ticks/s"
