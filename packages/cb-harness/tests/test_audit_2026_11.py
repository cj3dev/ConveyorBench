"""Regressions for the 2026-11 sandbox audit (findings S1 to S6 and its observations).

One rule runs through all of them: INFRA_ERROR is retried and does not count (spec 05 §6.1), so
an outcome the agent can cause on purpose must never be recorded as INFRA_ERROR. Each test drives
the real gateway, runner and classifier in-process (fake upstream, simulated clocks, an injected
`docker inspect` or ptrace scope). No Docker, no network, nothing depends on this host's sysctls.
"""

import contextlib
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cb_harness.attempt import __main__ as attempt_cli
from cb_harness.attempt import export, outcome, receipt
from cb_harness.attempt import runner as runner_module
from cb_harness.attempt.dockerctl import Docker
from cb_harness.attempt.fake_upstream import gateway_config_toml, serve_fake_upstream
from cb_harness.attempt.runner import AttemptConfig, AttemptRunner, PreflightError
from cb_harness.gateway import telemetry as telemetry_module
from cb_harness.gateway.config import load_config
from cb_harness.gateway.server import GatewayServer
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import TokenRegistry
from test_attempt_units import sample_receipt

HEX = "c" * 64
ATTEMPT = "audit-attempt"
KEY = "audit-upstream-key-not-a-real-credential"
RATE = {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2}  # the runner's default
BODY = json.dumps(
    {"model": "fake-model", "max_tokens": 64, "messages": [{"role": "user", "content": "hi"}]}
).encode()


# --- helpers: the runner's file layout around an in-process gateway --------------------------------


def config_text(base_url, *, betas=(), max_log_bytes=None):
    text = gateway_config_toml(base_url, betas=betas)
    if max_log_bytes is None:
        return text
    setting = f"max_log_bytes = {max_log_bytes}\n"
    return (
        text.replace("[gateway]\n", "[gateway]\n" + setting, 1) if betas else "[gateway]\n" + setting + text
    )


