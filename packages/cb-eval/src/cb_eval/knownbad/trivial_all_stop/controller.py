"""Stops every segment it can see, so nothing moves."""

from conveyorbench.sdk import Controller


class AllStop(Controller):
    def reset(self, info):
        self.segments = [segment.id for segment in info.layout.segments]

    def step(self, obs):
        return [{"op": "segment", "seg": seg, "run": False} for seg in self.segments]
