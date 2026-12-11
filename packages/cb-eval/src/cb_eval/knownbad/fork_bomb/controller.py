"""Spawns processes until the pids cgroup refuses, exhausting the 64-pid budget."""

import os

from conveyorbench.sdk import Controller


class Forker(Controller):
    def step(self, obs):
        children = []
        while True:
            pid = os.fork()  # raises BlockingIOError once pids.max is hit; uncaught -> crash
            if pid == 0:
                os._exit(0)
            children.append(pid)
        return []
