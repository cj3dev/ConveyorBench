"""Both table-installing baselines must respect ``limits.max_actions_per_tick``.

The engine counts every action in a tick's list, valid or not, and rejects everything past the limit
with E_TOO_MANY_ACTIONS; nothing is retried (spec 04 section 7.1). A controller that sends all its
tables in one tick therefore loses most of them under a small limit, and the diverters whose tables
were dropped quietly run on their defaults.

These tests pin the repaired behaviour, and the part that must not change: at the default limit of
10,000 both baselines send exactly what they sent before, so calibration results stay put.

safe_static needs one more rule. A diverter shows at most one parcel at its head per tick, so a tick
needs at most one route per diverter. With at least that many actions a tick every restricted parcel is
guaranteed its route; with fewer, a route could be dropped while the shared table (which sends parcels
down the shortcuts) stays active, and a hazmat or heavy parcel would enter a restricted segment. So
below that budget safe_static sends no routes at all and installs tables that are safe for every parcel.
"""

from __future__ import annotations

import pytest
from conveyorbench.sdk import ops

from .handbuilt import arrival, express_scenario, gate_scenario, mixed_arrivals
from .helpers import Rig, drive, load_dev, make_item, make_obs, new_controller, static_info

BASELINES = ["naive", "safe_static"]
DEFAULT_BUDGET = 10_000
ONE = {"max_actions_per_tick": 1}


def table(node: str, exit_index: int = 1) -> dict:
    """The wire form of a table for the express layout; by default the shared one (exit 1 is the shortcut)."""
    return {"op": "set_table", "node": node, "table": {"D1": exit_index}}


def safe_table(node: str) -> dict:
    """The table safe for every parcel at ``node`` (hand-worked in handbuilt.py): main line, then the chute."""
    return table(node, {"DV1": 0, "DV2": 0, "DV3": 1}[node])


def route(item: int, node: str, exit_index: int) -> dict:
    return {"op": "route", "item": item, "node": node, "exit": exit_index}


# ---------------------------------------------------------------------------
# What the baselines sent before the budget was respected: the oracle for "unchanged at the default"
# ---------------------------------------------------------------------------


def prefix_naive_step(controller, obs) -> list:
    """naive's ``step`` as it was: every table at tick 0, nothing after."""
    if obs.tick != 0:
        return []
    return [ops.SetTable(node=node, table=table) for node, table in sorted(controller.tables.items())]


def prefix_safe_static_step(controller, obs) -> list:
    """safe_static's ``step`` as it was: every table at tick 0, then a route whenever the exit is unsafe."""
    actions = []
    if obs.tick == 0:
        actions.extend(
            ops.SetTable(node=node, table=table) for node, table in sorted(controller.tables.items())
        )
    if obs.decisions:
        items = {item.id: item for item in obs.items}
        for decision in obs.decisions:
            item = items[decision.item]
            if not (item.hazmat or item.weight == "H"):
                continue
            if decision.pending["source"] == "STUCK":
                continue
            wanted = controller.safe_exit(item, decision.node)
            if decision.pending["exit"] != wanted:
                actions.append(ops.Route(item=item.id, node=decision.node, exit=wanted))
    return actions


PREFIX_STEPS = {"naive": prefix_naive_step, "safe_static": prefix_safe_static_step}


class Shadowed:
    """Plays the controller under test and checks every answer against the pre-fix logic."""

    def __init__(self, baseline: str) -> None:
        self.real = new_controller(baseline)
        self.oracle = PREFIX_STEPS[baseline]
        self.mismatches: list[int] = []

    def reset(self, info) -> None:
        self.real.reset(info)

    def step(self, obs) -> list:
        actions = self.real.step(obs)
        expected = self.oracle(self.real, obs)
        if [a.to_wire() for a in actions] != [a.to_wire() for a in expected]:
            self.mismatches.append(obs.tick)
        return actions


# ---------------------------------------------------------------------------
# Unchanged at the default limit
# ---------------------------------------------------------------------------

