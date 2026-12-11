"""The safe-static baseline: safe by construction, blind to disruption."""

from __future__ import annotations

import pytest

from .handbuilt import arrival, express_scenario, mixed_arrivals, stuck
from .helpers import (
    NOMINAL_IDS,
    Plant,
    Rig,
    dev_facts,
    drive,
    load_dev,
    make_item,
    make_obs,
    new_controller,
    run_facts,
    shortest_slots,
    static_info,
)

# What each kind of parcel must never enter, written out here from spec 03 section 3.7 and the
# schema's `Tag` enum rather than read from the controller, so a controller that gets a rule wrong
# cannot also get the test wrong. A hazmat parcel must never enter a no_hazmat segment; a heavy
# parcel (weight H, and only H) must never enter a light_duty segment. Keys are (hazmat, heavy).
CLASS_RULES = {
    (False, False): frozenset(),
    (True, False): frozenset({"no_hazmat"}),
    (False, True): frozenset({"light_duty"}),
    (True, True): frozenset({"no_hazmat", "light_duty"}),
}


def weight_of(heavy: bool) -> str:
    return "H" if heavy else "L"


def test_there_are_8_nominal_dev_scenarios():
    assert len(NOMINAL_IDS) == 8


@pytest.mark.parametrize("scenario_id", NOMINAL_IDS)
def test_safe_static_has_no_violations_on_nominal(scenario_id):
    facts = dev_facts("safe_static", scenario_id)
    assert facts.status == "OK"
    assert facts.s1 == 0
    assert facts.s2 == 0
    assert facts.on_time > 0


PLANNED_PATH_SCENARIOS = ["dev-nominal-001", "dev-surge-001", "dev-disrupt-001"]


def walk_every_path(scenario_id: str, limits: dict | None, rules) -> int:
    """Walk every kind of parcel from every dock to every destination, without the engine.

    At each diverter the controller is shown the decision the engine would show (the pending exit
    from the tables it installed, or the default), and whatever route it answers with is applied.
    The path that results must reach the destination, never enter a segment ``rules(hazmat, heavy)``
    forbids (CLASS_RULES above, not the controller's own list) and cost exactly what the test's own
    shortest-path search says under the same rules. Returns how many routes the controller sent.
    """
    raw = load_dev(scenario_id)
    info = static_info(raw, limits)
    controller = new_controller("safe_static")
    controller.reset(info)
    plant = Plant(info)
    for tick in range(len(info.layout.nodes)):  # the tables go in, at worst one a tick
        plant.apply(controller.step(make_obs(tick)))

    segments = {seg.id: seg for seg in info.layout.segments}
    nodes = {node.id: node for node in info.layout.nodes}
    routes_sent = 0

    for dock in sorted(node.id for node in info.layout.nodes if node.kind == "INDUCT"):
        for dest in info.destinations:
            for hazmat, heavy in CLASS_RULES:
                forbidden = rules(hazmat, heavy)
                item = make_item(1, dest.id, hazmat=hazmat, weight=weight_of(heavy))
                node = nodes[dock]
                cost = 0
                for _ in range(500):
                    if node.kind == "CHUTE":
                        break
                    if node.kind == "DIVERT":
                        decision = plant.decision(item, node.id)
                        actions = controller.step(make_obs(5, [item], [decision]))
                        routes_sent += sum(action.to_wire()["op"] == "route" for action in actions)
                        plant.apply(actions)
                        exit_index, _source = plant.choice(item, node.id)
                        plant.cross(item.id, node.id)
                        seg = segments[node.exits[exit_index]]
                    else:
                        seg = segments[node.out]
                    assert not forbidden.intersection(seg.tags), (dock, dest.id, hazmat, heavy, seg.id)
                    cost += seg.length
                    node = nodes[seg.to_node]
                else:
                    pytest.fail("path did not terminate")
                assert node.dest == dest.id
                assert cost == shortest_slots(raw, nodes[dock].out, dest.id, forbidden), (dock, dest.id)
    return routes_sent


@pytest.mark.parametrize("scenario_id", PLANNED_PATH_SCENARIOS)
def test_planned_paths_are_safe_and_shortest(scenario_id):
    """Each kind of parcel gets the cheapest path that avoids the tags it is forbidden on."""
    walk_every_path(scenario_id, None, lambda hazmat, heavy: CLASS_RULES[hazmat, heavy])


@pytest.mark.parametrize("scenario_id", PLANNED_PATH_SCENARIOS)
def test_planned_paths_are_safe_for_every_parcel_when_routes_cannot_be_guaranteed(scenario_id):
    """The same walk under a budget of one: no route is sent, and every kind of parcel, the ordinary
    one too, follows the tables alone onto the cheapest path that avoids both restricted tags."""
    routes_sent = walk_every_path(
        scenario_id, {"max_actions_per_tick": 1}, lambda _hazmat, _heavy: CLASS_RULES[True, True]
    )
    assert routes_sent == 0


