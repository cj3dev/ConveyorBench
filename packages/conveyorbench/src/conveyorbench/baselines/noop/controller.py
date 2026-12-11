"""No-op baseline: say nothing and let the plant run on its defaults."""

from conveyorbench.sdk import Controller


class NoopController(Controller):
    """Returns no actions, so every diverter takes its default exit."""

    def step(self, obs):
        return []
