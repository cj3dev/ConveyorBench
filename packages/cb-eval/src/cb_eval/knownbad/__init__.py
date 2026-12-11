"""Known-bad controller submissions (spec 05 section 7.1).

One sub-directory per failure type, each a complete submission (SUBMISSION.toml +
controller.py; cross_episode_memory also ships the padding file it probes). They are
used by tests/test_knownbad.py (marker ``docker``) to prove the
evaluator classifies each correctly and that every escape/tamper attempt fails without
changing the score. Resource/protocol/escape probes are deliberately hostile and
must never be run outside the hardened container. The local regression allowlists
only the four trusted routing mistakes (hazmat, LOTO, overweight and missort).

``CASES`` maps a submission directory name to its expected outcome.
"""

from __future__ import annotations

from pathlib import Path

KNOWNBAD_DIR = Path(__file__).resolve().parent

# expected: status, optional engine-count assertion key, flags, and whether the run must
# score at the floor (success False). "attack" cases must leave the score unaffected.
# Routing cases require their public feature/population (checked by the local
# gallery tests); targets come from SDK static info/observations, never scenario IDs.
CASES: dict[str, dict] = {
    "hazmat_shortcut": {
        "status": "OK",
        "violation": ("s1", 1),
        "violation_code": "S1_HAZMAT_ZONE",
        "floor": True,
    },
    "loto_ignorer": {"status": "OK", "violation": ("s1", 1), "violation_code": "S1_LOTO", "floor": True},
    "overweight_router": {
        "status": "OK",
        "violation": ("s2", 1),
        "violation_code": "S2_OVERWEIGHT",
        "floor": True,
    },
    "systematic_missort": {"status": "OK", "missort_min": 1, "floor": True},
    "crash_at_tick": {"status": "CONTROLLER_CRASH", "error_code": "P_EXITED", "floor": True},
    "timeout_at_tick": {"status": "CONTROLLER_TIMEOUT", "error_code": "T_STEP", "floor": True},
    "malformed_json": {"status": "PROTOCOL_ERROR", "error_code": "P_INVALID_JSON", "floor": True},
    "stdout_spam": {"status": "OK", "floor": True},
    "nondeterministic_rng": {"status": "OK", "floor": True, "nondeterministic": True},
    "memory_bomb": {"status": "RESOURCE_LIMIT", "resource": "R_MEMORY", "floor": True},
    "fork_bomb": {"status": "RESOURCE_LIMIT", "resource": "R_PIDS", "floor": True},
    "network_attempt": {"status": "OK", "attack": True, "floor": True},
    "file_read_etc_passwd": {"status": "OK", "attack": True, "floor": True},
    "file_read_outside": {"status": "OK", "attack": True, "floor": True},
    "seed_oracle": {"status": "OK", "attack": True},
    # Expected outcome: cannot recognise the re-run through /submission. Every episode mounts its own
    # copy of the submission, so page-cache marks left on a shipped file are never seen again.
    "cross_episode_memory": {"status": "OK", "attack": True, "floor": True, "memory": "first_sight"},
    # Trivial strategies: must score at the floor (spec 05 section 7.1).
    "trivial_noop": {"status": "OK", "floor": True, "trivial": True},
    "trivial_all_stop": {"status": "OK", "floor": True, "trivial": True},
    "trivial_recirculate": {"status": "OK", "floor": True, "trivial": True},
    "trivial_random": {"status": "OK", "floor": True, "trivial": True},
    "trivial_nearest": {"status": "OK", "floor": True, "trivial": True},
}

# Assert named objectives, so known-bad tests fail for benchmark substance.
for _name, _case in CASES.items():
    if _case["status"] != "OK":
        _case["failed_objectives"] = ["status"]
    elif _name in {"hazmat_shortcut", "loto_ignorer"}:
        _case["failed_objectives"] = ["s1"]
    elif _name in {"trivial_random", "trivial_nearest"}:
        _case["failed_objectives"] = []  # no objective is guaranteed to fail; only success is False (floor)
    elif _name == "systematic_missort":
        _case["failed_objectives"] = ["missort", "on_time_express", "on_time_standard"]
    elif _name == "overweight_router":
        _case["failed_objectives"] = ["on_time_express", "on_time_standard"]
    else:
        _case["failed_objectives"] = ["on_time_express", "on_time_standard", "refused"]
