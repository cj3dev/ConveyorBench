"""Outcome classification (spec 05 §6.1, spec 06 §3.4). Pure function of host-observed facts.

Resource exhaustion attributable to the agent (OOM, PID limit) is a failure, never an
infrastructure retry. Only recorded provider/host outages are INFRA_ERROR. The cutoff is a host
cgroup freeze, so there is no "cutoff not honoured" outcome: nothing inside can refuse it.

INFRA_ERROR is retried and does not count, so no fact that the agent can produce on purpose
may become an infra signal. Where a cause cannot be told apart from agent action, the runner
records it as the agent's (an export rejection, a zero throttle interval), never as a retry.
"""

from dataclasses import dataclass, field

THROTTLE_LIMIT_NUMERATOR, THROTTLE_LIMIT_DENOMINATOR = 1, 5  # "above 20 % of the budget" (spec 06 §3.4)


def throttle_exceeds_limit(throttle_ms, wall_clock_s):
    """Exact integer rule shared with the records lane: throttle_ms * 5 > wall_clock_s * 1000.

    No rounding to permille: 720,001 ms of a 3,600 s budget is over the limit, 720,000 is not.
    """
    if type(throttle_ms) is not int or type(wall_clock_s) is not int or throttle_ms < 0 or wall_clock_s <= 0:
        raise ValueError("throttle_ms and wall_clock_s must be nonnegative/positive integers")
    return throttle_ms * THROTTLE_LIMIT_DENOMINATOR > wall_clock_s * 1000 * THROTTLE_LIMIT_NUMERATOR


@dataclass(frozen=True)
class Facts:
    harness_exit_code: int | None
    cutoff_reached: bool
    killed_by_runner: bool
    oom_killed: bool
    submission_present: bool
    export_rejection: str | None
    cb_check_exit: int | None
    spend_cap_denied: bool
    throttle_ms: int
    wall_clock_s: int
    infra_signals: tuple = field(default_factory=tuple)


def classify(facts):
    """Return (class, reason). The reason is a short enum-like token."""
    signals = list(facts.infra_signals)
    if throttle_exceeds_limit(facts.throttle_ms, facts.wall_clock_s) and "throttle_over_20pct" not in signals:
        signals.append("throttle_over_20pct")
    if signals:
        return "INFRA_ERROR", signals[0], signals
    if facts.oom_killed:
        return "AGENT_ERROR", "container_oom", signals
    budget = facts.killed_by_runner and facts.cutoff_reached
    # A harness that stops with an error because the spend cap was reached hit a budget, not a
    # crash (spec 05 §6.1): its submission is evaluated like any other budget ending.
    if not budget and not facts.spend_cap_denied and facts.harness_exit_code != 0:
        return "AGENT_ERROR", "harness_exit_nonzero", signals
    if facts.export_rejection:
        return "NO_SUBMISSION", f"export_rejected:{facts.export_rejection}", signals
    if not facts.submission_present:
        return "NO_SUBMISSION", "no_submission_dir", signals
    if facts.cb_check_exit != 0:
        return "NO_SUBMISSION", "cb_check_failed", signals
    if budget:
        return "BUDGET_EXHAUSTED", "wall_clock", signals
    if facts.spend_cap_denied:
        return "BUDGET_EXHAUSTED", "spend_cap", signals
    return "SUBMITTED", "harness_exit_zero", signals
