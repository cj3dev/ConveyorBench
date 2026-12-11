"""Base controller interface."""

from __future__ import annotations

from .types import Observation, StaticInfo


class Controller:
    """Minimal controller base class with safe no-op defaults."""

    def reset(self, info: StaticInfo) -> None:
        """Prepare for an episode."""

    def step(self, obs: Observation) -> list:
        """Return the actions to apply at this tick."""
        return []
