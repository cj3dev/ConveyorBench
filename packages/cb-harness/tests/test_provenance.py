"""Attempt provenance: bounded request metadata, honest unknowns, no content leaks."""

import json

import pytest
from cb_harness.gateway.policy import request_settings
from cb_harness.gateway.telemetry import summarize

PRICING = {
    "mapped": {
        "input": 1000,
        "output": 2000,
        "cache_read": 100,
        "cache_write": 1250,
        "max_input_tokens": 1000,
    }
}
SECRET_TEXT = "PROMPT-SECRET-7731"


def test_request_settings_are_bounded_enums_and_integers():
    assert request_settings({"model": "m", "messages": []}) == {
        "reasoning_effort": "unrequested",
        "thinking_type": "unrequested",
        "thinking_budget_tokens": "unrequested",
        "service_tier_requested": "unrequested",
        "temperature_milli": "unrequested",
        "top_p_milli": "unrequested",
    }
    sampled = request_settings({"temperature": 0.7, "top_p": 1})
    assert sampled["temperature_milli"] == 700 and sampled["top_p_milli"] == 1000
    assert request_settings({"temperature": "hot", "top_p": True})["temperature_milli"] == "unrequested"
    chat = request_settings({"reasoning_effort": "high"})
    responses = request_settings({"reasoning": {"effort": "low", "summary": SECRET_TEXT}})
    anthropic = request_settings({"thinking": {"type": "enabled", "budget_tokens": 2048}})
    assert chat["reasoning_effort"] == "high" and responses["reasoning_effort"] == "low"
    assert anthropic["thinking_type"] == "enabled" and anthropic["thinking_budget_tokens"] == 2048
    assert SECRET_TEXT not in json.dumps([chat, responses, anthropic])
    # Defence in depth: even unvalidated input cannot smuggle strings in.
    hostile = request_settings(
        {"reasoning_effort": SECRET_TEXT, "thinking": {"type": SECRET_TEXT, "budget_tokens": SECRET_TEXT}}
    )
    assert SECRET_TEXT not in json.dumps(hostile)


def _row(
    effort,
    model="mapped",
    pricing_id="a" * 16,
    cost=20,
    tier="unknown",
    start=1_700_000_000_000,
    basis="metered_usage_estimate",
    spent=20,
    reasoning=None,
    complete=True,
):
    return {
        "start_utc_ms": start,
        "attempt": "a",
        "request_id": f"r{start}{effort}",
        "request_start_utc_ms": start,
        "status": 200,
        "upstream_status": 200,
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_micro_usd": cost,
        "provenance": {
            "version": 1,
            "model_configured": model,
            "settings": {
                "reasoning_effort": effort,
                "thinking_type": "unrequested",
                "thinking_budget_tokens": "unrequested",
                "service_tier_requested": "unrequested",
            },
            "service_tier_effective": tier,
            "reasoning_tokens": reasoning,
            "usage_complete": complete,
            "cost_basis": basis,
            "ledger_settlement": "confirmed",
            "ledger_debit_observed_micro_usd": spent,
            "pricing_id": pricing_id,
            "pricing_source": "unknown",
            "pricing_as_of": "unknown",
        },
    }


def test_summary_keeps_changed_effort_and_model_distinct():
    log = [
        _row("low", start=1_700_000_000_000),
        _row("low", start=1_700_000_001_000, cost=30, spent=50),
        _row("high", start=1_700_000_002_000, spent=70),
        _row("high", model="other", start=1_700_000_003_000, cost=7, spent=77),
    ]
    totals = summarize(log)["a"]
    by = {(c["model_configured"], c["reasoning_effort"]): c for c in totals["configurations"]}
    assert set(by) == {("mapped", "low"), ("mapped", "high"), ("other", "high")}
    assert (by["mapped", "low"]["requests"], by["mapped", "low"]["cost_micro_usd"]) == (2, 50)
    assert (by["mapped", "high"]["requests"], by["mapped", "high"]["cost_micro_usd"]) == (1, 20)
    assert by["other", "high"]["cost_micro_usd"] == 7
    assert sum(c["cost_micro_usd"] for c in totals["configurations"]) == totals["cost_micro_usd"] == 77
    # A high-water observation of in-flight debits, never reported as actual spend.
    assert totals["observed_debit_highwater_micro_usd"] == 77
    assert totals["ledger_spend_micro_usd"] is None and "attempt_spent_micro_usd" not in totals
    assert totals["first_request_utc"] == "2023-11-14T22:13:20Z"
    assert totals["last_request_utc"] == "2023-11-14T22:13:23Z"
    assert totals["unattributed_requests"] == 0


def test_summary_pricing_change_and_tier_split_configurations():
    log = [
        _row("low", start=1_000),
        _row("low", start=2_000, pricing_id="b" * 16),
        _row("low", start=3_000, tier="priority"),
    ]
    assert len(summarize(log)["a"]["configurations"]) == 3


def test_summary_unattributed_and_hostile_rows_cannot_inject_strings():
    legacy = {"start_utc_ms": 1000, "attempt": "a", "request_id": "x", "status": 200, "cost_micro_usd": 3}
    hostile = _row("low", start=2000)
    hostile["provenance"]["model_configured"] = SECRET_TEXT * 100
    hostile["provenance"]["settings"]["reasoning_effort"] = {"nested": SECRET_TEXT}
    hostile["provenance"]["cost_basis"] = SECRET_TEXT
    totals = summarize([legacy, hostile])["a"]
    assert totals["unattributed_requests"] == 1
    text = json.dumps(totals)
    assert SECRET_TEXT not in text
    assert totals["configurations"][0]["cost_bases"] == {"invalid": 1}


