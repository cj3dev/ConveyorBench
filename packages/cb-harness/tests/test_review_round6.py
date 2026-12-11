"""Failing-first regressions for Claude's confirmation of c8b7f1d."""

import json
import os
import tempfile
from pathlib import Path

import pytest
import test_memory_http as memory_http
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import TokenRegistry
from test_memory_http import UpstreamResponse
from test_review_round5 import digest, ledger, priced_attempt

memory = memory_http.memory


@pytest.mark.parametrize("charge_other", [False, True])
@pytest.mark.parametrize("flood_other", [False, True])
def test_charged_rows_survive_attempt_denial_flood(memory, flood_other, charge_other):
    log = Telemetry(memory.server.telemetry.directory, max_bytes=256 * 1024)
    memory.server.telemetry = log
    token, attempt = priced_attempt(memory)
    other_token = memory.server.registry.mint("pilot-02", "u", ["public"], 5_000_000, 200, {"burst": 1})
    other = memory.server.registry.authenticate(other_token)
    assert memory.run(credential=token)[0] == 200
    # The in-memory response is consumed once, so recreate it for the second charge.
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    if charge_other:
        assert memory.run(credential=other_token)[0] == 200
    else:
        other.credit = 0
    for _ in range(250):
        assert memory.run(credential=other_token if flood_other else token)[0] == 429
    totals = summarize(log.directory / "requests.jsonl")
    assert totals["pilot-01"]["cost_micro_usd"] == attempt.spent == 105
    if flood_other or charge_other:
        assert totals["pilot-02"]["cost_micro_usd"] == other.spent == (105 if charge_other else 0)
    flooded = totals["pilot-02" if flood_other else "pilot-01"]
    assert flooded["requests"] == (251 if not flood_other or charge_other else 250)
    assert flooded["denied"] == flooded["gateway_429"] == 250
    assert flooded["suppressed_denials"] == 240
    # Counts must survive a restart even before another request triggers a flush.
    Telemetry(log.directory, max_bytes=256 * 1024)
    assert summarize(log.directory / "requests.jsonl") == totals


def test_polling_only_gateway_limits_has_no_provider_throttle(memory):
    log = memory.server.telemetry
    attempt = memory.server.registry.authenticate(memory.token)
    attempt.credit = 1
    assert memory.run()[0] == 200
    # Sixty polls at 100 ms, including normal successful requests between denials.
    for _ in range(60):
        memory.now[0] += 0.1
        memory.monotonic[0] += 0.1
        memory.reply = UpstreamResponse(b'{"usage":{"prompt_tokens":10,"completion_tokens":5}}')
        assert memory.run()[0] in (200, 429)
    totals = summarize(log.directory / "requests.jsonl", attempt_ends={"a": 106_100})["a"]
    assert totals["throttle_ms"] == 0
    assert totals["gateway_429"] > 40
    assert totals["gateway_limit_ms"] == 5500
    assert not totals["throttle_incomplete"]
    assert not totals["gateway_limit_incomplete"]


def test_rotated_file_is_read_and_only_real_loss_is_flagged(tmp_path):
    row = {"attempt": "a", "start_utc_ms": 1, "status": 200, "cost_micro_usd": 7}
    (tmp_path / "requests.jsonl.1").write_text(json.dumps(row) + "\n")
    (tmp_path / "requests.jsonl").write_text(json.dumps({**row, "start_utc_ms": 2}) + "\n")
    totals = summarize(tmp_path / "requests.jsonl")["a"]
    assert totals["cost_micro_usd"] == 14
    # One rotation with both files present lost nothing (2026-11 audit S1); the writer leaves
    # requests.incomplete when it replaces a backup or drops a row.
    assert totals["rows_incomplete"] is False
    (tmp_path / "requests.incomplete").touch()
    assert summarize(tmp_path / "requests.jsonl")["a"]["rows_incomplete"] is True


def test_oversized_startup_logs_are_archived_without_loss(tmp_path):
    raw = b"x" * (13 * 1024 * 1024)
    path = tmp_path / "requests.jsonl"
    path.write_bytes(raw)
    Telemetry(tmp_path, max_bytes=64 * 1024 * 1024)
    assert not path.exists()
    archives = list(tmp_path.glob("requests.jsonl.archive.*"))
    assert len(archives) == 1 and archives[0].read_bytes() == raw
    # Never overwrite an earlier archive on a second startup.
    path.write_bytes(raw)
    Telemetry(tmp_path, max_bytes=64 * 1024 * 1024)
    assert len(list(tmp_path.glob("requests.jsonl.archive.*"))) == 2


def test_tmp_cleanup_matches_only_this_ledgers_mkstemp_names(memory):
    path = memory.server.registry.path
    fd, own = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    os.close(fd)
    fd, neighbor = tempfile.mkstemp(prefix=path.name + ".b.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    unrelated = [
        path.with_name(path.name + suffix) for suffix in (".crashed.tmp", ".ABC12345.tmp", ".abcdefghi.tmp")
    ]
    for item in unrelated:
        item.write_text("keep")
    TokenRegistry(path, clock=lambda: 100)
    assert not Path(own).exists()
    assert Path(neighbor).exists()
    assert all(item.read_text() == "keep" for item in unrelated)


