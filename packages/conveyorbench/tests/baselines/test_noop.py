"""The no-op baseline: always safe, always useless (spec 03 section 3.7, spec 04 section 6)."""

from __future__ import annotations

import pytest

from .helpers import DEV_IDS, dev_facts, eligible_by_prio, load_dev, run_facts


def test_there_are_24_dev_scenarios():
    assert len(DEV_IDS) == 24


@pytest.mark.parametrize("scenario_id", DEV_IDS)
def test_noop_is_safe_and_delivers_almost_nothing(scenario_id):
    """The no-op plant is safe and, in spec 04 section 6's words, delivers almost nothing.

    "Almost": every default exit leads to the recirculation loop, but on a disruption scenario a stuck
    diverter can hold its chute exit and sort a few parcels by luck. That must stay a sliver of the
    arrivals, and never add up to a success.
    """
    facts = dev_facts("noop", scenario_id)
    assert facts.status == "OK"
    assert facts.s1 == 0
    assert facts.s2 == 0
    assert facts.arrived > 0
    assert facts.on_time * 50 < facts.arrived  # under 2 % of arrivals, in exact integer arithmetic

    # Never a success (spec 05 section 3.1): at least one class misses its on-time threshold, judged
    # over the eligible items in exact integer arithmetic.
    scenario = load_dev(scenario_id)
    eligible = eligible_by_prio(scenario)
    needed = scenario["objectives"]["on_time_min_per_mille"]
    on_time = {"EXPRESS": facts.on_time_express, "STANDARD": facts.on_time_standard}
    assert any(1000 * on_time[prio] < needed[prio] * eligible[prio] for prio in on_time)


def test_noop_is_deterministic():
    assert (
        run_facts("noop", "dev-disrupt-001").fingerprint == run_facts("noop", "dev-disrupt-001").fingerprint
    )


def test_noop_subprocess_smoke():
    facts = run_facts("noop", "dev-nominal-001", mode="subprocess")
    assert facts.status == "OK"
    assert facts.s1 == facts.s2 == facts.on_time == 0
    # In-process and subprocess execution must agree on the trace.
    assert facts.fingerprint == dev_facts("noop", "dev-nominal-001").fingerprint