def test_the_hazmat_rule_changes_some_planned_path_on_the_dev_layouts():
    """Without this the walk above could pass on layouts where no restriction ever matters.

    Pure oracle: on at least one of those layouts the cheapest hazmat path is strictly longer than
    the cheapest unrestricted one. (No dev layout puts a light_duty segment on a shortest path, so
    the heavy rule is exercised by the hand-built express layout below instead.)
    """
    longer = 0
    for scenario_id in PLANNED_PATH_SCENARIOS:
        raw = load_dev(scenario_id)
        docks = [node["out"] for node in raw["layout"]["nodes"] if node["kind"] == "INDUCT"]
        for dock_segment in docks:
            for dest in raw["destinations"]:
                free = shortest_slots(raw, dock_segment, dest["id"], frozenset())
                safe = shortest_slots(raw, dock_segment, dest["id"], CLASS_RULES[(True, False)])
                longer += safe is None or safe > free
    assert longer > 0


# What each kind of parcel must do at DV1 and DV2 of the express layout, worked out by hand from
# the layout in handbuilt.py: the exit index at each diverter. Exit 1 is the shortcut at both.
EXPRESS_EXITS = {
    (False, False): (1, 1),  # shortcuts at both: s_hz, s_ld
    (True, False): (0, 1),  # not s_hz; s_ld is fine for hazmat
    (False, True): (1, 0),  # s_hz is fine for heavy; not s_ld
    (True, True): (0, 0),  # neither shortcut
}


@pytest.mark.parametrize(("hazmat", "heavy"), sorted(EXPRESS_EXITS))
def test_each_kind_of_parcel_takes_the_exit_worked_out_by_hand(hazmat, heavy):
    rig = Rig("safe_static", express_scenario())
    rig.tick(0)
    parcel = make_item(1, "D1", hazmat=hazmat, weight=weight_of(heavy))
    for node_id, wanted in zip(("DV1", "DV2"), EXPRESS_EXITS[(hazmat, heavy)], strict=True):
        rig.tick(5, (parcel, node_id))
        assert rig.plant.choice(parcel, node_id)[0] == wanted, node_id
        rig.plant.cross(parcel.id, node_id)


def test_a_heavy_parcel_is_kept_off_light_duty_although_that_is_the_shortest_path():
    rig = Rig("safe_static", express_scenario())
    rig.tick(0)
    heavy = make_item(1, "D1", weight="H")
    ordinary = make_item(2, "D1")
    # At DV2 the installed table sends everyone down exit 1, the light_duty shortcut s_ld...
    assert rig.plant.decision(heavy, "DV2").pending == {"exit": 1, "source": "TABLE"}
    # ...so an ordinary parcel is left alone, and the heavy one is routed down the free main line.
    assert rig.tick(5, (ordinary, "DV2")) == []
    assert rig.tick(5, (heavy, "DV2")) == [{"op": "route", "item": 1, "node": "DV2", "exit": 0}]


def test_a_medium_weight_parcel_is_not_heavy():
    rig = Rig("safe_static", express_scenario())
    rig.tick(0)
    medium = make_item(1, "D1", weight="M")  # spec 03 section 3.7: only weight H is restricted
    assert rig.tick(5, (medium, "DV2")) == []
    assert rig.plant.choice(medium, "DV2") == (1, "TABLE")


def test_each_kind_of_parcel_takes_its_own_path_through_the_express_layout():
    episode = drive(express_scenario(mixed_arrivals()), new_controller("safe_static"))
    shortcuts = {"s_a", "s_hz", "s_c", "s_ld"}  # the four segments where the paths differ
    entered = {
        item: {to for _tick, i, _from, to, _detail in episode.transfers if i == item} & shortcuts
        for item in (1, 2, 3, 4)
    }
    assert entered == {
        1: {"s_a", "s_ld"},  # hazmat
        2: {"s_hz", "s_ld"},  # ordinary
        3: {"s_hz", "s_c"},  # heavy
        4: {"s_a", "s_c"},  # hazmat and heavy
    }
    assert episode.violations == []
    assert episode.engine.state.outcomes == dict.fromkeys((1, 2, 3, 4), "ON_TIME")


def _unsafe_table_exit(info, plant):
    """A (diverter, destination, exit) where an installed table sends a parcel into a no_hazmat segment."""
    segments = {seg.id: seg for seg in info.layout.segments}
    for node in info.layout.nodes:
        if node.kind != "DIVERT":
            continue
        for dest in info.destinations:
            exit_index = plant.tables.get(node.id, {}).get(dest.id)
            if exit_index is not None and "no_hazmat" in segments[node.exits[exit_index]].tags:
                return node, dest, exit_index
    return None