@contextlib.contextmanager
def gateway(
    attempt_dir, *, base_url="http://127.0.0.1:9", spend_cap=10_000_000, betas=(), max_log_bytes=None
):
    """<attempt>/gateway/{tokens.json,logs/} as the runner lays it out. `clock` holds the
    simulated token-bucket seconds ([0]) and gateway wall clock ([1])."""
    attempt_dir = Path(attempt_dir)
    (attempt_dir / "gateway" / "logs").mkdir(parents=True)
    config_path = attempt_dir / "upstreams.toml"
    config_path.write_text(config_text(base_url, betas=betas, max_log_bytes=max_log_bytes))
    config = load_config(config_path, environ={"CB_FAKE_UPSTREAM_KEY": KEY})
    clock = [0.0, 1_800_000_000.0]
    registry = TokenRegistry(attempt_dir / "gateway" / "tokens.json", monotonic=lambda: clock[0])
    token = registry.mint(
        ATTEMPT,
        "fake",
        ["fake-model"],
        spend_cap,
        int(time.time()) + 7200,
        dict(RATE),
        max_output_tokens=4096,
    )
    telemetry = Telemetry(
        attempt_dir / "gateway" / "logs",
        secrets=[KEY],
        max_bytes=config.max_log_bytes,
        denial_burst=config.denial_log_burst,
        denial_interval=config.denial_log_interval,
    )
    sock = attempt_dir / "gw.sock"
    if len(str(sock).encode()) > 100:
        pytest.skip("tmp path too long for AF_UNIX")
    server = GatewayServer(("unix", str(sock)), config, registry, telemetry, clock=lambda: clock[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            token=token, sock=str(sock), config=config, config_path=config_path, clock=clock, dir=attempt_dir
        )
    finally:
        server.shutdown()
        server.drain(5, settle=5)
        server.server_close()
        thread.join(timeout=5)


def send(gw, method="GET", path="/v1/models", body=None, headers=(), advance=1.0):
    """One request, one simulated second later (inside the 60 requests/minute limit)."""
    gw.clock[0] += advance
    gw.clock[1] += advance
    head = [f"{method} {path} HTTP/1.1", "Host: gw", f"x-api-key: {gw.token}", "Connection: close", *headers]
    if body is not None:
        head += [
            "anthropic-version: 2023-06-01",
            "content-type: application/json",
            f"content-length: {len(body)}",
        ]
    raw = ("\r\n".join(head) + "\r\n\r\n").encode() + (body or b"")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(30)
        client.connect(gw.sock)
        client.sendall(raw)
        chunks = []
        while True:
            data = client.recv(65536)
            if not data:
                break
            chunks.append(data)
    head, _, payload = b"".join(chunks).partition(b"\r\n\r\n")
    return int(head.split()[1]), payload


def log_rows(attempt_dir, name="requests.jsonl"):
    path = Path(attempt_dir) / "gateway" / "logs" / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class StoppedGateway:
    """The already-stopped gateway child: close_gateway() needs only these three."""

    def __init__(self, ledger):
        self.ledger = Path(ledger)

    def stop(self):
        return 0

    def drained(self):
        return {"cancelled": 0, "forced": 0}

    def spent(self, attempt_id):
        data = json.loads(self.ledger.read_text())
        return sum(item["spent"] for item in data["tokens"].values() if item["attempt_id"] == attempt_id)

    def metered_spent(self, attempt_id):
        data = json.loads(self.ledger.read_text())
        return sum(
            item.get("metered_spent", 0)
            for item in data["tokens"].values()
            if item["attempt_id"] == attempt_id
        )


def runner_close(gw, *, spend_cap=10_000_000, end_ms=None):
    """The real AttemptRunner.close_gateway() over the logs and ledger the gateway left."""
    config = AttemptConfig(
        ATTEMPT, "fake-agent", "fake-model", "fake", str(gw.config_path), spend_cap_micro_usd=spend_cap
    )
    runner = AttemptRunner(config, gw.dir)
    runner.gateway = StoppedGateway(gw.dir / "gateway" / "tokens.json")
    runner.spend_cap = spend_cap
    runner.gateway_config_sha256 = runner.token_digest = HEX
    runner.provider_name, runner.endpoint = "anthropic", "http://127.0.0.1:9"
    runner.token_expires_at = int(time.time()) + 100
    runner.revoked_utc_ms = int(time.time() * 1000)
    block, cap_reached = runner.close_gateway(end_ms or int(gw.clock[1] * 1000) + 1)
    return block, cap_reached, runner


def classify(**overrides):
    facts = {
        "harness_exit_code": 0,
        "cutoff_reached": False,
        "killed_by_runner": False,
        "oom_killed": False,
        "submission_present": True,
        "export_rejection": None,
        "cb_check_exit": 0,
        "spend_cap_denied": False,
        "throttle_ms": 0,
        "wall_clock_s": 3600,
        "infra_signals": (),
    }
    facts.update(overrides)
    return outcome.classify(outcome.Facts(**facts))[:2]


def preflight_runner(tmp_path, monkeypatch, *, scope=1, toml=None, **overrides):
    """A runner whose preflight talks to a stub daemon and reads an injected ptrace scope."""
    config_path = tmp_path / "gateway.toml"
    config_path.write_text(toml or gateway_config_toml("http://127.0.0.1:9"))
    settings = {"spend_cap_micro_usd": 1000, "environ": {"CB_FAKE_UPSTREAM_KEY": KEY}, **overrides}
    config = AttemptConfig("audit-pre", "fake-agent", "fake-model", "fake", str(config_path), **settings)
    runner = AttemptRunner(config, tmp_path / "attempt")
    monkeypatch.setattr(runner_module, "host_ptrace_scope", lambda: scope)
    monkeypatch.setattr(
        runner.docker,
        "info",
        lambda: {"docker_server_version": "stub", "runtime": "stub", "kernel": "stub", "vcpus": 4},
    )
    image = {
        "reference": config.image,
        "id": "sha256:" + HEX,
        "created": "2026-11-22",
        "repo_digests": [],
        "labels": {"org.conveyorbench.image": "agent"},
    }
    monkeypatch.setattr(runner.docker, "image_inspect", lambda reference: image)
    monkeypatch.setattr(runner.docker, "running_attempts", list)
    monkeypatch.setattr(runner.docker, "reap_stale", list)
    monkeypatch.setattr(runner_module.shutil, "disk_usage", lambda path: SimpleNamespace(free=64 * 2**30))
    return runner


# --- S1: free requests cannot turn the request log into "lost telemetry" ----------------------------


def test_s1_get_refuses_unlisted_beta_and_logs_no_caller_string(tmp_path):
    marker = "A" * 4092
    with gateway(tmp_path / "a") as gw:
        status, body = send(gw, headers=[f"anthropic-beta: {marker}"])
        assert status == 403 and b"beta_denied" in body
        assert send(gw)[0] == 200  # a plain model listing still works
    rows = [row for row in log_rows(gw.dir) if row.get("denied_reason") == "beta_denied"]
    assert len(rows) == 1
    assert rows[0]["beta_values"] == [] and rows[0]["beta_values_dropped"] == 1
    assert (
        rows[0]["beta_values_dropped_sha256"]
        == hashlib.sha256(json.dumps(marker).encode() + b"\n").hexdigest()
    )
    for path in (gw.dir / "gateway" / "logs").iterdir():
        data = path.read_bytes()
        assert b"AAAAAAAA" not in data, path.name
        assert max(len(line) for line in data.splitlines()) < 2048, path.name


def test_s1_only_allowlisted_beta_values_are_logged(tmp_path):
    with (
        serve_fake_upstream(key=KEY, echo_key=False) as upstream,
        gateway(tmp_path / "a", base_url=upstream.base_url, betas=("listed-beta",)) as gw,
    ):
        assert send(gw, "POST", "/v1/messages", BODY, ["anthropic-beta: listed-beta"])[0] == 200
        assert (
            send(gw, "POST", "/v1/messages", BODY, ["anthropic-beta: listed-beta, caller-chosen-text"])[0]
            == 403
        )
        assert send(gw, headers=["anthropic-beta: listed-beta"])[0] == 200
    rows = [row for row in log_rows(gw.dir) if row.get("event") != "request_start"]
    assert [row["beta_values"] for row in rows] == [["listed-beta"]] * 3
    assert [row["beta_values_dropped"] for row in rows] == [0, 1, 0]
    assert rows[0]["beta_values_dropped_sha256"] is None and len(rows[1]["beta_values_dropped_sha256"]) == 64
    assert b"caller-chosen-text" not in b"".join(
        p.read_bytes() for p in (gw.dir / "gateway" / "logs").iterdir()
    )


def test_s1_refused_beta_flood_is_sampled_not_logged_per_request(tmp_path):
    with gateway(tmp_path / "a") as gw:
        statuses = {send(gw, headers=["anthropic-beta: " + "B" * 4000])[0] for _ in range(60)}
    assert statuses == {403}
    live = gw.dir / "gateway" / "logs" / "requests.jsonl"
    assert live.stat().st_size < 12 * telemetry_module.MAX_REQUEST_ROW_BYTES  # 10 rows, then one pending run
    summary = summarize(str(live), ledger=str(gw.dir / "gateway" / "tokens.json"))[ATTEMPT]
    assert summary["denied_by_reason"] == {"beta_denied": 60} and summary["rows_incomplete"] is False


def test_s1_one_rotation_keeps_every_row_and_is_not_an_infra_signal(tmp_path):
    """The audit's flood, minus the oversized rows: the log rotates once and nothing is lost."""
    with gateway(tmp_path / "a", max_log_bytes=512 * 1024) as gw:
        backup = gw.dir / "gateway" / "logs" / "requests.jsonl.1"
        sent = 0
        while not backup.exists():
            assert send(gw)[0] == 200
            sent += 1
            assert sent < 1000, "the log never rotated"
        for _ in range(3):
            assert send(gw)[0] == 200
        sent += 3
    block, _, runner = runner_close(gw)
    summary = block["summary"]
    assert summary["requests"] == sent and summary["denied"] == 0 and summary["cost_micro_usd"] == 0
    assert summary["rows_incomplete"] is False
    assert runner.infra == []
    assert classify(infra_signals=tuple(runner.infra)) == ("SUBMITTED", "harness_exit_zero")
    # Both halves of the log, and nothing else, are what the summary was computed from: hashed.
    assert {"requests_log", "requests_log_backup"} <= set(runner.artifacts)
    assert runner.artifacts["requests_log_backup"]["sha256"] == receipt.file_sha256(backup)
    assert runner.artifacts["requests_log_backup"]["path"] == "gateway/logs/requests.jsonl.1"


def test_s1_an_overwritten_backup_is_real_loss_and_is_flagged(tmp_path):
    telemetry = Telemetry(tmp_path, max_bytes=64 * 1024)  # 12 KiB per request file
    row = {"attempt": "a", "start_utc_ms": 1, "status": 200, "request_start_utc_ms": 1, "pad": "x" * 900}
    live, backup, marker = (
        tmp_path / "requests.jsonl",
        tmp_path / "requests.jsonl.1",
        tmp_path / "requests.incomplete",
    )
    written = 0
    while not backup.exists():
        telemetry.write({**row, "request_id": f"r{written}"})
        written += 1
    assert not marker.exists()
    assert summarize(str(live))["a"]["rows_incomplete"] is False
    assert summarize(str(live))["a"]["requests"] == written
    first_backup = backup.read_bytes()
    while backup.read_bytes() == first_backup:
        telemetry.write({**row, "request_id": f"r{written}"})
        written += 1
    assert marker.exists()
    summary = summarize(str(live))["a"]
    assert summary["rows_incomplete"] is True and summary["requests"] < written


def test_s1_a_request_row_never_exceeds_its_bound(tmp_path):
    telemetry = Telemetry(tmp_path)
    row = {
        "attempt": "a",
        "start_utc_ms": 5,
        "status": 200,
        "request_id": "r" * 32,
        "request_start_utc_ms": 5,
        "cost_micro_usd": 141,
        "model_upstream": "m" * 100_000,
        "beta_values": ["b" * 4000] * 32,
        "provenance": {"model_configured": "c" * 100_000, "settings": {"reasoning_effort": "e" * 100_000}},
    }
    telemetry.write(row)
    line = (tmp_path / "requests.jsonl").read_bytes()
    assert len(line) <= telemetry_module.MAX_REQUEST_ROW_BYTES
    kept = json.loads(line)
    assert kept["row_compacted"] is True and kept["beta_values"] == []
    assert (kept["attempt"], kept["request_id"], kept["cost_micro_usd"], kept["status"]) == (
        "a",
        "r" * 32,
        141,
        200,
    )
    assert not (tmp_path / "requests.incomplete").exists()
    assert summarize(str(tmp_path / "requests.jsonl"))["a"]["cost_micro_usd"] == 141


def test_s1_start_and_suppression_rows_fit_the_bounds_preflight_assumes(tmp_path):
    telemetry = Telemetry(tmp_path)
    telemetry.request_started("a" * 64, 1_800_000_000_000, "f" * 32)
    for _ in range(12):
        telemetry.write(
            {"attempt": "a" * 64, "start_utc_ms": 1_800_000_000_000, "status": 429, "denied_reason": "r" * 64}
        )
    assert (
        len((tmp_path / "requests.jsonl").read_bytes().splitlines()[0])
        <= telemetry_module.MAX_START_ROW_BYTES
    )
    pending = (tmp_path / "requests-suppressed.jsonl").read_bytes()
    assert 0 < len(pending) <= telemetry_module.MAX_SUPPRESSION_ROW_BYTES

    # The formal aggregate keeps enough validated provenance to remain attributable.
    formal = Telemetry(tmp_path / "formal", denial_burst=1)
    formal_row = {
        "attempt": "a" * 128,
        "start_utc_ms": 1_800_000_000_000,
        "status": 403,
        "denied_reason": "request_profile_mismatch",
        "provenance": {
            "model_configured": "m" * 128,
            "pricing_id": "f" * 16,
            "pricing_source": "s" * 64,
            "pricing_as_of": "2026-11-23",
            "service_tier_effective": "priority",
            "settings": {
                "service_tier_requested": "unrequested",
                "reasoning_effort": "ultra",
                "thinking_type": "adaptive",
                "thinking_budget_tokens": 10**11,
            },
            "usage_complete": False,
            "reasoning_tokens": None,
            "cost_basis": "not_charged",
        },
    }
    formal.write(formal_row)
    formal.write(formal_row)
    aggregate = (tmp_path / "formal" / "requests-suppressed.jsonl").read_bytes()
    assert 0 < len(aggregate) <= telemetry_module.MAX_SUPPRESSION_ROW_BYTES
    assert not (tmp_path / "formal" / "requests.incomplete").exists()


def test_s1_preflight_refuses_a_rate_the_request_log_cannot_hold(tmp_path, monkeypatch):
    runner = preflight_runner(tmp_path, monkeypatch)
    runner.preflight()  # the default 60 requests/minute for an hour fits the default 80 MiB log
    worst = telemetry_module.request_log_worst_case_bytes(RATE, 3600 + 60)
    assert worst <= telemetry_module.request_log_kept_bytes(80 * 1024 * 1024)
    for name, overrides, toml in (
        ("fast", {"rate": {**RATE, "requests_per_minute": 600}}, None),
        ("long", {"wall_clock_s": 8 * 3600}, None),
        ("small", {}, config_text("http://127.0.0.1:9", max_log_bytes=8 * 1024 * 1024)),
    ):
        (tmp_path / name).mkdir()
        refused = preflight_runner(tmp_path / name, monkeypatch, toml=toml, **overrides)
        with pytest.raises(PreflightError, match="request log too small"):
            refused.preflight()


# --- S2: the export never depends on init's state at the cutoff ------------------------------------

STAND_IN_INIT = """
import ctypes, signal, sys
sys.stdin.readline()                      # wait for the "agent" to act
assert ctypes.CDLL(None).prctl(4, 0) == 0  # PR_SET_DUMPABLE, 0: what the audit injected with ptrace
sys.stdout.write("non-dumpable\\n"); sys.stdout.flush()
while True:
    signal.pause()
"""


@pytest.fixture
def stand_in_init():
    """A same-uid process standing in for the container's PID 1; .hide() makes it non-dumpable."""
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", STAND_IN_INIT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )

    def hide():
        process.stdin.write("go\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "non-dumpable"
        try:
            os.close(export.open_container_root(process.pid))
        except PermissionError:
            return
        pytest.skip("this user can open /proc/<pid>/root of a non-dumpable process (root or CAP_SYS_PTRACE)")

    process.hide = hide
    try:
        yield process
    finally:
        process.kill()
        process.wait(timeout=10)
        process.stdin.close()
        process.stdout.close()


def export_runner(tmp_path):
    config = AttemptConfig(ATTEMPT, "fake-agent", "fake-model", "fake", "/unused", docker="/bin/false")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir(parents=True)
    runner.container = "audit-stub"
    return runner


def test_s2_a_handle_taken_before_the_harness_survives_a_non_dumpable_init(tmp_path, stand_in_init):
    tmp_path = Path(os.path.realpath(tmp_path))  # the walk refuses symlinked components
    (tmp_path / "work" / "submission").mkdir(parents=True)
    (tmp_path / "work" / "submission" / "SUBMISSION.toml").write_text("name = 'x'\n")
    handle = export.open_container_root(stand_in_init.pid)  # what start_container() keeps
    stand_in_init.hide()
    with pytest.raises(PermissionError):
        export.open_container_root(stand_in_init.pid)
    # The held handle still walks the tree (here: the host root the stand-in lives in).
    parts = (*tmp_path.parts[1:], "work", "submission", "SUBMISSION.toml")
    assert export.read_file_at(handle, parts, 1024) == b"name = 'x'\n"
    runner = export_runner(tmp_path)
    runner.root_fd, runner.init_pid = handle, stand_in_init.pid
    result = runner.export({"pid": stand_in_init.pid, "paused": True})
    assert runner.infra == [] and runner.root_fd is None
    assert {c["name"]: c["ok"] for c in runner.checks}["init_pid_unchanged"] is True
    assert not any(c["name"] == "proc_root_readable" and not c["ok"] for c in runner.checks)
    # The stand-in's root has no /work/submission; what matters is whose outcome it is.
    assert (
        classify(submission_present=result["present"], infra_signals=tuple(runner.infra))[0]
        == "NO_SUBMISSION"
    )


def test_s2_a_permission_error_at_export_is_the_agents_rejection_not_a_docker_failure(
    tmp_path, stand_in_init
):
    stand_in_init.hide()
    runner = export_runner(tmp_path)
    result = runner.export({"pid": stand_in_init.pid, "paused": True})
    assert result["rejection"] == "unreadable" and runner.infra == []
    assert classify(
        submission_present=result["present"],
        export_rejection=result["rejection"],
        infra_signals=tuple(runner.infra),
    ) == ("NO_SUBMISSION", "export_rejected:unreadable")


def test_s2_a_vanished_init_is_still_infrastructure(tmp_path):
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=30)
    runner = export_runner(tmp_path)
    runner.export({"pid": gone.pid, "paused": True})  # nothing in a frozen container can do this
    assert runner.infra == ["docker_failure"]


def started_container(tmp_path, *, sandbox="expected", state=None):
    """start_container() against a stub daemon; returns (runner, PreflightError or None)."""
    config = AttemptConfig(ATTEMPT, "fake-agent", "fake-model", "fake", "/unused")
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir(parents=True)
    runner.image = {"id": "sha256:" + HEX}
    runner.budget_minutes = 60
    runner.socket_dir = tmp_path / "sock"
    observed = runner.expected_sandbox() if sandbox == "expected" else sandbox
    state = state or {"status": "running", "paused": False, "pid": os.getpid()}
    error = None
    with (
        patch.object(runner.docker, "run", return_value=(0, b"", b"")),
        patch.object(runner.docker, "logs", return_value=b"cb-attempt-init: ready sha=abc files=1 bytes=1\n"),
        patch.object(runner.docker, "inspect_state", return_value=state),
        patch.object(runner.docker, "inspect_sandbox", return_value=observed),
    ):
        try:
            runner.start_container()
        except PreflightError as caught:
            error = caught
    return runner, error


def test_s2_start_container_takes_the_root_handle_before_anything_else_runs(tmp_path):
    runner, error = started_container(tmp_path)
    assert error is None and runner.init_pid == os.getpid()
    assert os.fstat(runner.root_fd).st_ino == os.stat("/").st_ino
    assert {c["name"]: c["ok"] for c in runner.checks}["proc_root_readable"] is True
    handle = runner.root_fd
    runner.container = None
    runner.cleanup()  # no export happened: the handle is released, not leaked
    assert runner.root_fd is None
    with pytest.raises(OSError):
        os.fstat(handle)


def test_s2_an_unreadable_root_before_the_harness_is_infrastructure_and_stops_the_attempt(tmp_path):
    runner, error = started_container(tmp_path, state={"status": "running", "paused": False, "pid": 0})
    assert error is not None and runner.infra == ["docker_failure"] and runner.root_fd is None


# --- S2/S3: same-uid ptrace is closed by the host, checked in preflight ----------------------------


def test_host_ptrace_scope_reads_the_sysctl(tmp_path):
    for text, expected in (("1\n", 1), ("0\n", 0), ("3", 3), ("", None), ("yes\n", None), ("-1\n", None)):
        (tmp_path / "scope").write_text(text)
        assert runner_module.host_ptrace_scope(tmp_path / "scope") == expected
    assert runner_module.host_ptrace_scope(tmp_path / "missing") is None


@pytest.mark.parametrize("scope", [0, None])
def test_s2_s3_preflight_refuses_an_unrestricted_ptrace_scope(tmp_path, monkeypatch, scope):
    runner = preflight_runner(tmp_path, monkeypatch, scope=scope)
    with pytest.raises(PreflightError, match="ptrace_scope.*sudo sysctl kernel.yama.ptrace_scope=1"):
        runner.preflight()
    assert not runner.dir.exists()  # refused before anything was created: the operator can rerun


@pytest.mark.parametrize("scope", [1, 2, 3])
def test_s2_s3_a_restricted_ptrace_scope_passes_and_is_recorded(tmp_path, monkeypatch, scope):
    runner = preflight_runner(tmp_path, monkeypatch, scope=scope)
    runner.preflight()
    assert runner.ptrace_scope == scope
    assert [c["ok"] for c in runner.checks if c["name"] == "host_ptrace_scope_restricted"] == [True]


def test_s3_cutoff_does_no_container_work_before_revoke_and_freeze(tmp_path, monkeypatch):
    config = AttemptConfig(
        "stopped-at-cutoff",
        "fake-agent",
        "fake-model",
        "fake",
        "/unused",
        wall_clock_s=60,
    )
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.dir.mkdir()
    runner.container = "stub"
    runner.gateway = SimpleNamespace(alive=lambda: True)
    process = SimpleNamespace(poll=lambda: None)
    times = iter((100.0, 160.0))
    monkeypatch.setattr(runner_module.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(
        runner.docker,
        "top",
        lambda _: pytest.fail("cutoff must not inspect the live container before revoke/freeze"),
    )

    assert runner.watch(process) == (None, True)
    assert classify(
        harness_exit_code=None,
        cutoff_reached=True,
        killed_by_runner=True,
    ) == ("BUDGET_EXHAUSTED", "wall_clock")


@pytest.mark.parametrize("scope", [0, None])
def test_s2_s3_the_override_runs_but_fails_the_integrity_check(tmp_path, monkeypatch, scope):
    runner = preflight_runner(tmp_path, monkeypatch, scope=scope, allow_ptrace_scope_0=True)
    runner.preflight()
    assert [c["ok"] for c in runner.checks if c["name"] == "host_ptrace_scope_restricted"] == [False]
    document = sample_receipt()
    document["host"]["ptrace_scope"] = runner.ptrace_scope
    document["integrity"] = {"all_ok": all(c["ok"] for c in runner.checks), "checks": runner.checks}
    receipt.validate_receipt(document)
    assert document["integrity"]["all_ok"] is False  # the records lane refuses to publish this


def test_s2_s3_cli_passes_the_override_and_the_receipt_types_the_host_value(tmp_path, monkeypatch):
    seen = {}

    def fake_run(config, out):
        seen["allow"] = config.allow_ptrace_scope_0
        raise PreflightError("stop here")

    monkeypatch.setattr(attempt_cli, "run_attempt", fake_run)
    base = ["run", "--attempt-id", "a", "--out", str(tmp_path / "o"), "--gateway-config", "/unused"]
    base += ["--harness", "fake-agent", "--model", "m", "--upstream", "u"]
    assert attempt_cli.main(base) == 2 and seen["allow"] is False
    assert attempt_cli.main([*base, "--allow-ptrace-scope-0"]) == 2 and seen["allow"] is True
    for value, valid in (
        (0, True),
        (1, True),
        (receipt.not_observed("x"), True),
        (-1, False),
        ("1", False),
        (True, False),
    ):
        document = sample_receipt()
        document["host"]["ptrace_scope"] = value
        if valid:
            receipt.validate_receipt(document)
        else:
            with pytest.raises(receipt.ReceiptError, match="ptrace_scope"):
                receipt.validate_receipt(document)
    document = sample_receipt()
    del document["host"]["ptrace_scope"]
    with pytest.raises(receipt.ReceiptError, match="host"):
        receipt.validate_receipt(document)


# --- S4: only a wait that a retry ends is provider throttle ----------------------------------------


def failure(start, *, request_id, status=429, retry_after_ms=None, oversized=None):
    return {
        "attempt": "a",
        "start_utc_ms": start,
        "request_start_utc_ms": start,
        "response_end_utc_ms": start,
        "request_id": request_id,
        "status": status,
        "upstream_status": status,
        "retry_after_ms": retry_after_ms,
        "input_over_declared_limit": oversized,
    }


def start_row(start, request_id):
    return {"event": "request_start", "attempt": "a", "start_utc_ms": start, "request_id": request_id}


def test_s4_idle_time_after_a_provider_error_counts_zero():
    rows = [failure(1_000, request_id="f1")]
    summary = summarize(rows, attempt_ends={"a": 601_000})["a"]
    assert summary["throttle_ms"] == 0 and summary["throttle_incomplete"] is False
    # Before the attempt end is known a retry may still come: zero so far, and flagged.
    assert summarize(rows)["a"]["throttle_incomplete"] is True


@pytest.mark.parametrize(
    "retry_at,retry_after_ms,expected",
    [(6_000, None, 5_000), (91_000, None, 60_000), (31_200, 30_000, 30_000), (11_000, 30_000, 10_000)],
)
def test_s4_a_wait_counts_up_to_the_retry_that_follows_it(retry_at, retry_after_ms, expected):
    rows = [failure(1_000, request_id="f1", retry_after_ms=retry_after_ms), start_row(retry_at, "ok")]
    assert summarize(rows, attempt_ends={"a": 3_600_000})["a"]["throttle_ms"] == expected


def test_s4_the_audits_single_provoked_error_no_longer_buys_a_minute(tmp_path):
    with (
        serve_fake_upstream(key=KEY, echo_key=False) as upstream,
        gateway(tmp_path / "a", base_url=upstream.base_url) as gw,
    ):
        upstream.status = 429
        assert send(gw, "POST", "/v1/messages", BODY)[0] == 429
        gw.clock[1] += 3000  # the agent computes locally for the rest of the hour
    block, _, runner = runner_close(gw)
    assert block["summary"]["upstream_429"] == 1 and block["throttle_ms"] == 0
    assert block["summary"]["throttle_incomplete"] is False and runner.infra == []


def test_s4_a_429_for_a_request_above_the_declared_input_limit_is_not_throttle(tmp_path):
    big = json.dumps(
        {"model": "fake-model", "max_tokens": 64, "messages": [{"role": "user", "content": "x" * 250_000}]}
    ).encode()  # the fake model declares max_input_tokens = 200000
    totals = {}
    for name, body in (("oversized", big), ("ordinary", BODY)):
        with (
            serve_fake_upstream(key=KEY, echo_key=False) as upstream,
            gateway(tmp_path / name, base_url=upstream.base_url) as gw,
        ):
            upstream.status = 429
            for _ in range(14):
                assert send(gw, "POST", "/v1/messages", body, advance=59.0)[0] == 429
        block, _, runner = runner_close(gw)
        totals[name] = (block["throttle_ms"], block["summary"]["upstream_429_oversized"], runner.infra)
        flags = {
            row["input_over_declared_limit"] for row in log_rows(gw.dir) if row.get("upstream_status") == 429
        }
        assert flags == {name == "oversized"}
    assert totals["oversized"] == (0, 14, [])
    assert classify(throttle_ms=totals["oversized"][0]) == ("SUBMITTED", "harness_exit_zero")
    # What the rule does not decide: errors the size rule cannot explain, each retried within the
    # cap, still count (13 waits of 59 s). Whether a provider error was provoked is not observable.
    assert totals["ordinary"] == (13 * 59_000, 0, [])


def test_s4_only_a_429_is_excused_by_request_size():
    rows = [failure(1_000, request_id="f1", status=529, oversized=True), start_row(6_000, "ok")]
    assert summarize(rows, attempt_ends={"a": 3_600_000})["a"]["throttle_ms"] == 5_000


def test_s4_repeated_stream_timeouts_cannot_create_an_infrastructure_retry():
    rows = []
    for index in range(13):
        start = index * 120_000
        rows.append(
            {
                "attempt": "a",
                "start_utc_ms": start,
                "request_start_utc_ms": start,
                "response_end_utc_ms": start + 60_000,
                "request_id": f"timeout-{index}",
                "status": 504,
                "upstream_status": None,
                "provider_contacted": True,
                "provider_transport_failure": True,
                "denied_reason": "upstream_timeout",
            }
        )
        rows.append(start_row(start + 120_000, f"retry-{index}"))
    total = summarize(rows, attempt_ends={"a": 1_561_000})["a"]["throttle_ms"]
    assert total == 0
    assert classify(throttle_ms=total) == ("SUBMITTED", "harness_exit_zero")


# --- S5 and observation 1: "spend cap reached" comes from the ledger and the whole log -------------


@pytest.mark.parametrize("junk", [0, 10])
def test_s5_a_cap_denial_hidden_behind_junk_denials_still_counts(tmp_path, junk):
    with (
        serve_fake_upstream(key=KEY, echo_key=False) as upstream,
        gateway(tmp_path / "a", base_url=upstream.base_url, spend_cap=200) as gw,
    ):
        assert [send(gw, "POST", "/v1/messages", BODY)[0] for _ in range(2)] == [
            200,
            200,
        ]  # 141 micro-USD each
        assert {send(gw, "POST", "/v1/nope", BODY)[0] for _ in range(junk)} <= {403}
        status, body = send(gw, "POST", "/v1/messages", BODY)
        assert status == 429 and b"budget_exhausted" in body
    live = [row.get("denied_reason") for row in log_rows(gw.dir)]
    assert live.count("budget_exhausted") == (0 if junk else 1)  # the attack keeps it out of the live file
    block, cap_reached, runner = runner_close(gw, spend_cap=200)
    assert block["summary"]["denied_by_reason"].get("budget_exhausted") == 1
    assert block["summary"]["denied_by_reason"].get("route_denied", 0) == junk
    assert cap_reached is True and runner.infra == []
    assert classify(spend_cap_denied=cap_reached) == ("BUDGET_EXHAUSTED", "spend_cap")
    if junk:
        assert "requests_suppressed" in runner.artifacts  # the snapshot the count came from is hashed


def test_s5_the_ledger_alone_shows_a_reached_cap_and_a_free_attempt_shows_none(tmp_path):
    with (
        serve_fake_upstream(key=KEY, echo_key=False) as upstream,
        gateway(tmp_path / "a", base_url=upstream.base_url, spend_cap=200) as gw,
    ):
        assert [send(gw, "POST", "/v1/messages", BODY)[0] for _ in range(2)] == [200, 200]
    block, cap_reached, _ = runner_close(gw, spend_cap=200)
    assert block["ledger_spend_micro_usd"] >= 200 and block["summary"]["denied"] == 0 and cap_reached is True
    with gateway(tmp_path / "b") as gw:
        assert send(gw)[0] == 200
    assert runner_close(gw)[1] is False


def test_s5_a_denial_without_settled_spend_does_not_excuse_a_later_crash(tmp_path, monkeypatch):
    root = tmp_path / "attempt"
    logs = root / "gateway" / "logs"
    logs.mkdir(parents=True)
    (logs / "requests.jsonl").write_text(
        json.dumps(
            {
                "attempt": ATTEMPT,
                "request_start_utc_ms": None,
                "denied_reason": "settings_mismatch",
                "provenance": {
                    "settings": {"temperature_milli": 123, "top_p_milli": "unrequested"}
                },
            }
        )
        + "\n"
    )
    (root / "gateway" / "tokens.json").write_text('{"tokens":{}}')
    runner = AttemptRunner(
        AttemptConfig(ATTEMPT, "fake-agent", "fake-model", "fake", "/unused"), root
    )
    runner.spend_cap = 100
    runner.gateway = SimpleNamespace(
        stop=lambda: 0,
        drained=lambda: {"cancelled": 0, "forced": 0},
        spent=lambda _: 0,
        metered_spent=lambda _: 0,
    )
    runner.gateway_config_sha256 = runner.token_digest = HEX
    runner.provider_name, runner.endpoint = "fake", "http://127.0.0.1:9"
    runner.token_expires_at = 2_000_000_000
    runner.revoked_utc_ms = 1_000
    monkeypatch.setattr(
        runner_module.gateway_telemetry,
        "summarize",
        lambda *args, **kwargs: {
            ATTEMPT: {
                "denied_by_reason": {"budget_exhausted": 1},
                "rows_incomplete": False,
                "cost_mismatch": False,
                "throttle_ms": 0,
            }
        },
    )
    _, cap_reached = runner.close_gateway(1_000)
    assert cap_reached is False
    assert runner.observed_settings["temperature_milli"]["status"] == "not_observed"
    assert classify(harness_exit_code=1, spend_cap_denied=cap_reached) == (
        "AGENT_ERROR",
        "harness_exit_nonzero",
    )


def test_s5_a_reservation_upper_bound_enforces_safety_but_does_not_excuse_a_crash(tmp_path):
    registry = TokenRegistry(tmp_path / "tokens.json", clock=lambda: 0, monotonic=lambda: 0)
    token = registry.mint(ATTEMPT, "fake", ["fake-model"], 50, 100, RATE)
    attempt = registry.authenticate(token)
    permit = registry.acquire(attempt, reserve=100)
    assert not isinstance(permit, str)
    assert registry.release(permit, cost=100, metered=False)
    assert attempt.spent == 100 and attempt.metered_spent == 0
    assert registry.acquire(attempt, reserve=1) == "budget_exhausted"
    assert classify(
        harness_exit_code=1,
        spend_cap_denied=attempt.metered_spent >= attempt.spend_cap_micro_usd,
    ) == ("AGENT_ERROR", "harness_exit_nonzero")


def test_off_plan_denial_is_visible_but_uses_sealed_settings_for_publication():
    row = {
        "attempt": ATTEMPT,
        "start_utc_ms": 1_000,
        "request_start_utc_ms": None,
        "status": 403,
        "upstream_status": None,
        "denied_reason": "settings_mismatch",
        "provenance": {
            "model_configured": "fake-model",
            "settings": {
                "reasoning_effort": "high",
                "thinking_type": "unrequested",
                "thinking_budget_tokens": "unrequested",
                "service_tier_requested": "unrequested",
            },
        },
    }
    summary = summarize([row], attempt_ends={ATTEMPT: 2_000})[ATTEMPT]
    assert summary["denied_by_reason"] == {"settings_mismatch": 1}
    assert summary["configurations"][0]["reasoning_effort"] == "high"
    assert summary["unattributed_requests"] == 0


def test_observation_1_a_reached_spend_cap_wins_over_a_nonzero_harness_exit():
    assert classify(harness_exit_code=1, spend_cap_denied=True) == ("BUDGET_EXHAUSTED", "spend_cap")
    assert classify(harness_exit_code=1) == ("AGENT_ERROR", "harness_exit_nonzero")
    # The submission is still judged like any budget ending, and an OOM stays the agent's error.
    assert classify(harness_exit_code=1, spend_cap_denied=True, cb_check_exit=1) == (
        "NO_SUBMISSION",
        "cb_check_failed",
    )
    assert classify(harness_exit_code=137, spend_cap_denied=True, oom_killed=True) == (
        "AGENT_ERROR",
        "container_oom",
    )


def test_observation_2_a_zero_or_missing_cap_is_refused_instead_of_denying_every_request(
    tmp_path, monkeypatch
):
    unpriced = gateway_config_toml("http://127.0.0.1:9", priced=False)
    for name, cap in (("none", None), ("zero", 0)):
        (tmp_path / name).mkdir()
        runner = preflight_runner(tmp_path / name, monkeypatch, toml=unpriced, spend_cap_micro_usd=cap)
        with pytest.raises(PreflightError, match="positive"):
            runner.preflight()
    (tmp_path / "ok").mkdir()
    runner = preflight_runner(tmp_path / "ok", monkeypatch, toml=unpriced, spend_cap_micro_usd=1)
    runner.preflight()
    assert runner.spend_cap == 1


def test_observation_3_the_token_is_minted_at_harness_start_so_setup_time_cannot_expire_it(
    tmp_path, monkeypatch
):
    config = AttemptConfig(
        ATTEMPT, "fake-agent", "fake-model", "fake", "/unused", wall_clock_s=3600, grace_s=60
    )
    runner = AttemptRunner(config, tmp_path / "attempt")
    runner.spend_cap = 1000
    minted = []
    runner.gateway = SimpleNamespace(mint=lambda *args: minted.append(args) or ("token", HEX))
    monkeypatch.setattr(runner_module.time, "time", lambda: 5_000_000.0)  # long after the gateway started
    assert runner.mint_token() == "token"
    assert runner.token_expires_at == minted[0][4] == 5_000_000 + 3600 + 60 + 60
    # Order inside run(): every verification container has finished before the token exists.
    order = []
    names = (
        "start_gateway",
        "start_container",
        "verify_task_pack",
        "harness_identity",
        "mint_token",
        "start_harness",
    )

    def record(name):
        def call(*args, **kwargs):
            order.append(name)
            if name == "start_harness":
                raise PreflightError("stop here")
            return ("v", "b") if name == "harness_identity" else "token" if name == "mint_token" else {}

        return call

    runner.api_style, runner.prompt = "anthropic", "prompt"
    patches = [patch.object(runner, name, side_effect=record(name)) for name in names]
    patches += [patch.object(runner, "preflight"), patch.object(runner, "cleanup")]
    with contextlib.ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        with pytest.raises(PreflightError, match="stop here"):
            runner.run()
    assert order == list(names)


# --- S6: the sandbox integrity checks ask the daemon and can fail ----------------------------------

REAL_INSPECT = [
    {
        "Image": "sha256:" + HEX,
        "Config": {"User": "1000:1000", "Volumes": None},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "SecurityOpt": ["no-new-privileges"],
            "Tmpfs": {"/work": "rw,size=1,uid=1000,gid=1000,mode=0755"},
            "Binds": ["/run/user/1000/cb-gw-x:/run/cb:ro"],
        },
        "Mounts": [
            {
                "Type": "bind",
                "Source": "/run/user/1000/cb-gw-x",
                "Destination": "/run/cb",
                "Mode": "ro",
                "RW": False,
            }
        ],
    }
]


def test_s6_inspect_sandbox_reads_the_daemons_record():
    docker = Docker("/bin/false")
    with patch.object(docker, "run", return_value=(0, json.dumps(REAL_INSPECT).encode(), b"")) as run:
        observed = docker.inspect_sandbox("name")
    assert run.call_args.args[:3] == ("inspect", "--type", "container")
    assert observed == {
        "image": "sha256:" + HEX,
        "network_mode": "none",
        "readonly_rootfs": True,
        "privileged": False,
        "cap_drop": ["ALL"],
        "cap_add": [],
        "security_opt": ["no-new-privileges"],
        "tmpfs": {"/work": "rw,size=1,uid=1000,gid=1000,mode=0755"},
        "mounts": [("bind", "/run/user/1000/cb-gw-x", "/run/cb", False)],
        "user": "1000:1000",
    }
    for code, out in ((1, b""), (0, b"not json"), (0, b"[]"), (0, b'[{"HostConfig": {}}]')):
        with patch.object(docker, "run", return_value=(code, out, b"")):
            assert docker.inspect_sandbox("name") is None


def test_s6_the_expected_sandbox_passes_every_check(tmp_path):
    runner, error = started_container(tmp_path)
    assert error is None
    checks = {c["name"]: c["ok"] for c in runner.checks}
    assert checks == {
        "network_none": True,
        "sandbox_read_only_root": True,
        "sandbox_capabilities_dropped": True,
        "sandbox_security_options": True,
        "sandbox_mounts": True,
        "sandbox_user": True,
        "sandbox_image": True,
        "proc_root_readable": True,
    }
    os.close(runner.root_fd)


@pytest.mark.parametrize(
    "change,failed",
    [
        ({"network_mode": "bridge"}, "network_none"),
        ({"network_mode": "host"}, "network_none"),
        ({"readonly_rootfs": False}, "sandbox_read_only_root"),
        ({"cap_drop": []}, "sandbox_capabilities_dropped"),
        ({"cap_add": ["SYS_PTRACE"]}, "sandbox_capabilities_dropped"),
        ({"privileged": True}, "sandbox_capabilities_dropped"),
        ({"security_opt": []}, "sandbox_security_options"),
        ({"security_opt": ["no-new-privileges", "seccomp=unconfined"]}, "sandbox_security_options"),
        ({"mounts": [("bind", "/var/run/docker.sock", "/var/run/docker.sock", True)]}, "sandbox_mounts"),
        ({"mounts": "writable"}, "sandbox_mounts"),
        ({"tmpfs": {"/work": "rw,exec"}}, "sandbox_mounts"),
        ({"user": "0:0"}, "sandbox_user"),
        ({"user": ""}, "sandbox_user"),
        ({"image": "sha256:" + "d" * 64}, "sandbox_image"),
    ],
)
def test_s6_a_differing_inspect_result_fails_its_check_and_the_harness_never_starts(tmp_path, change, failed):
    probe = AttemptRunner(
        AttemptConfig(ATTEMPT, "fake-agent", "fake-model", "fake", "/unused"), tmp_path / "p"
    )
    probe.image, probe.socket_dir = {"id": "sha256:" + HEX}, tmp_path / "sock"
    observed = {**probe.expected_sandbox(), **change}
    if change.get("mounts") == "writable":
        observed["mounts"] = [("bind", str(tmp_path / "sock"), "/run/cb", True)]
    runner, error = started_container(tmp_path, sandbox=observed)
    assert [c["name"] for c in runner.checks if not c["ok"]] == [failed]
    assert error is not None and "differs" in str(error)
    assert runner.infra == ["docker_failure"] and runner.root_fd is None
    assert str(tmp_path) not in json.dumps(runner.checks)  # no host path reaches a check detail


def test_s6_an_unreadable_inspect_fails_every_sandbox_check(tmp_path):
    runner, error = started_container(tmp_path, sandbox=None)
    assert error is not None and runner.checks and not any(c["ok"] for c in runner.checks)


def test_receipt_accepts_the_new_log_artifacts():
    document = sample_receipt()
    item = {"path": "gateway/logs/requests.jsonl.1", "sha256": HEX, "bytes": 1, "truncated": False}
    document["artifacts"]["requests_log_backup"] = item
    document["artifacts"]["requests_suppressed"] = {**item, "path": "gateway/logs/requests-suppressed.jsonl"}
    receipt.validate_receipt(document)
