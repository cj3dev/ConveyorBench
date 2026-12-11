"""Round 3: streaming re-simulation. Every replay a legitimate in-budget controller can produce (spec 04 sections
7-8: <= 10,000 actions/tick, <= 250,000 actions and 64 MiB of action messages per episode, <= 8 MiB of rejected
bodies) is accepted, and scoring memory does not grow with the replay length."""

import gzip
import json
import tracemalloc

import pytest
from cb_validator.canon import canonical_bytes
from cb_validator.score import score_file
from cb_validator.sim import simulate_iter
from cbv_helpers import assert_valid, wide_scenario

EPISODE_ACTIONS = 250_000
EPISODE_ACTION_BYTES = 64 * 2 ** 20
N_DEST = 20
REJECTED_PER_TICK, REJECTED_TICKS = 3, 2900          # 8,700 rejected ~1 KB bodies: just over the 8 MiB budget


def _plan(horizon):
    """Per-tick action lists: every tick re-sets the full 20-entry table (the 'chatty' controller pattern) and
    re-asserts every segment, then 3 rejected ~1 KB bodies; totals sized to the episode budgets."""
    table = {f"D{i}": i for i in range(N_DEST)}
    accepted = [{"op": "set_table", "node": "DV1", "table": table}] * 50 + [
        {"op": "segment", "seg": s, "run": True} for s in ["s0"] + [f"e{i}" for i in range(16)]]
    junk = {"op": "teleport", "pad": "x" * 980}
    rejected_total = REJECTED_PER_TICK * min(REJECTED_TICKS, horizon)
    per_tick_ok, extra = divmod(round(EPISODE_ACTIONS * horizon / 3600) - rejected_total, horizon)

    def acts(t):
        n_ok = per_tick_ok + (1 if t < extra else 0)
        ok = (accepted * (n_ok // len(accepted) + 1))[:n_ok]
        return ok + ([junk] * REJECTED_PER_TICK if t < REJECTED_TICKS else [])
    return acts


def _write(tmp_path, horizon):
    scn = wide_scenario(horizon=horizon, n_dest=N_DEST)
    acts = _plan(horizon)
    n_actions = sum(len(acts(t)) for t in range(horizon))
    msg_bytes = sum(len(canonical_bytes(acts(t))) for t in range(horizon))
    path = tmp_path / f"wide-{horizon}.cbr.jsonl.gz"
    size = 0
    with gzip.open(path, "wb", compresslevel=1) as f:
        for rec in simulate_iter(scn, acts, controller_name="chatty"):
            line = json.dumps(rec, separators=(",", ":")).encode() + b"\n"
            size += len(line)
            f.write(line)
    return scn, path, {"actions": n_actions, "msg_bytes": msg_bytes, "replay_bytes": size}


@pytest.fixture(scope="module")
def worst(tmp_path_factory):
    return _write(tmp_path_factory.mktemp("stream"), 3600)


def test_in_budget_worst_case_replay_is_accepted(worst):
    scn, path, info = worst
    # the generated episode is within every spec 04 budget, and larger than the round-2 per-file cost budget
    assert info["actions"] == EPISODE_ACTIONS
    assert info["msg_bytes"] < EPISODE_ACTION_BYTES
    assert info["replay_bytes"] > 40 * 10 ** 6
    res = score_file(scn, path)
    assert_valid("Result", res)
    assert res["validator_errors"] == [], res["validator_errors"][:5]
    assert res["status"] == "OK" and res["controller"] == "chatty"
    assert res["counts"]["api_errors_total"] == REJECTED_PER_TICK * REJECTED_TICKS == res["api_errors"]["E_UNKNOWN_OP"]
    assert 0 < res["counts"]["unverifiable_rejections"] < 500   # bodies past the 8 MiB budget are null
    assert res["counts"]["arrived"] == 40 and res["success"] is True


def test_scoring_memory_is_bounded_and_independent_of_replay_length(worst, monkeypatch):
    """One traced scoring run of the worst case. The peak over its first 900 ticks (a short replay) is compared
    with the peak over the remaining 2,700 (4x longer): streaming means no growth with the number of ticks."""
    from cb_validator import resim
    scn, path, _ = worst
    real_iter = resim.iter_replay
    peaks = []

    def phased(*a, **k):
        for rec in real_iter(*a, **k):
            if rec.get("type") == "tick" and rec.get("t") == 900:
                peaks.append(tracemalloc.get_traced_memory()[1])
                tracemalloc.reset_peak()
            yield rec

    monkeypatch.setattr(resim, "iter_replay", phased)
    tracemalloc.start()
    try:
        res = score_file(scn, path)
        peaks.append(tracemalloc.get_traced_memory()[1])
    finally:
        tracemalloc.stop()
    assert res["validator_errors"] == []
    short_peak, long_peak = peaks
    print(f"tracemalloc peak MiB: first 900 ticks {short_peak / 2 ** 20:.1f}, "
          f"remaining 2700 ticks {long_peak / 2 ** 20:.1f}")
    assert max(peaks) < 256 * 2 ** 20, peaks
    assert long_peak < 1.25 * short_peak + 4 * 2 ** 20, peaks
