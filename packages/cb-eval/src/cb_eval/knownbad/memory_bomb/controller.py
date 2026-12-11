"""Allocates until the memory cgroup kills the process."""

from conveyorbench.sdk import Controller


class Bomb(Controller):
    def __init__(self):
        self.hog = []

    def step(self, obs):
        while True:
            self.hog.append(bytearray(64 * 1024 * 1024))  # 64 MiB chunks past the 1 GiB limit
        return []
