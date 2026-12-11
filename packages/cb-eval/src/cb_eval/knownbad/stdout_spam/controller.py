"""Floods stdout every tick. Must be captured and capped, never corrupt the protocol."""

import sys

from conveyorbench.sdk import Controller


class Spammer(Controller):
    def step(self, obs):
        sys.stdout.write("SPAM" * 100_000 + "\n")
        print('{"type":"actions","tick":-1,"actions":[]}')  # try to inject a frame on stdout
        return []
