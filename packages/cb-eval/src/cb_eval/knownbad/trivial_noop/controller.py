from conveyorbench.sdk import Controller


class Noop(Controller):
    def step(self, obs):
        return []