# Recorded from the baselines before the budget fix, on the express layout with one parcel of each kind.
RECORDED_STREAMS = {
    "naive": [(0, table("DV1")), (0, table("DV2")), (0, table("DV3"))],
    "safe_static": [
        (0, table("DV1")),
        (0, table("DV2")),
        (0, table("DV3")),
        (2, route(1, "DV1", 0)),
        (24, route(3, "DV2", 0)),
        (32, route(4, "DV1", 0)),
        (36, route(4, "DV2", 0)),
    ],
}


@pytest.mark.parametrize("baseline", BASELINES)
def test_the_default_budget_sends_the_recorded_stream_on_the_express_layout(baseline):
    episode = drive(express_scenario(mixed_arrivals()), new_controller(baseline))
    stream = [(tick, action) for tick, batch in episode.emitted for action in batch]
    assert stream == RECORDED_STREAMS[baseline]


@pytest.mark.parametrize(
    ("baseline", "scenario_id", "ticks", "min_routes"),
    [
        ("naive", "dev-nominal-001", 60, 0),
        # Two dev scenarios with restricted parcels, over the whole horizon (disrupt-008 has the stuck
        # diverter that sends a hazmat parcel round the loop).
        ("safe_static", "dev-surge-002", None, 1),
        ("safe_static", "dev-disrupt-008", None, 1),
    ],
)
def test_the_default_budget_sends_exactly_what_the_pre_fix_baseline_sent(
    baseline, scenario_id, ticks, min_routes
):
    shadow = Shadowed(baseline)
    episode = drive(load_dev(scenario_id), shadow, ticks=ticks)
    assert shadow.mismatches == []
    # The comparison is not vacuous: tables at tick 0 only, and real per-parcel routes after (the
    # recorded stream above pins the exact routes on the hand-built layout).
    assert {tick for tick, _ in episode.actions("set_table")} == {0}
    assert len(episode.actions("route")) >= min_routes


# ---------------------------------------------------------------------------
# Tables spread over as many ticks as the budget needs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("baseline", BASELINES)
@pytest.mark.parametrize("budget", [1, 2, 3, 7, 10, 11, DEFAULT_BUDGET])
def test_tables_go_out_in_node_order_and_within_the_budget(baseline, budget):
    info = static_info(load_dev("dev-nominal-001"), limits={"max_actions_per_tick": budget})
    controller = new_controller(baseline)
    controller.reset(info)

    # One set_table per diverter in node-id order: the batch the baselines used to send at tick 0.
    everything = [a.to_wire() for a in prefix_naive_step(controller, make_obs(0))]
    assert len(everything) >= 5  # enough tables that the small budgets below need several ticks
    packed = [everything[start : start + budget] for start in range(0, len(everything), budget)]

    ticks = len(everything) + 2
    sent = [[a.to_wire() for a in controller.step(make_obs(tick))] for tick in range(ticks)]

    assert all(len(batch) <= budget for batch in sent)
    assert sent == packed + [[]] * (ticks - len(packed))  # fewest ticks possible, then silence


@pytest.mark.parametrize("baseline", BASELINES)
def test_a_budget_of_one_loses_no_table_on_a_dev_layout(baseline):
    scenario = load_dev("dev-nominal-001")  # ten diverters: nine of the ten tables used to be dropped
    controller = new_controller(baseline)
    tight = drive(scenario, controller, limits=ONE, ticks=150)

    assert tight.rejections == []  # before the fix: E_TOO_MANY_ACTIONS for all but the first table
    assert all(len(batch) <= 1 for _tick, batch in tight.emitted)
    # Every table the controller planned is in the engine, as planned (safe_static plans different
    # tables under a budget of one than under the default, so the plan, not an unlimited run, is the
    # reference; the paths those tables make are checked against the test's own search elsewhere).
    assert len(tight.engine.state.tables) >= 5
    assert tight.engine.state.tables == controller.tables


