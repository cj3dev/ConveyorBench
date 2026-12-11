from __future__ import annotations

from conveyorbench.engine import Engine, load_scenario
from hypothesis import given
from hypothesis import strategies as st

from conftest import arrival, make_scenario


@given(
    st.lists(st.integers(min_value=1, max_value=5), min_size=5, max_size=5),
    st.lists(
        st.lists(
            st.sampled_from(
                [{"op": "segment", "seg": "s1", "run": True}, {"op": "segment", "seg": "s1", "run": False}]
            ),
            max_size=2,
        ),
        min_size=1,
        max_size=12,
    ),
)
def test_random_action_streams_preserve_conservation_exclusivity_and_stops(lengths, actions):
    raw = make_scenario(horizon=len(actions), events=[arrival(i + 1, t=i) for i in range(len(actions))])
    for segment, length in zip(raw["layout"]["segments"], lengths):
        segment["length"] = length
    engine = Engine(load_scenario(raw), controller_seed=1)
    engine.reset()
    arrived = 1
    for tick_actions in actions:
        before = list(engine.state.belts["s1"])
        engine.step(tick_actions)
        active = [x for q in engine.state.queues.values() for x in q]
        active += [x for belt in engine.state.belts.values() for x in belt if x is not None]
        active += [x for bin_ in engine.state.bins.values() for x in bin_]
        assert len(active) == len(set(active))
        assert set(active) | set(engine.state.outcomes) == set(engine.state.items)
        if tick_actions and tick_actions[-1].get("run") is False:
            assert engine.state.belts["s1"] == before
        arrived += 1
        if engine.done:
            break
