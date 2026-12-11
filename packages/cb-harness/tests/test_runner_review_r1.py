"""Regressions for the independent sealed-runner review R1 (2026-10-29): in-flight requests at
gateway shutdown, the inspect/pause exit race, receipt artifact hashes, bounded host capture,
checker container tracking and bounded directory enumeration. No Docker is used here."""

import json
import os
import socket
import sys
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cb_harness.attempt import adapters, export, outcome, receipt, taskpack
from cb_harness.attempt.dockerctl import Docker
from cb_harness.attempt.fake_upstream import gateway_config_toml, serve_fake_upstream
from cb_harness.attempt.gateway_process import GatewayProcess
from cb_harness.attempt.runner import AttemptConfig, AttemptRunner

HEX = "a" * 64


def facts(**overrides):
    base = {
        "harness_exit_code": 0,
        "cutoff_reached": False,
        "killed_by_runner": False,
        "oom_killed": False,
        "submission_present": False,
        "export_rejection": None,
        "cb_check_exit": None,
        "spend_cap_denied": False,
        "throttle_ms": 0,
        "wall_clock_s": 60,
        "infra_signals": (),
    }
    base.update(overrides)
    return outcome.Facts(**base)


# --- R1: a healthy in-flight request at shutdown is settled or cancelled, never lost -------------


BARRIER_CHILD = """
# Test-only scheduling barriers (reviews R2/R3). Nothing substitutes gateway state or I/O results.
#   preforward: permit/start row written, worker waits for cancellation before entering _forward
#   stuck:      as preforward, then the worker ignores cancellation for 12 s (host-stalled worker)
#   abort_sock: worker pauses right before getresponse; cancellation's abort() runs up to the
#               point where it holds its socket reference; the worker then detaches the socket
#               (Connection: close reply) and abort resumes -> the R3-1 ownership-transfer schedule
import http.client, os, sys, threading, time
from pathlib import Path
from cb_harness.gateway.server import Handler
from cb_harness.gateway.__main__ import main

mode = os.environ.get("CB_TEST_MODE", "preforward")
ready, cancelled = Path(os.environ["R2_READY"]), Path(os.environ["R2_CANCELLED"])

if mode in ("preforward", "stuck"):
    original = Handler._forward

    def forward_after_cancellation(self, *args, **kwargs):
        ready.write_text("permit acquired; before forward")
        deadline = time.monotonic() + 10
        while not self.cancelled and time.monotonic() < deadline:
            time.sleep(0.005)
        cancelled.write_text(str(self.cancelled))
        if mode == "stuck":
            time.sleep(12)
        return original(self, *args, **kwargs)

    Handler._forward = forward_after_cancellation
else:
    abort_holding_reference = threading.Event()
    detached = threading.Event()
    original_getresponse = http.client.HTTPConnection.getresponse

    def gated_getresponse(self):
        ready.write_text("before getresponse")
        assert abort_holding_reference.wait(12), "abort never ran"
        response = original_getresponse(self)
        assert self.sock is None, "a Connection: close reply must detach the socket"
        detached.set()
        return response

    http.client.HTTPConnection.getresponse = gated_getresponse

    def trace(frame, event, arg):
        if event == "line" and frame.f_code.co_name == "abort" and "sock" in frame.f_locals:
            if not abort_holding_reference.is_set():
                abort_holding_reference.set()
                assert detached.wait(12), "worker never detached the socket"
                cancelled.write_text("abort resumed after the worker detached the socket")
        return trace

    sys.settrace(trace)
    threading.settrace(trace)

raise SystemExit(main())
"""


