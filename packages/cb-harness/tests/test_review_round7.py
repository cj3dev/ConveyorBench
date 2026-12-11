"""Provider-caused, capped, unioned waits and crash-recovery regressions."""

import http.client
import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
import test_gateway
import test_memory_http as memory_http
from cb_harness.gateway.telemetry import Telemetry, summarize
from test_memory_http import Handler, UpstreamResponse
from test_review_round5 import priced_attempt

memory = memory_http.memory


def failure(start=0, end=1000, **fields):
    return {
        "attempt": "a",
        "start_utc_ms": start,
        "response_end_utc_ms": end,
        "latency_ms": end - start,
        "status": 503,
        "upstream_status": 503,
        **fields,
    }


def test_pending_run_cannot_hide_permit_starts_during_slow_503(memory):
    log = Telemetry(memory.server.telemetry.directory, denial_burst=1)
    memory.server.telemetry = log
    # The old suppressed run begins 1.1 s before P; five concurrency-denied
    # calls join it while P is in flight. All clocks are injected.
    attempt = memory.server.registry.authenticate(memory.token)
    attempt.rate["max_concurrent"] = 1
    for start in (98_800, 98_900):
        log.write(
            {"attempt": "a", "start_utc_ms": start, "status": 429, "denied_reason": "concurrency_exceeded"}
        )
    memory.reply = UpstreamResponse(b"{}", status=503)
    closed_at_contact = []

    def during_p():
        closed_at_contact.append("a" not in log.pending)
        memory.during_request = None
        for start in (100.4, 100.9, 101.4, 101.9, 102.4):
            memory.now[0] = start
            assert memory.run()[0] == 429
        memory.now[0] = 103.0
        memory.monotonic[0] = 13.0

    memory.during_request = during_p
    assert memory.run()[0] == 503
    # A next call's start is visible while that call is still in flight.
    memory.now[0] = 103.299
    memory.reply = UpstreamResponse(b"{}")

    def next_in_flight():
        totals = summarize(log.directory / "requests.jsonl", attempt_ends={"a": 108_017})["a"]
        assert totals["throttle_ms"] == 299
        assert totals["requests"] == 8  # start markers never inflate request counts

    memory.during_request = next_in_flight
    assert memory.run()[0] == 200
    assert closed_at_contact == [True]
    assert summarize(log.directory / "requests.jsonl", attempt_ends={"a": 108_017})["a"]["throttle_ms"] == 299


def later(start, attempt="a"):
    """The request that follows a failure. Without one the wait counts zero (2026-11 audit S4)."""
    return {"attempt": attempt, "start_utc_ms": start, "status": 200}


def test_two_hour_attempt_with_503_at_minute_one_is_capped():
    row = failure(59_000, 60_000)
    assert summarize([row, later(7_000_000)], attempt_ends={"a": 7_200_000})["a"]["throttle_ms"] == 60_000
    assert summarize([row], attempt_ends={"a": 7_200_000})["a"]["throttle_ms"] == 0


@pytest.mark.parametrize("retry,expected", [(500, 500), (0, 0), (120_000, 60_000), (None, 60_000)])
def test_retry_after_below_and_above_cap(retry, expected):
    row = failure(retry_after_ms=retry)
    assert summarize([row, later(150_000)], attempt_ends={"a": 200_000})["a"]["throttle_ms"] == expected


def test_configurable_cap_and_attempt_end():
    rows = [failure(retry_after_ms=9000), later(50_000)]
    assert summarize(rows, attempt_ends={"a": 100_000}, max_provider_wait_ms=2500)["a"]["throttle_ms"] == 2500
    assert summarize(rows, attempt_ends={"a": 1600})["a"]["throttle_ms"] == 600