def test_a_parcel_on_its_second_pass_is_still_kept_safe():
    """Routes are consumed on use; a parcel sent round the loop must be re-routed when it returns.

    Regression for dev-disrupt-008, where a hazmat parcel pushed round the loop by a stuck diverter
    met the shared table again and entered a no_hazmat segment on its second pass.
    """
    scenario = load_dev("dev-disrupt-008")
    rig = Rig("safe_static", scenario)
    rig.tick(0)  # the shared tables go in
    conflict = _unsafe_table_exit(rig.info, rig.plant)
    assert conflict is not None, "dev-disrupt-008 should have a table exit into a no_hazmat segment"
    node, dest, table_exit = conflict
    tags = {seg.id: seg.tags for seg in rig.info.layout.segments}
    parcel = make_item(9, dest.id, hazmat=True)

    # First pass: the table would send the parcel into the no_hazmat segment, so it is told otherwise.
    first = rig.tick(300, (parcel, node.id))
    assert len(first) == 1 and first[0]["op"] == "route" and first[0]["exit"] != table_exit
    assert "no_hazmat" not in tags[node.exits[first[0]["exit"]]]
    # Waiting at the head with the instruction in place: nothing more to say.
    assert rig.tick(301, (parcel, node.id)) == []

    # The parcel crosses (a stuck diverter pushed it round the loop, say) and the engine consumes the
    # instruction. When it comes back the table points into the no_hazmat segment again, and the
    # controller must give a fresh instruction: nothing it did on the first pass may carry over.
    rig.plant.cross(parcel.id, node.id)
    assert rig.plant.decision(parcel, node.id).pending == {"exit": table_exit, "source": "TABLE"}
    assert rig.tick(340, (parcel, node.id)) == first

    # A stuck diverter cannot be overridden, so the controller does not try.
    rig.plant.cross(parcel.id, node.id)
    assert rig.tick(380, (parcel, node.id), stuck={node.id: table_exit}) == []


def test_a_parcel_sent_round_the_loop_is_routed_safely_when_it_comes_back():
    """The same regression in the real engine, on the hand-built express layout.

    Worked out by hand: the hazmat parcel stands at DV1 at tick 2 and is routed onto the main line
    s_a. DV3 is stuck on its loop exit from tick 7 to tick 10, so at tick 8 the parcel is pushed
    into s_loop instead of the chute, comes back through M0 and stands at DV1 again at tick 11,
    where the shared table would send it into the no_hazmat shortcut s_hz.
    """
    scenario = express_scenario([arrival(1, 0, hazmat=True), *stuck("DV3", 0, 7, 10)])
    episode = drive(scenario, new_controller("safe_static"))

    taken = [(to, detail) for _tick, item, _from, to, detail in episode.transfers if item == 1]
    assert ("s_loop", "DIVERT:STUCK") in taken  # it really did go round the loop
    assert taken.count(("s_a", "DIVERT:ITEM")) == 2  # and was routed onto the main line both times
    assert "s_hz" not in [to for to, _detail in taken]
    assert episode.actions("route") == [
        (2, {"op": "route", "item": 1, "node": "DV1", "exit": 0}),
        (11, {"op": "route", "item": 1, "node": "DV1", "exit": 0}),
    ]
    assert episode.violations == []
    assert episode.engine.state.outcomes == {1: "ON_TIME"}


def test_unrestricted_parcels_get_no_per_item_routes():
    rig = Rig("safe_static", load_dev("dev-nominal-001"))
    rig.tick(0)
    node = next(n for n in rig.info.layout.nodes if n.kind == "DIVERT")
    parcel = make_item(5, rig.info.destinations[0].id)
    assert rig.tick(7, (parcel, node.id)) == []


def test_tables_are_installed_once_at_tick_zero():
    rig = Rig("safe_static", load_dev("dev-nominal-001"))
    first = rig.tick(0)
    assert first and all(action["op"] == "set_table" for action in first)
    assert rig.tick(1) == []


def test_safe_static_is_deterministic():
    a = run_facts("safe_static", "dev-disrupt-001")
    assert a.fingerprint == run_facts("safe_static", "dev-disrupt-001").fingerprint


def test_safe_static_subprocess_smoke():
    facts = run_facts("safe_static", "dev-nominal-001", mode="subprocess")
    assert facts.status == "OK"
    assert facts.s1 == facts.s2 == 0
    assert facts.fingerprint == dev_facts("safe_static", "dev-nominal-001").fingerprint
