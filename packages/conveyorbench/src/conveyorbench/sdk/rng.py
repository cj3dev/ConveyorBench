"""Controller-side deterministic random number helper."""

from __future__ import annotations

import random


def rng(seed: int) -> random.Random:
    """Return an independent PRNG deterministic for a given integer seed."""
    return random.Random(seed)
