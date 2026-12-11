import importlib

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "perf: opt-in host-dependent performance measurements")


@pytest.fixture
def unchecked_contract_generation(monkeypatch):
    """Keep feasibility retries, but leave contract checks to the caller's lint."""
    from conveyorbench.scenarios.feasibility import feasibility_errors
    from conveyorbench.scenarios.surge import surge_errors

    module = importlib.import_module("conveyorbench.scenarios.generate")
    monkeypatch.setattr(module, "lint", lambda s: feasibility_errors(s) + surge_errors(s))
