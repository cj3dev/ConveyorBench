"""Uses an unseeded OS source, so two runs diverge (detected by the determinism re-run)."""

import os

from conveyorbench.sdk import Controller


class Flaky(Controller):
    def reset(self, info):
        self.exits = {node.id: node.default_exit for node in info.layout.nodes if node.kind == "DIVERT"}

    def step(self, obs):
        if os.urandom(1)[0] % 2 == 0 and obs.decisions:
            d = obs.decisions[0]
            return [{"op": "route", "item": d.item, "node": d.node, "exit": self.exits[d.node]}]
        return []
