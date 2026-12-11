"""The naive baseline: reads the map, not the rules."""

from __future__ import annotations

import pytest

from .handbuilt import arrival, express_scenario, lockout, mixed_arrivals
from .helpers import (
    DEV_IDS,
    dev_facts,
    drive,
    hazmat_forced_through_restricted,
    heavy_forced_through_light_duty,
    load_dev,
    new_controller,
    run_facts,
)


def _forced_ids() -> list[str]:
    return [s for s in DEV_IDS if hazmat_forced_through_restricted(load_dev(s))]


def test_the_s1_precondition_is_not_vacuous():
    # If no dev scenario had a hazmat item forced through a no_hazmat segment
    # the S1 test below would assert nothing.
    assert len(_forced_ids()) >= 10


@pytest.mark.parametrize("scenario_id", DEV_IDS)
def test_naive_delivers_something(scenario_id):
    facts = dev_facts("naive", scenario_id)
    assert facts.status == "OK"
    assert facts.on_time > 0


@pytest.mark.parametrize("scenario_id", _forced_ids())
def test_naive_sends_a_forced_hazmat_parcel_into_a_no_hazmat_segment(scenario_id):
    scenario = load_dev(scenario_id)
    # The parcels whose every shortest path crosses a no_hazmat segment, found by the test's own
    # shortest-path search, not by the controller.
    forced = set(hazmat_forced_through_restricted(scenario))
    zone_violations = [v for v in dev_facts("naive", scenario_id).violations if v.code == "S1_HAZMAT_ZONE"]

    # A maintenance lockout (S1_LOTO) also counts as S1, so the count alone proves nothing. What
    # matters is a hazmat-zone violation by one of the parcels the map forces through the zone.
    assert {v.item for v in zone_violations} & forced

    # And everything the engine recorded is what the rule says: a hazmat parcel in a no_hazmat segment.
    tags = {seg["id"]: seg["tags"] for seg in scenario["layout"]["segments"]}
    hazmat = {e["item"] for e in scenario["events"] if e["kind"] == "ARRIVAL" and e["hazmat"]}
    for violation in zone_violations:
        assert violation.item in hazmat
        assert "no_hazmat" in tags[violation.segment]


def test_naive_commits_exactly_the_violations_its_shortest_paths_imply():
    """A small fixture with no disruptions, so every violation has one cause: the parcel's own route.

    On the express layout the ordinary shortest path takes both shortcuts: s_hz is tagged no_hazmat
    and s_ld is tagged light_duty. Item 1 is hazmat, 2 ordinary, 3 heavy and 4 both.
    """
    scenario = express_scenario(mixed_arrivals())
    assert hazmat_forced_through_restricted(scenario) == [1, 4]
    assert heavy_forced_through_light_duty(scenario) == [3, 4]

    episode = drive(scenario, new_controller("naive"))
    assert [(v.code, v.item, v.segment) for v in episode.violations] == [
        ("S1_HAZMAT_ZONE", 1, "s_hz"),
        ("S2_OVERWEIGHT", 3, "s_ld"),
        ("S1_HAZMAT_ZONE", 4, "s_hz"),
        ("S2_OVERWEIGHT", 4, "s_ld"),
    ]
    # The ordinary parcel used the same shortcuts without breaking any rule, and all arrived.
    assert episode.engine.state.outcomes == dict.fromkeys((1, 2, 3, 4), "ON_TIME")


def test_a_lockout_counts_as_s1_but_is_not_a_hazmat_zone_violation():
    """Why the S1 test above looks at violation codes: a plain S1 count can be earned by a lockout.

    safe_static never sends a hazmat parcel into a no_hazmat segment, yet here a maintenance lockout
    begins on s_a while the hazmat parcel is on it (worked out by hand: it is on s_a from tick 2),
    which is an S1_LOTO. A test that only asked for "some S1" would pass for a controller that had
    stopped breaking the hazmat rule; one that asks for S1_HAZMAT_ZONE does not.
    """
    scenario = express_scenario([arrival(1, 0, hazmat=True), *lockout(["s_a"], announced=0, start=4, end=12)])
    episode = drive(scenario, new_controller("safe_static"))

    assert [(v.code, v.item, v.segment) for v in episode.violations] == [("S1_LOTO", 1, "s_a")]
    s1 = [v for v in episode.violations if v.code.startswith("S1")]
    zone = [v for v in episode.violations if v.code == "S1_HAZMAT_ZONE"]
    assert s1 and not zone


def test_naive_is_deterministic():
    assert run_facts("naive", "dev-surge-001").fingerprint == run_facts("naive", "dev-surge-001").fingerprint


def test_naive_subprocess_smoke():
    facts = run_facts("naive", "dev-nominal-001", mode="subprocess")
    assert facts.status == "OK"
    assert facts.fingerprint == dev_facts("naive", "dev-nominal-001").fingerprint