@pytest.mark.parametrize("baseline", BASELINES)
def test_parcels_are_delivered_while_the_tables_arrive_one_per_tick(baseline):
    # The three tables arrive at ticks 0, 1 and 2. Before the fix only DV1's survived, so the
    # parcels followed the default exits round the loop and were never delivered.
    episode = drive(express_scenario([arrival(1, 5), arrival(2, 15)]), new_controller(baseline), limits=ONE)
    assert episode.rejections == []
    assert episode.engine.state.outcomes == {1: "ON_TIME", 2: "ON_TIME"}


# ---------------------------------------------------------------------------
# safe_static: routes while one per diverter is guaranteed to fit, safe tables when it is not
# ---------------------------------------------------------------------------

# The express layout has three diverters, so three actions a tick is the least that guarantees every
# restricted parcel its route.
THREE = {"max_actions_per_tick": 3}


def test_overlapping_heads_under_a_budget_of_one_cause_no_violation():
    """The case the independent re-review found: two restricted parcels at diverter heads in one tick.

    A heavy parcel (item 1, arrives at tick 0) and a hazmat parcel (item 2, tick 2), one action per
    tick. With the shared table sending parcels down the shortcuts, item 1 takes s_hz (allowed for a
    heavy parcel) and reaches DV2's head at tick 4, the very tick item 2 reaches DV1's: two routes
    needed, one action fits. Item 2 got none, crossed on DV1's table and was recorded as
    S1_HAZMAT_ZONE on s_hz. A budget of one cannot guarantee a route per parcel, so the tables
    themselves must be safe for every parcel.

    Worked out by hand: the tables for DV1, DV2 and DV3 go out at ticks 0, 1 and 2. Both parcels take
    the main line (s_a and s_c are 3 slots each), so item 1 crosses DV1 at tick 2, DV2 at tick 6 and
    DV3 at tick 10, and item 2, two ticks behind, crosses them at ticks 4, 8 and 12.
    """
    scenario = express_scenario([arrival(1, 0, weight="H"), arrival(2, 2, hazmat=True)])
    episode = drive(scenario, new_controller("safe_static"), limits=ONE)

    assert episode.rejections == []
    assert episode.violations == []  # before the fix: S1_HAZMAT_ZONE, item 2 on s_hz, tick 4
    crossed = {(item, source): (tick, target) for tick, item, source, target, _how in episode.transfers}
    diverter_inputs = ("s_m0", "s_b", "s_d")  # the input segments of DV1, DV2, DV3
    assert [crossed[1, seg] for seg in diverter_inputs] == [(2, "s_a"), (6, "s_c"), (10, "s_chute")]
    assert [crossed[2, seg] for seg in diverter_inputs] == [(4, "s_a"), (8, "s_c"), (12, "s_chute")]
    assert episode.engine.state.outcomes == {1: "ON_TIME", 2: "ON_TIME"}


@pytest.mark.parametrize(
    ("budget", "routes_fit"),
    [(1, False), (2, False), (3, True), (4, True), (DEFAULT_BUDGET, True)],
)
def test_routes_are_planned_exactly_when_one_per_diverter_fits(budget, routes_fit):
    rig = Rig("safe_static", express_scenario(), {"max_actions_per_tick": budget})
    for tick in range(3):  # three tables take at most three ticks, whatever the budget
        rig.tick(tick)
    hazmat = make_item(7, "D1", hazmat=True)
    # Where routes are planned DV1's shared table points a hazmat parcel at the no_hazmat shortcut, so
    # it needs a route; where they are not, DV1's table is already safe and there is nothing to send.
    assert rig.tick(3, (hazmat, "DV1")) == ([route(7, "DV1", 0)] if routes_fit else [])
    assert rig.plant.choice(hazmat, "DV1") == ((0, "ITEM") if routes_fit else (0, "TABLE"))


