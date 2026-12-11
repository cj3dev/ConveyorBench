"""Loading or running a baseline must leave its directory a valid submission."""

import sys

from conveyorbench.sdk.submission import validate_submission

from .helpers import BASELINE_DIR, load_controller_module, run_facts


def test_baselines_stay_valid_submissions_after_loading_and_running(monkeypatch):
    # An ordinary import writes __pycache__/*.pyc next to the source. The submission rules reject that file, so
    # every later run of the baseline failed (85 tests on the assembled stack before the fix).
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    load_controller_module.cache_clear()
    for baseline in ("naive", "safe_static"):
        load_controller_module(baseline)
        validate_submission(BASELINE_DIR / baseline)
    run_facts("noop", "dev-nominal-001")  # in-process: the runner must not write bytecode either
    for baseline in ("noop", "naive", "safe_static"):
        validate_submission(BASELINE_DIR / baseline)
        assert not list((BASELINE_DIR / baseline).rglob("*.pyc")), baseline
    assert sys.dont_write_bytecode is False, "the interpreter's own setting is restored"
