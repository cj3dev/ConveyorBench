"""Published parameter ranges for the V0.1 SortHub families."""

from __future__ import annotations


def default_params(family: str, split: str) -> dict[str, tuple[int, int]]:
    """Return inclusive generator ranges from spec 03 section 4.2.

    The values are ranges, even where the documented shift value is fixed.  A
    generated scenario stores only the resolved integer values in provenance.
    """

    family = family.upper()
    if family not in {"NOMINAL", "SURGE", "DISRUPT"}:
        raise ValueError(f"unknown family: {family}")
    if split not in {"dev", "hidden-id", "hidden-shift"}:
        raise ValueError(f"unknown split: {split}")

    shifted = split == "hidden-shift"
    ranges = {
        "docks": (4, 4) if shifted else (2, 3),
        "diverters": (12, 16) if shifted else (6, 10),
        # The shift column says "up to 20" and retains the in-distribution lower bound.
        "destinations": (8, 20) if shifted else (8, 14),
        "main_length": (2, 5),
        "loop_length": (12, 40) if shifted else (12, 30),
        "express_lanes": (2, 3) if shifted else (1, 2),
        "light_duty": (0, 4) if shifted else (0, 2),
        "hazmat_per_mille": (20, 150) if shifted else (20, 80),
        "heavy_per_mille": (50, 200) if shifted else (50, 150),
        "express_per_mille": (100, 350) if shifted else (100, 250),
        "faults": ((1, 5) if shifted else (1, 3)) if family == "DISRUPT" else (0, 0),
        "maintenance": (0, 2) if family == "DISRUPT" else (0, 0),
        "truck_period": (600, 1200),
        # Total steady load per 1,000 ticks; the induction merge admits one/tick.
        "base_rate": (550, 750),
    }
    return ranges