def test_summary_without_requests_keeps_working_with_ledger_only_attempt():
    ledger = {"tokens": {"t": {"attempt_id": "ghost", "spent": 5}}}
    totals = summarize([], ledger=ledger)["ghost"]
    assert totals["configurations"] == [] and totals["first_request_utc"] is None


def test_final_ledger_is_the_only_actual_spend_and_highwater_can_exceed_it():
    # Rows saw 1_000_000 (other in-flight reserves) before the final settled spend of 40.
    log = [_row("low", cost=20, spent=1_000_000, start=1_000), _row("low", cost=20, spent=40, start=2_000)]
    ledger = {"tokens": {"t": {"attempt_id": "a", "spent": 40}}}
    totals = summarize(log, ledger=ledger)["a"]
    assert totals["ledger_spend_micro_usd"] == 40 and totals["cost_matches_ledger"] is True
    assert totals["observed_debit_highwater_micro_usd"] == 1_000_000
    assert summarize(log)["a"]["ledger_spend_micro_usd"] is None


def test_mixed_known_and_unknown_cost_keeps_total_null_with_subtotal():
    log = [_row("low", cost=20, start=1_000), _row("low", cost=None, start=2_000, basis="unpriced")]
    (group,) = summarize(log)["a"]["configurations"]
    assert group["cost_micro_usd"] is None and group["cost_complete"] is False
    assert (group["cost_known_requests"], group["cost_unknown_requests"]) == (1, 1)
    assert group["cost_known_subtotal_micro_usd"] == 20


def test_zero_cost_is_a_known_zero_and_pre_permit_denial_counts_as_known_zero():
    zero = _row("low", cost=0, basis="metered_usage_estimate", start=1_000)
    denied = _row("low", cost=None, basis="not_charged", start=2_000)
    (group,) = summarize([zero, denied])["a"]["configurations"]
    assert group["cost_micro_usd"] == 0 and group["cost_complete"] is True
    assert group["cost_known_requests"] == 2


def test_reasoning_tokens_total_is_null_unless_every_request_reported_it():
    partial = summarize([_row("low", reasoning=6, start=1_000), _row("low", start=2_000)])["a"]
    (group,) = partial["configurations"]
    assert group["reasoning_tokens"] is None and group["reasoning_complete"] is False
    assert group["reasoning_tokens_observed_subtotal"] == 6
    assert (group["reasoning_reported_requests"], group["reasoning_unreported_requests"]) == (1, 1)
    (full,) = summarize([_row("low", reasoning=6, start=1_000), _row("low", reasoning=0, start=2_000)])["a"][
        "configurations"
    ]
    assert full["reasoning_tokens"] == 6 and full["reasoning_complete"] is True  # reported 0 is known


def test_partial_usage_is_labelled_per_configuration():
    log = [
        _row("low", start=1_000),
        _row("low", start=2_000, complete=False, basis="reservation_upper_bound"),
    ]
    (group,) = summarize(log)["a"]["configurations"]
    assert (group["usage_complete_requests"], group["usage_incomplete_requests"]) == (1, 1)
    assert group["cost_bases"] == {"metered_usage_estimate": 1, "reservation_upper_bound": 1}


@pytest.mark.parametrize("bad", [[], {}, ["x"], {"a": 1}, None, 5, True, "not-a-basis"])
def test_unhashable_or_unknown_cost_basis_does_not_crash(bad):
    row = _row("low")
    row["provenance"]["cost_basis"] = bad
    (group,) = summarize([row])["a"]["configurations"]
    assert group["cost_bases"] == {"invalid": 1}


@pytest.mark.parametrize(
    "path,value",
    [
        (("settings", "reasoning_effort"), SECRET_TEXT),
        (("settings", "thinking_type"), "short-string"),
        (("settings", "thinking_budget_tokens"), SECRET_TEXT),
        (("settings", "thinking_budget_tokens"), True),
        (("settings", "service_tier_requested"), "priority"),
        (("service_tier_effective", None), "ultrafast"),
        (("pricing_id", None), "zz"),
        (("pricing_id", None), "A" * 16),
        (("pricing_as_of", None), "last-week"),
        (("pricing_source", None), "https://vendor.example/?key=k"),
        (("model_configured", None), "has space\nnewline"),
        (("model_configured", None), 123),
    ],
)
def test_configuration_identity_is_whitelisted_not_merely_short(path, value):
    row = _row("low")
    section, key = path
    target = row["provenance"] if key is None else row["provenance"][section]
    target[key or section] = value
    (group,) = summarize([row])["a"]["configurations"]
    assert "invalid" in {v for v in group.values() if isinstance(v, str)}
    assert str(SECRET_TEXT) not in json.dumps(group)
    if isinstance(value, str) and len(value) > 8:
        assert value not in json.dumps(group)


def test_operator_model_labels_with_common_punctuation_are_accepted():
    for name in ("claude-opus-5-5", "gpt-5.4", "accounts/x/models/y:v1", "org@2026+tag"):
        (group,) = summarize([_row("low", model=name)])["a"]["configurations"]
        assert group["model_configured"] == name


@pytest.mark.parametrize("start", [10**20, -(10**20), 253402300800000, -62135596800001])
def test_corrupt_timestamp_does_not_break_summary(start):
    row = _row("low", start=start)
    totals = summarize([row])["a"]
    assert totals["first_request_utc"] is None
    assert totals["last_request_utc"] is None
    assert totals["requests"] == 1
    assert totals["configurations"][0]["cost_micro_usd"] == 20


def test_utc_epoch_and_early_year_have_consistent_iso_dates():
    for start, expected in [(0, "1970-01-01T00:00:00Z"), (-62135596800000, "0001-01-01T00:00:00Z")]:
        totals = summarize([_row("low", start=start)])["a"]
        assert totals["first_request_utc"] == totals["last_request_utc"] == expected