def test_overlapping_failures_count_union_and_use_starts_after_response_end():
    rows = [failure(0, 1000), failure(500, 1500), {"attempt": "a", "start_utc_ms": 2500, "status": 200}]
    # [1000,2500] union [1500,2500], not response latency or a double count.
    assert summarize(rows, attempt_ends={"a": 10_000})["a"]["throttle_ms"] == 1500


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionResetError()])
def test_after_contact_transport_failure_counts_but_refusal_does_not(memory, error):
    def fail_after_contact():
        memory.now[0] = 101
        memory.monotonic[0] = 11
        raise error

    memory.during_request = fail_after_contact
    code, _, _, row = memory.run({"model": "public", "stream": True})
    assert code == (504 if isinstance(error, TimeoutError) else 502)
    assert row["provider_contacted"] is True
    assert row["response_end_utc_ms"] == 101_000
    expected = 0 if isinstance(error, TimeoutError) else 2000
    assert summarize([row, later(103_000)], attempt_ends={"a": 103_000})["a"]["throttle_ms"] == expected
    memory.during_request = None
    memory.error = ConnectionRefusedError()
    _, _, _, row = memory.run(credential=memory.other)
    assert row["provider_contacted"] is False
    assert summarize([row], attempt_ends={"b": 103_000})["b"]["throttle_ms"] == 0


def test_unpriced_provider_timeouts_are_caller_attributable_limits(memory):
    log = Telemetry(memory.server.telemetry.directory, denial_burst=1)
    memory.server.telemetry = log

    def timeout():
        raise TimeoutError()

    memory.during_request = timeout
    for start in (100, 101, 102):
        memory.now[0] = start
        assert memory.run({"model": "public", "stream": True})[0] == 504
    totals = summarize(log.directory / "requests.jsonl", attempt_ends={"a": 105_000})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["suppressed_denials"] == 0


@pytest.mark.parametrize(
    "header,expected",
    [
        ("2", 2000),
        ("0000000000000000002", 2000),
        ("120", 60_000),
        ("Thu, 01 Jan 1970 00:01:42 GMT", 2000),
        ("bad", 60_000),
    ],
)
def test_retry_after_is_logged_and_caps_transport_response(memory, header, expected):
    memory.reply = UpstreamResponse(b"{}", status=503, headers={"Retry-After": header})
    row = memory.run()[3]
    totals = summarize([row, later(190_000)], attempt_ends={"a": 200_000})["a"]
    assert totals["throttle_ms"] == expected


def test_permit_start_excludes_header_body_and_settlement_delay(memory, monkeypatch):
    original = memory.server.registry.acquire

    def slow_acquire(*args, **kwargs):
        memory.now[0] = 101
        return original(*args, **kwargs)

    monkeypatch.setattr(memory.server.registry, "acquire", slow_acquire)
    row = memory.run()[3]
    assert row["request_start_utc_ms"] == 101_000


@pytest.mark.parametrize("source", ["object", "path", "dict"])
@pytest.mark.parametrize("lost_log", [False, True])
def test_ledger_cost_reconciliation_includes_unlogged_attempt(memory, source, lost_log):
    token, attempt = priced_attempt(memory)
    assert memory.run(credential=token)[0] == 200
    if lost_log:
        # A kill after durable settlement but before logging leaves no row.
        (memory.server.telemetry.directory / "requests.jsonl").unlink()
    registry = memory.server.registry
    ledger = registry if source == "object" else registry.path
    if source == "dict":
        ledger = json.loads(registry.path.read_text())
    totals = summarize(memory.server.telemetry.directory / "requests.jsonl", ledger=ledger)["pilot-01"]
    assert totals["ledger_spend_micro_usd"] == attempt.spent == 105
    assert totals["cost_matches_ledger"] is (not lost_log)
    assert totals["cost_mismatch"] is lost_log
    assert totals["cost_micro_usd"] == (0 if lost_log else 105)


