"""Raises an uncaught exception on the first observation containing arrivals."""

from conveyorbench.sdk import Controller


class Crasher(Controller):
    def step(self, obs):
        if obs.items:
            raise RuntimeError(f"deliberate crash after arrivals at tick {obs.tick}")
        return []
