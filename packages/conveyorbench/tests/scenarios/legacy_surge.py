"""Reconstruct pinned pre-feedback draws without weakening current contracts."""

from contextlib import contextmanager
from unittest.mock import patch

from conveyorbench.scenarios import demand


@contextmanager
def legacy_surge():
    with (
        patch.object(
            demand,
            "surge_budget",
            lambda capacity, base: min(capacity - 8, 80) if base < 625 else capacity - 8,
        ),
        patch.object(demand, "surge_window_count", lambda rng: rng.randint(1, 2)),
        patch.object(demand, "surge_docks", lambda rng, docks: []),
        patch.object(demand, "surge_destination_mix", lambda mix, *args: mix),
    ):
        yield