def test_suppressed_crash_temp_cleanup_is_exact_and_directory_local(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    fd, own = tempfile.mkstemp(prefix=".suppressed-", dir=logs)
    os.close(fd)
    neighbor = tmp_path / Path(own).name
    neighbor.write_text("keep")
    kept = [
        logs / name
        for name in (".suppressed-short", ".suppressed-ABC12345", ".suppressed-abcdefghi", "other.tmp")
    ]
    for path in kept:
        path.write_text("keep")
    matching_directory = logs / ".suppressed-abcdefgh"
    matching_directory.mkdir()
    Telemetry(logs)
    assert not Path(own).exists()
    assert neighbor.exists() and all(path.exists() for path in kept)
    assert matching_directory.is_dir()


def test_missing_openssl_fails_when_required(tmp_path, monkeypatch):
    monkeypatch.setattr(test_gateway.shutil, "which", lambda _: None)
    monkeypatch.setenv("CB_REQUIRE_OPENSSL", "1")
    try:
        test_gateway._self_signed_localhost(tmp_path)
    except (pytest.skip.Exception, pytest.fail.Exception) as exc:
        assert isinstance(exc, pytest.fail.Exception), f"expected failure, got {type(exc).__name__}"
    else:
        pytest.fail("missing required openssl did not fail")


def test_missing_ca_never_sends_upstream_http(memory, monkeypatch):
    import ssl

    memory.server.config = replace(
        memory.server.config,
        upstreams={"u": replace(memory.server.config.upstreams["u"], base_url="https://localhost/v1")},
    )

    def missing_ca(**kwargs):
        raise ssl.SSLCertVerificationError("untrusted")

    monkeypatch.setattr(ssl, "create_default_context", missing_ca)
    assert memory.run()[0] == 502
    assert memory.requests == []


def test_protocol_error_after_contact_is_not_a_provider_transport_wait(memory):
    def bad_protocol():
        raise http.client.BadStatusLine("bad response")

    memory.during_request = bad_protocol
    row = memory.run()[3]
    assert row["provider_contacted"]
    assert not row["provider_transport_failure"]
    assert summarize([row], attempt_ends={"a": 200_000})["a"]["throttle_ms"] == 0


def test_crash_after_settlement_before_logging_flags_cost(memory, monkeypatch):
    token, attempt = priced_attempt(memory)
    monkeypatch.setattr(memory.server.telemetry, "write", lambda *args, **kwargs: None)
    assert memory.run(credential=token)[0] == 200
    result = summarize(memory.server.telemetry.directory / "requests.jsonl", ledger=memory.server.registry)[
        "pilot-01"
    ]
    assert result["requests"] == 0
    assert result["cost_micro_usd"] == 0
    assert result["ledger_spend_micro_usd"] == attempt.spent == 105
    assert result["cost_mismatch"]


@pytest.mark.parametrize("error", [ConnectionResetError(), TimeoutError()])
def test_client_reset_or_timeout_does_not_become_provider_wait(memory, monkeypatch, error):
    original = Handler._reply

    def client_failure(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise error

    monkeypatch.setattr(Handler, "_reply", client_failure)
    row = memory.run()[3]
    assert row["denied_reason"] == "client_disconnected"
    assert not row["provider_transport_failure"]
    assert summarize([row], attempt_ends={"a": 200_000})["a"]["throttle_ms"] == 0


def test_retry_after_cap_cli_and_ledger_path(memory, tmp_path, capsys):
    from cb_harness.gateway.__main__ import main

    memory.reply = UpstreamResponse(b"{}", status=503)
    memory.run()
    memory.now[0] += 30  # the retry that ends the wait, later than the configured cap
    memory.reply = UpstreamResponse(b"{}")
    memory.run()
    ends = tmp_path / "ends.json"
    ends.write_text(json.dumps({"a": 200_000}))
    assert (
        main(
            [
                "summarize",
                str(memory.server.telemetry.directory / "requests.jsonl"),
                "--attempt-ends",
                str(ends),
                "--max-provider-wait-ms",
                "1234",
                "--ledger",
                str(memory.server.registry.path),
            ]
        )
        == 0
    )
    totals = json.loads(capsys.readouterr().out)["a"]
    assert totals["throttle_ms"] == 1234
    assert totals["ledger_spend_micro_usd"] == 0


@pytest.mark.parametrize("maximum", [0, -1, True, 1.5])
def test_maximum_wait_must_be_positive_integer(maximum):
    with pytest.raises(ValueError, match="max_provider_wait_ms"):
        summarize([], max_provider_wait_ms=maximum)