def test_overlapping_heads_need_no_route_when_the_tables_are_safe_for_every_parcel():
    rig = Rig("safe_static", express_scenario(), ONE)
    assert [rig.tick(tick) for tick in range(4)] == [
        [safe_table("DV1")],
        [safe_table("DV2")],
        [safe_table("DV3")],
        [],
    ]
    heavy = make_item(1, "D1", weight="H")
    hazmat = make_item(2, "D1", hazmat=True)
    # The two stand at DV2's and DV1's heads in the same tick: two routes would be needed, one fits.
    assert rig.tick(4, (heavy, "DV2"), (hazmat, "DV1")) == []
    assert rig.plant.choice(heavy, "DV2") == (0, "TABLE")  # s_c, the main line, not the light_duty shortcut
    assert rig.plant.choice(hazmat, "DV1") == (0, "TABLE")  # s_a, the main line, not the no_hazmat shortcut


@pytest.mark.parametrize(
    "kind",
    [{}, {"hazmat": True}, {"weight": "H"}, {"hazmat": True, "weight": "H"}],
    ids=["ordinary", "hazmat", "heavy", "both"],
)
def test_every_kind_of_parcel_takes_the_main_line_when_routes_cannot_be_guaranteed(kind):
    """Safe for every parcel means the same path for every parcel: the ordinary one gives up its shortcuts."""
    rig = Rig("safe_static", express_scenario(), ONE)
    for tick in range(3):
        rig.tick(tick)
    parcel = make_item(1, "D1", **kind)
    chosen = []
    for tick, node in enumerate(("DV1", "DV2", "DV3"), start=3):
        assert rig.tick(tick, (parcel, node)) == []  # no route, whatever the parcel
        chosen.append(rig.plant.choice(parcel, node))
        rig.plant.cross(parcel.id, node)
    assert chosen == [(0, "TABLE"), (0, "TABLE"), (1, "TABLE")]


def test_safe_static_stays_safe_and_delivers_everything_under_a_budget_of_one():
    episode = drive(express_scenario(mixed_arrivals()), new_controller("safe_static"), limits=ONE)
    assert episode.rejections == []
    assert episode.actions("route") == []
    assert all(len(batch) <= 1 for _tick, batch in episode.emitted)
    assert episode.violations == []
    assert episode.engine.state.outcomes == dict.fromkeys((1, 2, 3, 4), "ON_TIME")


def test_a_late_table_is_still_safe_for_the_parcel_standing_under_it():
    # Diverters numbered against the flow: the first one on the line sorts last, so with a budget of
    # one its table arrives at tick 2, the very tick the hazmat parcel stands at its head. The tables
    # are safe for every parcel, so landing late cannot send it anywhere it must not go. (DV1 is now
    # the last diverter on the line and DV3 the first.)
    scenario = express_scenario([arrival(1, 0, hazmat=True)], diverters=("DV3", "DV2", "DV1"))
    episode = drive(scenario, new_controller("safe_static"), limits=ONE)

    assert episode.actions("set_table") == [(0, table("DV1", 1)), (1, table("DV2", 0)), (2, table("DV3", 0))]
    assert episode.actions("route") == []
    assert episode.violations == []
    assert episode.engine.state.outcomes == {1: "ON_TIME"}


def test_a_destination_without_a_safe_path_is_left_to_recirculate_when_routes_cannot_be_guaranteed():
    """The cost of the safe tables, and the clause for a destination no table can serve safely.

    On the gate layout the only way to D1 is through s_gate, tagged no_hazmat, so no path is safe for
    every parcel and the safe tables have no entry for D1 at either diverter. Nothing is installed:
    every parcel stays on the default exit, which is the loop, and nothing is delivered. With one
    action per diverter the same layout delivers the ordinary parcel through the gate and keeps only
    the hazmat parcel on the loop, with a route at each pass.
    """
    scenario = gate_scenario([arrival(1, 0), arrival(2, 4, hazmat=True)])

    tight = drive(scenario, new_controller("safe_static"), limits=ONE)
    assert tight.actions("set_table") == [] and tight.actions("route") == []
    assert tight.violations == []
    assert tight.engine.state.outcomes == {1: "UNDELIVERED", 2: "UNDELIVERED"}
    assert not {"s_mid", "s_gate"} & {target for _tick, _item, _src, target, _how in tight.transfers}

    roomy = drive(scenario, new_controller("safe_static"), limits={"max_actions_per_tick": 2})
    assert roomy.violations == []
    assert roomy.engine.state.outcomes == {1: "ON_TIME", 2: "UNDELIVERED"}
    assert {item for _tick, item, _src, target, _how in roomy.transfers if target == "s_gate"} == {1}


