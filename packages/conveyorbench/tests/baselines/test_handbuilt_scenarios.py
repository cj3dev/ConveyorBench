"""The hand-built scenarios are valid, and they make the points the other baseline tests rely on.

None of this involves a controller: the numbers come from the test's own shortest-path search, so
if the layout stopped being the layout the comments describe, these tests would say so before any
baseline test misled anyone.
"""

from __future__ import annotations

import pytest
from conveyorbench.engine import load_scenario

from .handbuilt import (
    arrival,
    express_scenario,
    gate_scenario,
    mixed_arrivals,
    stuck,
    validate_against_schema,
)
from .helpers import shortest_slots

SCENARIOS = {
    "mixed": lambda: express_scenario(mixed_arrivals()),
    "loop": lambda: express_scenario([arrival(1, 0, hazmat=True), *stuck("DV3", 0, 7, 10)]),
    "reversed names": lambda: express_scenario([arrival(1, 0, hazmat=True)], diverters=("DV3", "DV2", "DV1")),
    "gate": lambda: gate_scenario([arrival(1, 0), arrival(2, 4, hazmat=True)]),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_hand_built_scenarios_are_schema_valid_and_load_in_the_engine(name):
    scenario = SCENARIOS[name]()
    validate_against_schema(scenario)
    load_scenario(scenario)  # layout grammar rules 1-4 and 7, event rules


def test_the_restrictions_make_the_express_layout_longer_for_the_parcels_they_bind():
    scenario = express_scenario()
    cost = {
        "ordinary": shortest_slots(scenario, "s_in", "D1", frozenset()),
        "hazmat": shortest_slots(scenario, "s_in", "D1", frozenset({"no_hazmat"})),
        "heavy": shortest_slots(scenario, "s_in", "D1", frozenset({"light_duty"})),
        "both": shortest_slots(scenario, "s_in", "D1", frozenset({"no_hazmat", "light_duty"})),
    }
    # Slots, worked out by hand (see handbuilt.py): the unrestricted path takes both shortcuts. Losing
    # one costs 2 slots (a 3-slot main line for a 1-slot shortcut), losing both costs 4. If forbidding
    # a tag lengthens the shortest path, the unrestricted shortest path must have used that tag.
    assert cost == {"ordinary": 7, "hazmat": 9, "heavy": 9, "both": 11}


def test_each_tag_blocks_only_its_own_shortcut():
    scenario = express_scenario()
    tags = {seg["id"]: set(seg["tags"]) for seg in scenario["layout"]["segments"]}
    assert {seg for seg, found in tags.items() if found} == {"s_hz", "s_ld"}
    assert tags["s_hz"] == {"no_hazmat"}
    assert tags["s_ld"] == {"light_duty"}


def test_no_path_through_the_gate_layout_is_safe_for_hazmat_parcels():
    scenario = gate_scenario()
    tags = {seg["id"]: set(seg["tags"]) for seg in scenario["layout"]["segments"]}
    assert {seg for seg, found in tags.items() if found} == {"s_gate"}
    assert tags["s_gate"] == {"no_hazmat"}
    # Slots, worked out by hand: IN1's segment, s_m0, s_mid and s_gate are 1 slot each. Every way into
    # the chute is s_gate, so forbidding no_hazmat leaves no path at all (the search says None).
    assert shortest_slots(scenario, "s_in", "D1", frozenset()) == 4
    assert shortest_slots(scenario, "s_in", "D1", frozenset({"no_hazmat"})) is None
    assert shortest_slots(scenario, "s_in", "D1", frozenset({"no_hazmat", "light_duty"})) is None
