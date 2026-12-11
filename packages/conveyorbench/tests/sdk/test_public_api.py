import types


def test_sdk_is_only_controller_api():
    import conveyorbench
    from conveyorbench.sdk import Controller, ops, rng
    from conveyorbench.sdk.types import Observation

    assert Controller and ops and Observation
    assert rng(7).randrange(1000) == 331
    from conveyorbench import rng as engine_rng

    assert type(engine_rng) is types.ModuleType
    assert not hasattr(conveyorbench, "Controller")
    assert not hasattr(conveyorbench, "types")