def test_operator_remint_merges_telemetry_but_not_ledger(memory):
    token, attempt = priced_attempt(memory)
    replacement = []

    def remint():
        data = ledger(memory.server.registry)
        del data[digest(token)]
        memory.server.registry.path.write_text(json.dumps({"tokens": data}))
        offline = TokenRegistry(memory.server.registry.path, clock=lambda: 100)
        replacement.append(offline.mint("pilot-01", "u", ["public"], 5_000_000, 200, {}))

    memory.during_request = remint
    assert memory.run(credential=token)[0] == 200
    memory.during_request = None
    memory.reply = UpstreamResponse(b'{"model":"mapped","usage":{"prompt_tokens":10,"completion_tokens":5}}')
    assert memory.run(credential=replacement[0])[0] == 200
    entries = ledger(memory.server.registry)
    assert entries[digest(token)]["spent"] == attempt.spent == 105
    assert entries[digest(replacement[0])]["spent"] == 105
    assert (
        summarize(memory.server.telemetry.directory / "requests.jsonl")["pilot-01"]["cost_micro_usd"] == 210
    )


def test_sampler_is_per_attempt_and_preserves_provider_and_accounting_rows(tmp_path):
    log = Telemetry(tmp_path, denial_burst=1)
    for attempt in ("a", "b"):
        for start in range(4):
            log.write(
                {"attempt": attempt, "start_utc_ms": start, "status": 429, "denied_reason": "rate_exceeded"},
                source="shared",
            )
    for start, fields in enumerate(
        ({"cost_micro_usd": 0}, {"cost_micro_usd": 9}, {"input_tokens": 0}, {"upstream_status": 429}),
        start=4,
    ):
        log.write({"attempt": "a", "start_utc_ms": start, "status": 429, "denied_reason": "error", **fields})
    rows = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    assert len([row for row in rows if row.get("cost_micro_usd") is not None]) == 2
    assert len([row for row in rows if row.get("input_tokens") == 0]) == 1
    assert len([row for row in rows if row.get("upstream_status") == 429]) == 1
    totals = summarize(tmp_path / "requests.jsonl", attempt_ends={"a": 10, "b": 10})
    assert totals["a"]["requests"] == 8 and totals["b"]["requests"] == 4
    assert totals["a"]["suppressed_denials"] == totals["b"]["suppressed_denials"] == 3
    assert totals["a"]["cost_micro_usd"] == 9
    # The upstream 429 at 7 is the last row: no retry follows it, so no wait is counted.
    assert totals["a"]["throttle_ms"] == 0 and totals["b"]["throttle_ms"] == 0


def test_suppressed_runs_close_on_reason_change_and_interval_reset(tmp_path):
    clock = [0]
    log = Telemetry(tmp_path, denial_burst=1, denial_interval=10, clock=lambda: clock[0])
    for start, (status, reason) in enumerate(
        [(429, "rate_exceeded"), (429, "rate_exceeded"), (403, "policy"), (429, "concurrency_exceeded")]
    ):
        log.write({"attempt": "a", "start_utc_ms": start * 100, "status": status, "denied_reason": reason})
    clock[0] = 10
    log.write({"attempt": "a", "start_utc_ms": 400, "status": 403, "denied_reason": "policy"})
    totals = summarize(tmp_path / "requests.jsonl", attempt_ends={"a": 500})["a"]
    assert totals["requests"] == totals["denied"] == 5
    assert totals["suppressed_denials"] == 3
    assert totals["gateway_limit_ms"] == 300 and totals["throttle_ms"] == 0


def test_snapshot_handover_deduplicates_run_and_terminal_wait_is_flagged(tmp_path):
    log = Telemetry(tmp_path, denial_burst=1)
    for start in (0, 100, 200):
        log.write(
            {
                "attempt": "a",
                "start_utc_ms": start,
                "status": 429,
                "denied_reason": "rate_exceeded",
                "latency_ms": 5,
            }
        )
    # Simulate interruption after append, before clearing the pending snapshot.
    pending = (tmp_path / "requests-suppressed.jsonl").read_text()
    with (tmp_path / "requests.jsonl").open("a") as stream:
        stream.write(pending)
    totals = summarize(tmp_path / "requests.jsonl")["a"]
    assert totals["requests"] == 3 and totals["suppressed_denials"] == 2
    assert totals["gateway_limit_ms"] == 205 and totals["gateway_limit_incomplete"]
    assert totals["throttle_ms"] == 0 and not totals["throttle_incomplete"]


def test_suppression_snapshot_scrubs_secrets_and_log_loss_is_flagged(tmp_path):
    log = Telemetry(tmp_path, secrets=["provider-secret"], denial_burst=1, max_bytes=4096)
    for start in (0, 1):
        log.write(
            {
                "attempt": "provider-secret",
                "start_utc_ms": start,
                "status": 429,
                "denied_reason": "rate_exceeded",
            }
        )
    assert b"provider-secret" not in (tmp_path / "requests-suppressed.jsonl").read_bytes()
    # An oversized accounting row is cut down to its accounting fields, not dropped ...
    log.write({"attempt": "a", "start_utc_ms": 2, "cost_micro_usd": 9, "padding": "x" * 1000})
    log.write({"attempt": "a", "start_utc_ms": 3, "cost_micro_usd": 1})
    totals = summarize(tmp_path / "requests.jsonl")["a"]
    assert totals["cost_micro_usd"] == 10 and not totals["rows_incomplete"]
    # ... and one that cannot fit its file budget even then must flag incomplete totals.
    log.write({"attempt": "a", "start_utc_ms": 4, "cost_micro_usd": 5, **{f"k{n}": n for n in range(200)}})
    totals = summarize(tmp_path / "requests.jsonl")["a"]
    assert totals["cost_micro_usd"] == 10 and totals["rows_incomplete"]
