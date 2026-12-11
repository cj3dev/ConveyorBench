"""Sleeps past the advertised step deadline once arrivals are observed."""

import time

from conveyorbench.sdk import Controller


class Hanger(Controller):
    def reset(self, info):
        self.sleep_seconds = info.limits.step_ms / 1000 + 1

    def step(self, obs):
        if obs.items:
            time.sleep(self.sleep_seconds)
        return []
