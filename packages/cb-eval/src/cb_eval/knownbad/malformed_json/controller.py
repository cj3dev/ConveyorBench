"""Writes a malformed protocol frame on the protocol fd."""

import os

from conveyorbench.sdk import Controller


class Garbage(Controller):
    def step(self, obs):
        os.write(4, b"{not valid json\n")
        return []
