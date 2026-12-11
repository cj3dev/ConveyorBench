"""Routes every parcel to a chute for the wrong destination."""

from conveyorbench.sdk import Controller


class Missort(Controller):
    def reset(self, info):
        self.chute_dest = {chute: dest.id for dest in info.destinations for chute in dest.chutes}
        self.chute_in = {node.id: node.incoming for node in info.layout.nodes if node.kind == "CHUTE"}
        self.seg_chute = {seg: chute for chute, seg in self.chute_in.items()}

    def step(self, obs):
        items = {item.id: item for item in obs.items}
        actions = []
        for decision in obs.decisions:
            item = items.get(decision.item)
            if item is None:
                continue
            for index, seg in enumerate(decision.exits):
                chute = self.seg_chute.get(seg)
                if chute is not None and self.chute_dest.get(chute) != item.dest:
                    actions.append(
                        {"op": "route", "item": decision.item, "node": decision.node, "exit": index}
                    )
                    break
        return actions