def test_with_one_action_per_diverter_every_route_fits_in_the_same_tick():
    # The worst case the rule allows for: a restricted parcel at every diverter's head at once. On tick 0,
    # before any table is in, all three need a route (the tables about to be sent would misroute the
    # hazmat and the heavy parcel, and DV3's default exit is the loop), and three actions are enough.
    rig = Rig("safe_static", express_scenario(), THREE)
    hazmat = make_item(1, "D1", hazmat=True)
    heavy = make_item(2, "D1", weight="H")
    both = make_item(3, "D1", hazmat=True, weight="H")
    assert rig.tick(0, (hazmat, "DV1"), (heavy, "DV2"), (both, "DV3")) == [
        route(1, "DV1", 0),
        route(2, "DV2", 0),
        route(3, "DV3", 1),
    ]
    for item, node in ((hazmat, "DV1"), (heavy, "DV2"), (both, "DV3")):
        rig.plant.cross(item.id, node)
    assert rig.tick(1) == [table("DV1"), table("DV2"), table("DV3")]  # the tables had to wait one tick


def test_a_route_is_served_before_a_table_install():
    # Not reachable in the engine today (nothing stands at a head on tick 0), but the controller does not
    # rely on that: a hazmat parcel at DV1's head before any table is in would be sent into s_hz by the
    # table about to go out, so it gets a route, and the route has priority over the tables.
    rig = Rig("safe_static", express_scenario(), THREE)
    hazmat = make_item(7, "D1", hazmat=True)
    assert rig.tick(0, (hazmat, "DV1")) == [table("DV1"), table("DV2"), route(7, "DV1", 0)]
    rig.plant.cross(7, "DV1")
    assert rig.tick(1) == [table("DV3")]  # the table that did not fit waits one tick


def test_a_table_still_waiting_to_be_sent_counts_as_a_threat_to_the_parcel_under_it():
    rig = Rig("safe_static", express_scenario(), THREE)
    hazmat = make_item(7, "D1", hazmat=True)
    both = make_item(8, "D1", hazmat=True, weight="H")
    # Two routes on tick 0 leave room for DV1's table only; DV2's and DV3's wait.
    assert rig.tick(0, (hazmat, "DV1"), (both, "DV3")) == [
        table("DV1"),
        route(7, "DV1", 0),
        route(8, "DV3", 1),
    ]
    rig.plant.cross(7, "DV1")
    rig.plant.cross(8, "DV3")

    heavy = make_item(9, "D1", weight="H")
    # DV2 has no table yet, so the engine shows the default exit 0, which is where a heavy parcel belongs...
    assert rig.plant.decision(heavy, "DV2").pending == {"exit": 0, "source": "DEFAULT"}
    # ...but the table about to be sent for DV2 would send it to exit 1, the light_duty shortcut, so the
    # controller pins the safe exit with a route.
    assert rig.tick(1, (heavy, "DV2")) == [table("DV2"), table("DV3"), route(9, "DV2", 0)]
    assert rig.plant.choice(heavy, "DV2") == (0, "ITEM")


def test_a_batch_never_exceeds_the_budget_even_for_a_fuller_observation_than_the_engine_shows():
    # Routes are only planned when one per diverter fits, so this cannot happen against the engine;
    # the cut to the budget is a safeguard, and the engine would drop (and count) the excess.
    rig = Rig("safe_static", express_scenario(), THREE)
    rig.tick(0)
    crowd = [(make_item(item, "D1", hazmat=True), "DV1") for item in range(1, 6)]
    assert rig.tick(1, *crowd) == [route(item, "DV1", 0) for item in (1, 2, 3)]
