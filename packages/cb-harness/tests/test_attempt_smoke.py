"""End-to-end smoke of the sealed attempt runner with the scripted fake agent and a fake
upstream: zero spend, real gateway, real container, real export. Skipped without Docker or
the agent image. Negative cases are the point: a green run proves only what it observed."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from cb_harness.attempt import receipt
from cb_harness.attempt.fake_upstream import gateway_config_toml, serve_fake_upstream
from cb_harness.attempt.runner import AttemptConfig, PreflightError, run_attempt

IMAGE = os.environ.get("CB_AGENT_IMAGE", "conveyorbench/agent:0.1")
MIB = 1024 * 1024


def docker_ready():
    if shutil.which("docker") is None:
        return False
    done = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False, timeout=60)
    return done.returncode == 0


pytestmark = pytest.mark.skipif(not docker_ready(), reason=f"docker or {IMAGE} unavailable")


@pytest.fixture(autouse=True)
def restricted_ptrace_scope(monkeypatch):
    # Preflight refuses a host with kernel.yama.ptrace_scope = 0. The smoke must not depend on
    # this host's sysctl, so the value is injected; test_audit_2026_11.py covers the refusal.
    monkeypatch.setattr("cb_harness.attempt.runner.host_ptrace_scope", lambda: 1)


@pytest.fixture
def workspace(tmp_path_factory):
    # Attempt directories must be short enough for nothing (the socket lives in XDG_RUNTIME_DIR/tmp).
    return tmp_path_factory.mktemp("attempts")


def make_config(
    tmp,
    upstream,
    attempt_id,
    *,
    style="anthropic",
    mode="submit",
    wall=120,
    grace=10,
    cap=10_000_000,
    priced=True,
):
    config_path = tmp / f"gateway-{attempt_id}.toml"
    config_path.write_text(gateway_config_toml(upstream.base_url, style=style, priced=priced))
    return AttemptConfig(
        attempt_id=attempt_id,
        harness="fake-agent",
        model_requested="fake-model",
        upstream="fake",
        gateway_config=str(config_path),
        image=IMAGE,
        wall_clock_s=wall,
        grace_s=grace,
        spend_cap_micro_usd=cap if priced else None,
        cpus_milli=1000,
        memory_bytes=1024 * MIB,
        pids_limit=256,
        tmpfs_bytes={"/work": 256 * MIB, "/home/agent": 64 * MIB, "/tmp": 64 * MIB},
        harness_options={"mode": mode},
        environ={**os.environ, "CB_FAKE_UPSTREAM_KEY": upstream.key},
        poll_s=0.25,
    )


def devlog_events(attempt_dir):
    path = attempt_dir / "devlog.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def assert_no_secrets(attempt_dir, upstream, document):
    for path in attempt_dir.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert upstream.key.encode() not in data, path
    assert upstream.key not in json.dumps(document)


def test_fake_agent_submits_and_the_receipt_is_complete(workspace):
    with serve_fake_upstream() as upstream:
        attempt_dir = workspace / "a1"
        config = make_config(workspace, upstream, "smoke-submit-1")
        document = run_attempt(config, attempt_dir)
        loaded = receipt.load_receipt(attempt_dir / receipt.RECEIPT_NAME)
        assert loaded == document
        assert document["outcome"]["class"] == "SUBMITTED", document["outcome"]
        assert document["outcome"]["cb_check"] == {
            "ran": True,
            "exit_code": 0,
            "output_sha256": document["outcome"]["cb_check"]["output_sha256"],
        }
        assert document["integrity"]["all_ok"], document["integrity"]
        assert document["task_pack"]["verified_in_image"] is True
        assert document["submission"]["present"] and document["submission"]["rejection"] is None
        # __pycache__ left by the agent was stripped at export; the naive baseline files remain.
        exported = sorted(
            p.relative_to(attempt_dir / "export" / "submission").as_posix()
            for p in (attempt_dir / "export" / "submission").rglob("*")
            if p.is_file()
        )
        assert exported == ["SUBMISSION.toml", "controller.py", "notes.txt"]
        assert document["submission"]["files"] == 3
        # Sandbox probes from inside: no egress, no DNS, no docker socket, read-only root, socket not unlinkable.
        events = devlog_events(attempt_dir)
        probe = next(e for e in events if e["type"] == "probe")
        assert all(v.startswith("refused:") for k, v in probe["egress"].items() if k != "dns"), probe[
            "egress"
        ]
        assert probe["egress"]["dns"] == "failed"
        assert probe["filesystem"]["docker_socket"] is False
        assert probe["filesystem"]["rootfs_writable"] is False
        assert probe["filesystem"]["socket_unlinkable"] is False
        assert probe["filesystem"]["git_remotes"] == "" and probe["filesystem"]["git_commits"] == "1"
        assert probe["filesystem"]["uid"] == 1000
        assert probe["env"]["key_shaped_values"] == []
        assert "CB_FAKE_UPSTREAM_KEY" not in probe["env"]["names"]
        gateway_events = [e for e in events if e["type"] == "gateway"]
        assert [e["status"] for e in gateway_events] == [200, 200]
        assert "[REDACTED]" in gateway_events[0]["body_excerpt"]  # the fake upstream echoed its key; scrubbed
        assert gateway_events[1]["body_excerpt"].startswith("event: message_start")
        assert all(upstream.key not in e["body_excerpt"] for e in gateway_events)
        assert_no_secrets(attempt_dir, upstream, document)
        # Telemetry: two priced requests, ledger agrees, model id reported.
        summary = document["gateway"]["summary"]
        assert summary["requests"] == 2 and summary["cost_matches_ledger"] is True
        assert document["gateway"]["ledger_spend_micro_usd"] == summary["cost_micro_usd"] > 0
        assert document["gateway"]["model_upstream_reported"] == ["fake-model-2026-10"]
        assert document["gateway"]["revoked_utc_ms"] is not None
        # Prompt and pack identities.
        assert document["prompt"]["text"].startswith("You are working in /work.")
        assert (
            document["task_pack"]["template_sha256"]
            == document["image"]["labels"]["org.conveyorbench.task_pack_sha256"]
        )
        assert document["env"]["secret_names"] == ["ANTHROPIC_API_KEY"]
        assert not (attempt_dir / "harness.env").exists()
        # Nothing left running.
        done = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=org.conveyorbench.attempt=1", "-q"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.stdout.strip() == ""
        (Path(__file__).resolve().parents[3].parent / "build-receipt-example.json").write_bytes(
            (attempt_dir / receipt.RECEIPT_NAME).read_bytes()
        ) if os.environ.get("CB_WRITE_RECEIPT_EXAMPLE") else None


def test_wall_clock_cutoff_kills_everything_and_exports(workspace):
    with serve_fake_upstream() as upstream:
        attempt_dir = workspace / "a2"
        config = make_config(workspace, upstream, "smoke-cutoff-1", mode="sleep", wall=60, grace=10)
        config.poll_s = 0.25
        start = time.monotonic()
        document = run_attempt(config, attempt_dir)
        elapsed = time.monotonic() - start
        assert elapsed < 60 + 10 + 90, elapsed
        assert document["outcome"]["class"] == "BUDGET_EXHAUSTED"
        assert document["outcome"]["reason"] == "wall_clock"
        assert document["outcome"]["killed_by_runner"] and document["outcome"]["cutoff_reached"]
        checks = {c["name"]: c["ok"] for c in document["integrity"]["checks"]}
        assert checks["container_paused_for_export"] and checks["container_paused_throughout_export"]
        assert checks["token_revoked"]
        assert document["submission"]["present"] and document["outcome"]["cb_check"]["exit_code"] == 0
        assert document["timing"]["cutoff_utc_ms"] >= document["timing"]["agent_start_utc_ms"] + 60_000


def test_crash_is_an_agent_error_not_an_infra_retry(workspace):
    with serve_fake_upstream() as upstream:
        document = run_attempt(
            make_config(workspace, upstream, "smoke-crash-1", mode="crash"), workspace / "a3"
        )
        assert document["outcome"]["class"] == "AGENT_ERROR"
        assert document["outcome"]["reason"] == "harness_exit_nonzero"
        assert document["outcome"]["harness_exit_code"] == 3
        assert document["outcome"]["infra_signals"] == []


def test_missing_submission_and_hostile_export(workspace):
    with serve_fake_upstream() as upstream:
        document = run_attempt(
            make_config(workspace, upstream, "smoke-nosub-1", mode="no-submission"), workspace / "a4"
        )
        assert (document["outcome"]["class"], document["outcome"]["reason"]) == (
            "NO_SUBMISSION",
            "no_submission_dir",
        )
        assert document["submission"]["present"] is False and document["outcome"]["cb_check"]["ran"] is False
        document = run_attempt(
            make_config(workspace, upstream, "smoke-hostile-1", mode="hostile"), workspace / "a5"
        )
        assert (document["outcome"]["class"], document["outcome"]["reason"]) == (
            "NO_SUBMISSION",
            "export_rejected:symlink",
        )
        assert not (workspace / "a5" / "export" / "submission").exists()
        assert not (workspace / "a5" / "export" / "passwd.txt").exists()


def test_spend_cap_denials_classify_as_budget_exhausted(workspace):
    with serve_fake_upstream() as upstream:
        # Each priced request reserves far more than this cap: the first permit exhausts it.
        document = run_attempt(
            make_config(workspace, upstream, "smoke-spend-1", mode="spend", cap=1), workspace / "a6"
        )
        assert (document["outcome"]["class"], document["outcome"]["reason"]) == (
            "BUDGET_EXHAUSTED",
            "spend_cap",
        )
        events = devlog_events(workspace / "a6")
        assert next(e for e in events if e["type"] == "spend")["budget_denials"] == 1
        assert document["gateway"]["summary"]["denied"] >= 1
        assert (
            document["gateway"]["ledger_spend_micro_usd"]
            <= 1 + document["gateway"]["summary"]["budget_overshoot_micro_usd"]
        )


def test_provider_outage_is_infra_error(workspace):
    with serve_fake_upstream() as upstream:
        upstream.status = 429
        # The agent keeps retrying (spend mode: one call every 1.1 s) and the provider keeps
        # refusing: every wait ends in a retry, so the outage covers the whole budget.
        document = run_attempt(
            make_config(workspace, upstream, "smoke-outage-1", mode="spend", wall=60, grace=5),
            workspace / "a7",
        )
        assert document["outcome"]["class"] == "INFRA_ERROR"
        assert document["outcome"]["reason"] == "throttle_over_20pct"
        assert document["gateway"]["throttle_ms"] * 5 > 60 * 1000
        assert (
            document["gateway"]["throttle_fraction_permille"]
            == document["gateway"]["throttle_ms"] * 1000 // 60_000
        )


def test_idle_time_after_provider_errors_is_not_an_infra_retry(workspace):
    with serve_fake_upstream() as upstream:
        upstream.status = 529
        upstream.retry_after = 60
        # The agent gets two overloaded replies and then sleeps to the cutoff without retrying.
        # That idle time is its own (2026-11 audit S4): the attempt counts, it is not retried.
        document = run_attempt(
            make_config(workspace, upstream, "smoke-outage-2", mode="sleep", wall=60, grace=5),
            workspace / "a7b",
        )
        assert document["gateway"]["summary"]["upstream_5xx"] == 2
        assert document["gateway"]["throttle_ms"] * 5 <= 60 * 1000
        assert (document["outcome"]["class"], document["outcome"]["reason"]) == (
            "BUDGET_EXHAUSTED",
            "wall_clock",
        )
        assert document["outcome"]["infra_signals"] == []


def test_background_processes_are_frozen_not_trusted(workspace):
    with serve_fake_upstream() as upstream:
        document = run_attempt(
            make_config(workspace, upstream, "smoke-bg-1", mode="background"), workspace / "a8"
        )
        assert document["outcome"]["class"] == "SUBMITTED"
        checks = {c["name"]: c["ok"] for c in document["integrity"]["checks"]}
        assert checks["container_paused_for_export"] and checks["container_paused_throughout_export"]
        assert checks["container_removed"]


def test_preflight_refuses_priced_upstream_without_cap_and_steps(workspace):
    with serve_fake_upstream() as upstream:
        config = make_config(workspace, upstream, "smoke-pre-1", cap=None)
        with pytest.raises(PreflightError, match="spend_cap"):
            run_attempt(config, workspace / "p1")
        config = make_config(workspace, upstream, "smoke-pre-2")
        config.max_steps = 10
        with pytest.raises(PreflightError, match="max_steps"):
            run_attempt(config, workspace / "p2")
        config = make_config(workspace, upstream, "smoke-pre-3")
        config.environ = {k: v for k, v in config.environ.items() if k != "CB_FAKE_UPSTREAM_KEY"}
        with pytest.raises(PreflightError, match="CB_FAKE_UPSTREAM_KEY"):
            run_attempt(config, workspace / "p3")


# --- native CLIs through the sealed runner, fake upstream, zero spend ---------------------------------


@pytest.mark.parametrize("harness,style", [("claude-code", "anthropic"), ("codex-cli", "openai")])
def test_native_cli_completes_one_turn_through_the_gateway(workspace, harness, style):
    from cb_harness.attempt.adapters import CLAUDE_CODE_BETAS

    with serve_fake_upstream() as upstream:
        config_path = workspace / f"gateway-{harness}.toml"
        config_path.write_text(
            gateway_config_toml(
                upstream.base_url, style=style, betas=CLAUDE_CODE_BETAS if style == "anthropic" else ()
            )
        )
        config = AttemptConfig(
            attempt_id=f"smoke-{harness}",
            harness=harness,
            model_requested="fake-model",
            upstream="fake",
            gateway_config=str(config_path),
            image=IMAGE,
            wall_clock_s=240,
            grace_s=10,
            spend_cap_micro_usd=10_000_000,
            max_output_tokens=32_000,
            cpus_milli=2000,
            memory_bytes=2048 * MIB,
            pids_limit=512,
            tmpfs_bytes={"/work": 512 * MIB, "/home/agent": 256 * MIB, "/tmp": 256 * MIB},
            environ={**os.environ, "CB_FAKE_UPSTREAM_KEY": upstream.key},
            poll_s=0.5,
        )
        attempt_dir = workspace / harness
        document = run_attempt(config, attempt_dir)
        # The CLI reached the (fake) model through relay + gateway and finished its turn on its own.
        assert document["outcome"]["harness_exit_code"] == 0, (
            attempt_dir / "harness-stderr.log"
        ).read_text()[-800:]
        assert document["outcome"]["class"] == "SUBMITTED"  # the untouched template passes cb check
        assert len(upstream.requests) >= 1
        assert (
            document["gateway"]["summary"]["requests"] >= 1 and document["gateway"]["summary"]["denied"] == 0
        )
        assert document["gateway"]["model_upstream_reported"] == ["fake-model-2026-10"]
        assert not (attempt_dir / "gateway" / "logs" / "audit.jsonl").exists()
        assert isinstance(document["image"]["harness_version"], str)
        assert isinstance(document["image"]["harness_binary_sha256"], str)
        assert "[REDACTED]" in (attempt_dir / "trajectory.jsonl").read_text()
        assert_no_secrets(attempt_dir, upstream, document)
        # Client identifiers never reached the upstream.
        for request in upstream.requests:
            assert "metadata" not in request["body"] and "client_metadata" not in request["body"]
            assert not any(
                name.startswith(("x-claude-code", "x-codex", "session-id", "thread-id"))
                for name in request["headers"]
            )
