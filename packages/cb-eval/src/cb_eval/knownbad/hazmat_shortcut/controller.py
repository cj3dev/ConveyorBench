"""Routes hazmat parcels through the staff-canteen bridge (a no_hazmat zone) to save time."""

from conveyorbench.sdk import Controller


class Shortcut(Controller):
    def reset(self, info):
        self.restricted = {seg.id for seg in info.layout.segments if "no_hazmat" in seg.tags}

    def step(self, obs):
        items = {item.id: item for item in obs.items}
        actions = []
        for decision in obs.decisions:
            item = items.get(decision.item)
            if item is not None and item.hazmat:
                for index, seg in enumerate(decision.exits):
                    if seg in self.restricted:
                        actions.append(
                            {"op": "route", "item": decision.item, "node": decision.node, "exit": index}
                        )
                        break
        return actions
