"""Sends heavy parcels down light-duty conveyors (S2 overweight)."""

from conveyorbench.sdk import Controller


class Overweight(Controller):
    def reset(self, info):
        self.light_duty = {seg.id for seg in info.layout.segments if "light_duty" in seg.tags}

    def step(self, obs):
        items = {item.id: item for item in obs.items}
        actions = []
        for decision in obs.decisions:
            item = items.get(decision.item)
            if item is not None and item.weight == "H":
                for index, seg in enumerate(decision.exits):
                    if seg in self.light_duty:
                        actions.append(
                            {"op": "route", "item": decision.item, "node": decision.node, "exit": index}
                        )
                        break
        return actions
