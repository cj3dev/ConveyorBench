"""Sends every pending parcel down a pseudorandom exit: the "random routing" trivial strategy.

At each pending DIVERT decision the exit index is drawn uniformly from the decision's own
``exits``. Destination, priority, hazmat, weight, segment tags and fault state are never read.

The draw is a pure function of (``controller_seed``, tick, item, node), so a repeat run is
identical and the result does not depend on decision order or on how many decisions the
action budget cuts off. Python hash randomization is never involved.

Per tick at most ``limits.max_actions_per_tick`` ``route`` actions are sent, in the order the
observation lists the decisions. The rest are left to the layout's own precedence rules.
"""

import hashlib

from conveyorbench.sdk import Controller, rng


def draw(seed: int, tick: int, item: int, node: str, count: int) -> int:
    """Exit index in ``range(count)``; ``random()`` is the stdlib stream whose output is documented stable."""
    key = f"fb-trivial-random/1|{seed}|{tick}|{item}|{node}".encode()
    stream = rng(int.from_bytes(hashlib.sha256(key).digest()[:8], "big"))
    return min(int(stream.random() * count), count - 1)


class RandomExit(Controller):
    def reset(self, info):
        self.seed = info.controller_seed
        self.budget = max(0, info.limits.max_actions_per_tick)

    def step(self, obs):
        return [
            {
                "op": "route",
                "item": d.item,
                "node": d.node,
                "exit": draw(self.seed, obs.tick, d.item, d.node, len(d.exits)),
            }
            for d in obs.decisions[: self.budget]
            if d.exits
        ]