def pending_request_at_close(
    tmp_path,
    *,
    stream_delay,
    drain_timeout,
    barrier=False,
    mode="preforward",
    settle_timeout=30,
    scenario="stream",
):
    with serve_fake_upstream(echo_key=False) as upstream:
        upstream.stream_delay_s = stream_delay
        gateway_dir = tmp_path / "gateway"
        gateway_dir.mkdir()
        config_file = tmp_path / "gateway.toml"
        config_file.write_text(gateway_config_toml(upstream.base_url, priced=True))
        sock = tmp_path / "gw.sock"
        if len(str(sock).encode()) > 100:
            pytest.skip("tmp path too long for AF_UNIX")
        environ = {
            "PATH": os.environ["PATH"],
            "CB_FAKE_UPSTREAM_KEY": upstream.key,
            "PYTHONDONTWRITEBYTECODE": "1",
            "R2_READY": str(tmp_path / "ready"),
            "R2_CANCELLED": str(tmp_path / "cancelled"),
            "CB_TEST_MODE": mode,
        }
        launcher = ("-P", "-m", "cb_harness.gateway")
        if barrier:
            (tmp_path / "barrier_child.py").write_text(BARRIER_CHILD)
            launcher = ("-P", str(tmp_path / "barrier_child.py"))
        gateway = GatewayProcess(
            config_path=config_file,
            tokens_path=gateway_dir / "tokens.json",
            log_dir=gateway_dir / "logs",
            socket_path=sock,
            log_file=gateway_dir / "gateway.log",
            python=sys.executable,
            environ=environ,
            drain_timeout=drain_timeout,
            settle_timeout=settle_timeout,
            launcher=launcher,
        )
        attempt_id = "review-pending"
        expires = int(time.time()) + 600
        token, digest = gateway.mint(
            attempt_id,
            "fake",
            ["fake-model"],
            10_000_000,
            expires,
            {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2},
            4096,
        )
        gateway.start()
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(5)
        try:
            client.connect(str(sock))
            body = json.dumps(
                {
                    "model": "fake-model",
                    "max_tokens": 64,
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                }
            ).encode()
            if scenario == "idle":
                # An earlier, attributed denial that is NOT a shutdown cancellation ...
                denied = socket.socket(socket.AF_UNIX)
                denied.settimeout(5)
                denied.connect(str(sock))
                bad = json.dumps({"model": "no-such-model", "max_tokens": 8, "messages": []}).encode()
                denied.sendall(
                    (
                        "POST /v1/messages HTTP/1.1\r\nHost: gateway\r\n"
                        f"x-api-key: {token}\r\nContent-Type: application/json\r\n"
                        f"Content-Length: {len(bad)}\r\nConnection: close\r\n\r\n"
                    ).encode()
                    + bad
                )
                assert denied.recv(4096).startswith(b"HTTP/1.1 403")
                denied.close()
                time.sleep(0.2)
                # ... plus one idle connection with partial headers and no token, open at close.
                client.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: gateway\r\n")
            else:
                client.sendall(
                    (
                        "POST /v1/messages HTTP/1.1\r\nHost: gateway\r\n"
                        f"x-api-key: {token}\r\nContent-Type: application/json\r\n"
                        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                    ).encode()
                    + body
                )
            if barrier:
                deadline = time.monotonic() + 10
                while not (tmp_path / "ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert (tmp_path / "ready").exists(), "the worker never reached the barrier"
            elif scenario == "stream":
                head = client.recv(4096)
                assert head.startswith(b"HTTP/1.1 200"), head[:60]
            assert gateway.revoke(attempt_id)  # the runner's cutoff: no new requests, this one in flight
            config = AttemptConfig(
                attempt_id, "fake-agent", "fake-model", "fake", str(config_file), wall_clock_s=60
            )
            runner = AttemptRunner(config, tmp_path / "attempt")
            runner.dir.mkdir()
            (runner.dir / "gateway").symlink_to(gateway_dir)
            runner.gateway = gateway
            runner.spend_cap = 10_000_000  # as minted above
            runner.gateway_config_sha256 = receipt.file_sha256(config_file)
            runner.provider_name = "anthropic"
            runner.endpoint = upstream.base_url
            runner.token_digest = digest
            runner.token_expires_at = expires
            runner.revoked_utc_ms = int(time.time() * 1000)
            observed, _ = runner.close_gateway(int(time.time() * 1000))
            rows = [
                json.loads(line)
                for line in (gateway_dir / "logs" / "requests.jsonl").read_text().splitlines()
                if line.startswith("{")
            ]
            return observed, rows, runner.infra, gateway, upstream.requests
        finally:
            client.close()
            gateway.stop()


def test_pending_request_cancelled_at_shutdown_has_a_terminal_row_and_no_infra_retry(tmp_path):
    observed, rows, infra, gateway, _ = pending_request_at_close(tmp_path, stream_delay=1.5, drain_timeout=2)
    summary = observed["summary"]
    assert summary["rows_incomplete"] is False, "the cancelled request must end with a terminal row"
    assert summary["requests"] == 1 and summary["denied"] == 1
    assert observed["cancelled_at_shutdown"] == 1 and gateway.drained() == {"cancelled": 1, "forced": 0}
    completion = [
        r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "review-pending"
    ]
    assert len(completion) == 1 and completion[0]["denied_reason"] == "gateway_shutdown"
    # The 200 and its SSE headers had already been sent; the denial is recorded on the row.
    assert completion[0]["upstream_status"] == 200 and completion[0]["status"] == 200
    assert completion[0]["provenance"]["cost_basis"] == "reservation_upper_bound"
    assert (
        completion[0]["cost_micro_usd"] == observed["ledger_spend_micro_usd"] > 0
    )  # conservative, no partial meter
    assert summary["throttle_ms"] == 0 and summary["cost_matches_ledger"] is True
    assert "rows_incomplete" not in infra
    for cutoff in (False, True):
        klass, reason, _ = outcome.classify(
            facts(
                harness_exit_code=None if cutoff else 0,
                cutoff_reached=cutoff,
                killed_by_runner=cutoff,
                throttle_ms=observed["throttle_ms"],
                infra_signals=tuple(infra),
            )
        )
        assert klass != "INFRA_ERROR", (klass, reason)


def test_pending_request_that_finishes_within_the_drain_is_a_normal_row(tmp_path):
    observed, rows, infra, gateway, _ = pending_request_at_close(
        tmp_path, stream_delay=0.15, drain_timeout=15
    )
    summary = observed["summary"]
    assert summary["rows_incomplete"] is False and summary["denied"] == 0 and summary["requests"] == 1
    assert observed["cancelled_at_shutdown"] == 0 and gateway.drained() == {"cancelled": 0, "forced": 0}
    completion = [
        r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "review-pending"
    ]
    assert completion[0]["status"] == 200 and completion[0]["denied_reason"] is None
    assert completion[0]["provenance"]["cost_basis"] == "metered_usage_estimate"
    assert infra == []


def test_cancellation_before_the_abort_hook_starts_no_upstream_work_and_settles_once(tmp_path):
    """Review R2-1: permit/start row -> cancellation -> worker enters _forward. Deterministic barrier."""
    observed, rows, infra, gateway, upstream_requests = pending_request_at_close(
        tmp_path, stream_delay=1.0, drain_timeout=1, barrier=True
    )
    assert (tmp_path / "cancelled").read_text() == "True"
    assert upstream_requests == [], "no upstream work may start after cancellation"
    summary = observed["summary"]
    assert summary["rows_incomplete"] is False and summary["requests"] == 1 and summary["denied"] == 1
    assert gateway.drained() == {"cancelled": 1, "forced": 0}
    terminal = [r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "review-pending"]
    starts = [r for r in rows if r.get("event") == "request_start" and r.get("attempt") == "review-pending"]
    assert len(starts) == 1 and len(terminal) == 1
    assert terminal[0]["denied_reason"] == "gateway_shutdown" and terminal[0]["provider_contacted"] is False
    assert terminal[0]["cost_micro_usd"] == 0 and terminal[0]["provenance"]["cost_basis"] == "not_charged"
    assert observed["ledger_spend_micro_usd"] == 0 and summary["cost_matches_ledger"] is True
    assert "rows_incomplete" not in infra and "gateway_unsettled" not in infra
    for cutoff in (False, True):
        klass, reason, _ = outcome.classify(
            facts(
                harness_exit_code=None if cutoff else 0,
                cutoff_reached=cutoff,
                killed_by_runner=cutoff,
                infra_signals=tuple(infra),
            )
        )
        assert klass != "INFRA_ERROR", (klass, reason)


def test_abort_during_socket_ownership_transfer_settles_once(tmp_path):
    """Review R3-1: cancellation's abort holds its socket reference while getresponse detaches the
    socket for a Connection: close reply; the drain must not crash and the row must exist."""
    observed, rows, infra, gateway, upstream_requests = pending_request_at_close(
        tmp_path, stream_delay=1.0, drain_timeout=1, barrier=True, mode="abort_sock"
    )
    assert (tmp_path / "cancelled").read_text().startswith("abort resumed")
    assert gateway.process.returncode == 0, gateway.log_file.read_text()[-600:]
    assert "AttributeError" not in gateway.log_file.read_text()
    assert len(upstream_requests) == 1  # the request had been sent before the cancellation
    summary = observed["summary"]
    assert summary["rows_incomplete"] is False and summary["requests"] == 1
    assert gateway.drained() == {"cancelled": 1, "forced": 0} and observed["cancelled_at_shutdown"] == 1
    terminal = [r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "review-pending"]
    assert len(terminal) == 1 and terminal[0]["denied_reason"] == "gateway_shutdown"
    assert terminal[0]["provenance"]["cost_basis"] == "reservation_upper_bound"
    assert summary["cost_matches_ledger"] is True and infra == []
    for cutoff in (False, True):
        klass, _, _ = outcome.classify(
            facts(harness_exit_code=None if cutoff else 0, cutoff_reached=cutoff, killed_by_runner=cutoff)
        )
        assert klass != "INFRA_ERROR"


def test_parent_waits_for_the_forced_finalisation_budget(tmp_path):
    """Review R3-2: a host-stalled worker outlives drain + settle; the parent must not SIGKILL the
    gateway before the drain finalises the worker itself. Shortened settle keeps the test bounded."""
    observed, rows, infra, gateway, upstream_requests = pending_request_at_close(
        tmp_path, stream_delay=1.0, drain_timeout=1, barrier=True, mode="stuck", settle_timeout=2
    )
    assert gateway.process.returncode == 0, "the gateway exited by itself, it was not killed"
    assert gateway.drained() == {"cancelled": 1, "forced": 1}
    assert upstream_requests == []
    terminal = [r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "review-pending"]
    assert len(terminal) == 1 and terminal[0]["denied_reason"] == "gateway_shutdown"
    assert observed["summary"]["rows_incomplete"] is False and observed["cancelled_at_shutdown"] == 1
    assert infra == ["gateway_unsettled"], "a host-stalled worker is a gateway anomaly, not an agent fact"


def test_stop_budget_exceeds_the_childs_whole_shutdown(tmp_path):
    from cb_harness.attempt.gateway_process import STOP_ALLOWANCE_SECONDS
    from cb_harness.gateway.server import SETTLE_SECONDS

    gateway = GatewayProcess(
        config_path="/unused",
        tokens_path=tmp_path / "tokens.json",
        log_dir="/unused",
        socket_path="/unused",
        log_file="/unused",
        drain_timeout=5,
    )
    assert gateway.settle_timeout == SETTLE_SECONDS
    assert gateway.stop_timeout() == 5 + SETTLE_SECONDS + STOP_ALLOWANCE_SECONDS
    assert STOP_ALLOWANCE_SECONDS >= 20 and gateway.stop_timeout() > 5 + SETTLE_SECONDS


def test_idle_unauthenticated_connection_is_not_a_cancelled_request(tmp_path):
    """Records review F1: cancelled_at_shutdown counts this attempt's gateway_shutdown terminal rows,
    never pending connections. An earlier non-shutdown denial plus an idle partial-header socket -> 0."""
    observed, rows, infra, gateway, upstream_requests = pending_request_at_close(
        tmp_path, stream_delay=0.1, drain_timeout=1, scenario="idle"
    )
    assert gateway.drained() == {"cancelled": 1, "forced": 0}, "the idle socket is a drained connection"
    assert observed["cancelled_at_shutdown"] == 0
    assert observed["summary"]["denied"] == 1 and observed["summary"]["requests"] == 1
    attributed = [
        r for r in rows if r.get("attempt") == "review-pending" and r.get("event") != "request_start"
    ]
    assert len(attributed) == 1 and attributed[0]["denied_reason"] == "model_denied"
    assert upstream_requests == [] and infra == []


def test_drain_force_finalizes_a_worker_that_ignores_cancellation_exactly_once(tmp_path, monkeypatch):
    """A worker stuck past the settle window gets one terminal row from drain(); its own unwinding
    later records nothing more. In-process gateway with a real ledger and telemetry."""
    import threading

    from cb_harness.gateway.config import load_config
    from cb_harness.gateway.server import GatewayServer, Handler
    from cb_harness.gateway.telemetry import Telemetry, summarize
    from cb_harness.gateway.tokens import TokenRegistry

    with serve_fake_upstream(echo_key=False) as upstream:
        config_path = tmp_path / "gateway.toml"
        config_path.write_text(gateway_config_toml(upstream.base_url, priced=True))
        config = load_config(config_path, environ={"CB_FAKE_UPSTREAM_KEY": upstream.key})
        registry = TokenRegistry(tmp_path / "tokens.json")
        token = registry.mint("stuck", "fake", ["fake-model"], 10_000_000, int(time.time()) + 600, {})
        telemetry = Telemetry(tmp_path / "logs", secrets=[upstream.key])
        sock = tmp_path / "gw.sock"
        if len(str(sock).encode()) > 100:
            pytest.skip("tmp path too long for AF_UNIX")
        released = threading.Event()
        original = Handler._forward

        def stubborn_forward(self, *args, **kwargs):
            released.wait(5)  # ignores cancellation and the shut sockets until the test lets go
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Handler, "_forward", stubborn_forward)
        server = GatewayServer(("unix", str(sock)), config, registry, telemetry)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(5)
        try:
            client.connect(str(sock))
            body = json.dumps(
                {"model": "fake-model", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]}
            ).encode()
            client.sendall(
                (
                    "POST /v1/messages HTTP/1.1\r\nHost: gateway\r\n"
                    f"x-api-key: {token}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                ).encode()
                + body
            )
            deadline = time.monotonic() + 5
            while not server.active and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.active
            cancelled, forced = server.drain(0, settle=0.5)
            assert (cancelled, forced) == (1, 1)
            released.set()
            thread_deadline = time.monotonic() + 10
            while server.active and time.monotonic() < thread_deadline:
                time.sleep(0.02)
        finally:
            client.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        rows = [
            json.loads(line)
            for line in (tmp_path / "logs" / "requests.jsonl").read_text().splitlines()
            if line.startswith("{")
        ]
        terminal = [r for r in rows if r.get("event") != "request_start" and r.get("attempt") == "stuck"]
        assert len(terminal) == 1, "exactly one terminal row despite two finalisation paths"
        assert terminal[0]["denied_reason"] == "gateway_shutdown"
        assert terminal[0]["provenance"]["cost_basis"] == "not_charged"  # never contacted upstream
        assert upstream.requests == []
        summary = summarize(str(tmp_path / "logs" / "requests.jsonl"), ledger=str(tmp_path / "tokens.json"))[
            "stuck"
        ]
        assert (
            summary["rows_incomplete"] is False
            and summary["requests"] == 1
            and summary["cost_matches_ledger"] is True
        )


# --- R2: exiting between inspect and pause is the agent's ending, not a Docker failure -----------


def runner_stub(tmp_path):
    config = AttemptConfig("review-pause", "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir(parents=True)
    runner.container = "review-stub"
    runner.gateway = SimpleNamespace(revoke=lambda _: True)
    return runner


def test_freeze_treats_exit_during_pause_as_agent_outcome(tmp_path):
    runner = runner_stub(tmp_path)
    states = iter(
        [
            {"status": "running", "paused": False, "pid": 12345},
            {"status": "exited", "paused": False, "pid": 0, "exit_code": 143, "oom_killed": False},
        ]
    )
    with (
        patch.object(runner.docker, "inspect_state", side_effect=lambda _: next(states)),
        patch.object(runner.docker, "pause", return_value=False),
    ):
        frozen = runner.freeze(SimpleNamespace(poll=lambda: 0))
    assert frozen is None and runner.infra == []
    assert all(c["name"] != "container_paused_for_export" for c in runner.checks)
    klass, reason, _ = outcome.classify(facts(harness_exit_code=143, infra_signals=tuple(runner.infra)))
    assert klass == "AGENT_ERROR" and reason == "harness_exit_nonzero"


def test_freeze_of_a_running_unpausable_container_is_infra(tmp_path):
    runner = runner_stub(tmp_path)
    inspections = []
    with (
        patch.object(
            runner.docker,
            "inspect_state",
            side_effect=lambda _: (
                inspections.append(1) or {"status": "running", "paused": False, "pid": 12345}
            ),
        ),
        patch.object(runner.docker, "pause", return_value=False) as pause,
    ):
        frozen = runner.freeze(SimpleNamespace(poll=lambda: 0))
    assert frozen is None and runner.infra == ["docker_failure"]
    assert pause.call_count == 2 and len(inspections) == 3
    assert any(c["name"] == "container_paused_for_export" and not c["ok"] for c in runner.checks)


def test_freeze_succeeds_on_the_second_pause_attempt(tmp_path):
    runner = runner_stub(tmp_path)
    states = iter(
        [
            {"status": "running", "paused": False, "pid": 12345},
            {"status": "running", "paused": False, "pid": 12345},
            {"status": "paused", "paused": True, "pid": 12345},
        ]
    )
    with (
        patch.object(runner.docker, "inspect_state", side_effect=lambda _: next(states)),
        patch.object(runner.docker, "pause", side_effect=[False, True]),
    ):
        frozen = runner.freeze(SimpleNamespace(poll=lambda: 0))
    assert frozen and frozen["paused"] and runner.infra == []


# --- R3: every artifact hash in the receipt matches the file after run() returns ---------------


def stubbed_run(tmp_path, *, cb_check=None, docker_run_bounded=None):
    config = AttemptConfig("review-log", "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.image = {
        "reference": config.image,
        "id": "sha256:" + HEX,
        "created": "2026-10-29",
        "repo_digests": [],
        "labels": {"org.conveyorbench.image": "agent"},
    }
    runner.host = {"docker_server_version": "stub", "runtime": "stub", "kernel": "stub", "vcpus": 4}
    runner.api_style = "anthropic"
    runner.prompt = taskpack.opening_prompt(60)
    runner.budget_minutes = 60
    runner.spend_cap = 0
    runner.runner_commit = "7150cbf517e819ae410e7c2efdb82744673f855a"
    runner.runner_dirty = False
    runner.env_names = sorted([*adapters.COMMON_ENV, "ANTHROPIC_API_KEY"])
    runner.env_nonsecret_sha256 = HEX
    runner.observed_settings = {"temperature_milli": "unrequested", "top_p_milli": "unrequested"}
    runner.sinks = [SimpleNamespace(join=lambda **kw: None, truncated=False) for _ in range(2)]
    pack = {
        "sha256": HEX,
        "template_sha256": HEX,
        "files": 1,
        "bytes": 1,
        "dev_set_manifest_sha256": HEX,
        "canary_sha256": HEX,
        "verified_in_image": True,
    }
    gateway = {
        "config_sha256": HEX,
        "provider_name": "anthropic",
        "endpoint": "http://127.0.0.1:1",
        "listen": "unix",
        "token_digest": HEX,
        "token_expires_at": 1_800_000_000,
        "revoked_utc_ms": 1_700_000_000_000,
        "ledger_sha256": HEX,
        "ledger_spend_micro_usd": 0,
        "requests_log_sha256": None,
        "audit_log_sha256": None,
        "attempt_end_utc_ms": 1_700_000_000_000,
        "cancelled_at_shutdown": 0,
        "summary": None,
        "summary_sha256": None,
        "throttle_ms": 0,
        "throttle_fraction_permille": 0,
        "model_upstream_reported": [],
    }

    def preflight():
        runner.dir.mkdir(parents=True)
        (runner.dir / "export").mkdir()
        runner.log("stubbed preflight")

    patches = [
        patch.object(runner, "preflight", side_effect=preflight),
        patch.object(runner, "start_gateway"),
        patch.object(runner, "mint_token", return_value="synthetic-token"),
        patch.object(runner, "start_container"),
        patch.object(runner, "verify_task_pack", return_value=pack),
        patch.object(runner, "harness_identity", return_value=("fake-agent/0.1", HEX)),
        patch.object(runner, "start_harness"),
        patch.object(runner, "watch", return_value=(0, False)),
        patch.object(runner, "freeze", return_value=None),
        patch.object(runner.docker, "inspect_state", return_value={}),
        patch.object(runner, "close_gateway", return_value=(gateway, 0)),
        patch.object(runner, "cleanup", side_effect=lambda: runner.log("stubbed cleanup")),
    ]
    if cb_check is not None:
        patches.append(patch.object(runner, "cb_check", side_effect=cb_check))
    else:
        patches.append(
            patch.object(
                runner, "cb_check", return_value={"ran": False, "exit_code": None, "output_sha256": None}
            )
        )
    if docker_run_bounded is not None:
        patches.append(patch.object(runner.docker, "run_bounded", side_effect=docker_run_bounded))
    for item in patches:
        item.start()
    try:
        document = runner.run()
    finally:
        for item in patches:
            item.stop()
    return runner, document


def test_every_finalized_artifact_hash_matches_the_file_after_run_returns(tmp_path):
    runner, document = stubbed_run(tmp_path)
    assert receipt.load_receipt(runner.dir / receipt.RECEIPT_NAME) == document
    assert "runner_log" in document["artifacts"]
    for name, item in document["artifacts"].items():
        path = runner.dir / item["path"]
        assert path.stat().st_size == item["bytes"], name
        assert receipt.file_sha256(path) == item["sha256"], name
    digest_line = (runner.dir / "receipt.sha256").read_text().split()
    assert digest_line[0] == receipt.file_sha256(runner.dir / receipt.RECEIPT_NAME)


# --- R4: bounded host capture and tracked checker containers -------------------------------------


def test_run_bounded_keeps_host_allocation_near_the_bound():
    script = "import sys; sys.stdout.write('x' * 4194304); sys.stderr.write('e' * 4194304)"
    docker = Docker(sys.executable)  # the wrapper is exercised with a trusted finite emitter
    tracemalloc.start()
    try:
        code, out, err, timed_out, truncated = docker.run_bounded("-c", script, timeout=60, max_bytes=1024)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert code == 0 and not timed_out and truncated
    assert len(out) == 1024 and len(err) == 1024
    assert peak < 1024 * 1024, peak  # two 64 KiB read buffers plus bookkeeping, never the 8 MiB emitted


def test_run_bounded_deadline_kills_and_reports_timeout():
    docker = Docker(sys.executable)
    start = time.monotonic()
    code, out, _err, timed_out, _ = docker.run_bounded(
        "-c", "import time; print('x', flush=True); time.sleep(30)", timeout=1, max_bytes=100
    )
    assert timed_out and code is None and out == b"x\n" and time.monotonic() - start < 15


def test_fb_check_timeout_is_the_submissions_failure_and_removes_the_checker(tmp_path):
    removed = []
    config = AttemptConfig("review-check", "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir()
    (runner.dir / "export" / "submission").mkdir(parents=True)
    runner.image = {"id": "sha256:" + HEX}
    with (
        patch.object(runner.docker, "run_bounded", return_value=(None, b"partial", b"", True, False)) as run,
        patch.object(runner.docker, "remove", side_effect=lambda name: removed.append(name) or True),
    ):
        result = runner.cb_check()
    argv = run.call_args.args
    assert "--rm" not in argv and "--name" in argv and "org.conveyorbench.attempt=1" in argv
    assert removed and removed[0].startswith("cb-check-review-check-")
    assert result == {"ran": True, "exit_code": None, "output_sha256": receipt.sha256_hex(b"partial")}
    assert runner.infra == [] and runner.checker is None
    # Agent performance is never an integrity failure: the trusted boundary stayed intact.
    assert all(c["ok"] for c in runner.checks), runner.checks
    assert any("timed out" in line for line in runner.log_lines)
    klass, reason, _ = outcome.classify(facts(submission_present=True, cb_check_exit=result["exit_code"]))
    assert (klass, reason) == ("NO_SUBMISSION", "cb_check_failed")


def test_fb_check_keeps_the_checker_for_cleanup_when_removal_fails(tmp_path):
    config = AttemptConfig("review-check", "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir()
    (runner.dir / "export" / "submission").mkdir(parents=True)
    runner.image = {"id": "sha256:" + HEX}
    with (
        patch.object(runner.docker, "run_bounded", return_value=(0, b"ok", b"", False, False)),
        patch.object(runner.docker, "remove", side_effect=[False, True]) as remove,
    ):
        runner.cb_check()
        assert runner.checker is not None and runner.checker.startswith("cb-check-review-check-")
        assert any(c["name"] == "checker_container_removed" and not c["ok"] for c in runner.checks)
        runner.cleanup()
    assert runner.checker is None and remove.call_count == 2


def test_freeze_with_unobservable_docker_state_is_infra_not_an_agent_ending(tmp_path):
    runner = runner_stub(tmp_path)
    with (
        patch.object(runner.docker, "inspect_state", return_value=None),
        patch.object(runner.docker, "pause"),
    ):
        assert runner.freeze(SimpleNamespace(poll=lambda: 0)) is None
    assert runner.infra == ["docker_failure"]
    runner = runner_stub(tmp_path / "second")
    states = iter([{"status": "running", "paused": False, "pid": 12345}, None])
    with (
        patch.object(runner.docker, "inspect_state", side_effect=lambda _: next(states)),
        patch.object(runner.docker, "pause", return_value=False),
    ):
        assert runner.freeze(SimpleNamespace(poll=lambda: 0)) is None
    assert runner.infra == ["docker_failure"]


def test_cleanup_removes_a_checker_left_behind(tmp_path):
    config = AttemptConfig("review-check", "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir()
    runner.checker = "cb-check-review-check-deadbeef"
    with patch.object(runner.docker, "remove", return_value=True) as remove:
        runner.cleanup()
    assert remove.call_args.args == ("cb-check-review-check-deadbeef",) and runner.checker is None


# --- bounded directory enumeration -------------------------------------------------------------


def test_snapshot_enumeration_stops_at_the_entry_budget(tmp_path):
    submission = tmp_path / "work" / "submission"
    submission.mkdir(parents=True)
    (submission / "SUBMISSION.toml").write_text("")
    for index in range(50):
        (submission / f"f{index:03d}.txt").write_text("x")
    root = os.open(tmp_path, os.O_PATH | os.O_DIRECTORY)
    try:
        seen = []
        real_scandir = os.scandir

        class Counting:
            def __init__(self, fd):
                self.it = real_scandir(fd)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.it.close()

            def __iter__(self):
                for entry in self.it:
                    seen.append(entry.name)
                    yield entry

        with patch.object(export.os, "scandir", Counting), pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root, max_entries=10)
        assert error.value.reason == "too_many_files"
        assert len(seen) == 11, "enumeration must stop right after the budget, not list everything"
        files, listing = export.snapshot_submission(root, max_entries=200)
        assert len(files) == 51 and len(listing) == 51
    finally:
        os.close(root)
