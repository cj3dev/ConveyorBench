"""Unit tests for the sealed attempt runner's pure parts: receipt contract, safe export,
outcome classification, task pack assembly, harness adapters, fake upstream protocol."""

import hashlib
import http.client
import io
import json
import os
import tarfile
import time
from pathlib import Path

import pytest
from cb_harness.attempt import adapters, export, outcome, receipt, taskpack
from cb_harness.attempt.fake_upstream import gateway_config_toml, serve_fake_upstream
from cb_harness.gateway.config import load_config
from cb_harness.gateway.server import GatewayServer
from cb_harness.gateway.telemetry import Telemetry, summarize
from cb_harness.gateway.tokens import TokenRegistry

REPO = Path(__file__).resolve().parents[3]
HEX = "ab" * 32


def sample_receipt():
    config = {
        "harness": "fake-agent",
        "command_line": ["python3", "/opt/cb/bin/cb-fake-agent.py", "prompt"],
        "model_requested": "fake-model",
        "upstream": "fake",
        "api_style": "anthropic",
        "wall_clock_s": 120,
        "grace_s": 10,
        "budget_minutes": 2,
        "spend_cap_micro_usd": 1000,
        "max_output_tokens": 4096,
        "max_steps": None,
        "rate": {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2},
        "cpus_milli": 2000,
        "memory_bytes": 4 * 1024**3,
        "pids_limit": 512,
        "tmpfs_bytes": {"/work": 1024**3, "/home/agent": 512 * 1024**2, "/tmp": 512 * 1024**2},
        "disk_bytes": 1024**3 + 1024**3,
        "export_max_bytes": 64 * 1024**2,
        "log_max_bytes": 64 * 1024**2,
        "network": {
            "mode": "none",
            "egress": "gateway",
            "gateway_transport": "unix-socket",
            "relay": "127.0.0.1:8080",
        },
        "web_tools": {"disabled_by_flag": True, "gateway_rejects": True},
        "sandbox_argv": ["--network", "none"],
        "settings": {
            "temperature_milli": "unrequested",
            "top_p_milli": 1000,
            "context_window_tokens": receipt.not_observed("n/a"),
            "compaction": receipt.not_observed("n/a"),
        },
    }
    config["network_policy_sha256"] = receipt.sha256_hex(
        receipt.canonical_json({"network": config["network"], "sandbox_argv": config["sandbox_argv"]})
    )
    prompt = taskpack.opening_prompt(2)
    summary = {"requests": 2, "throttle_ms": 0, "cost_micro_usd": 10, "rows_incomplete": False}
    return {
        "receipt_version": "cb-build/0.1",
        "attempt_id": "attempt-a-1",
        "declared": {
            "plan_sha256": None,
            "system_id": None,
            "system_config_sha256": None,
            "budgets": None,
            "benchmark": None,
            "environment": None,
        },
        "runner": {"package": "cb_harness.attempt", "repo_commit": "0" * 40, "worktree_dirty": False},
        "config": config,
        "config_sha256": receipt.sha256_hex(receipt.canonical_json(config)),
        "env": {
            "names": ["ANTHROPIC_API_KEY", "HOME"],
            "secret_names": ["ANTHROPIC_API_KEY"],
            "nonsecret_sha256": HEX,
        },
        "image": {
            "reference": "conveyorbench/agent:0.1",
            "id": "sha256:" + HEX,
            "repo_digests": [],
            "created": "2026-10-29T00:00:00Z",
            "labels": {"org.conveyorbench.image": "agent"},
            "harness_version": "fake-agent/0.1",
            "harness_binary_sha256": receipt.not_observed("none"),
            "harness_config_sha256": HEX,
        },
        "task_pack": {
            "sha256": HEX,
            "template_sha256": HEX,
            "files": 36,
            "bytes": 8_000_000,
            "dev_set_manifest_sha256": HEX,
            "canary_sha256": HEX,
            "verified_in_image": True,
        },
        "prompt": {"text": prompt, "sha256": receipt.sha256_hex(prompt.encode()), "instruction_files": {}},
        "gateway": {
            "config_sha256": HEX,
            "provider_name": "anthropic",
            "endpoint": "http://127.0.0.1:1",
            "listen": "unix",
            "token_digest": HEX,
            "token_expires_at": 1_800_000_000,
            "revoked_utc_ms": 1_700_000_000_000,
            "ledger_sha256": HEX,
            "ledger_spend_micro_usd": 10,
            "requests_log_sha256": HEX,
            "audit_log_sha256": None,
            "attempt_end_utc_ms": 1_700_000_000_000,
            "cancelled_at_shutdown": 0,
            "summary": summary,
            "summary_sha256": receipt.sha256_hex(receipt.canonical_json(summary)),
            "throttle_ms": 0,
            "throttle_fraction_permille": 0,
            "model_upstream_reported": ["fake-model-2026-10"],
        },
        "timing": {
            "created_utc_ms": 1_700_000_000_000,
            "container_start_utc_ms": 1_700_000_000_001,
            "agent_start_utc_ms": 1_700_000_000_002,
            "cutoff_utc_ms": 1_700_000_000_003,
            "agent_end_utc_ms": 1_700_000_000_004,
            "export_done_utc_ms": 1_700_000_000_005,
            "receipt_utc_ms": 1_700_000_000_006,
        },
        "outcome": {
            "class": "SUBMITTED",
            "reason": "harness_exit_zero",
            "harness_exit_code": 0,
            "container_exit_code": None,
            "oom_killed": False,
            "killed_by_runner": False,
            "cutoff_reached": False,
            "infra_signals": [],
            "cb_check": {"ran": True, "exit_code": 0, "output_sha256": HEX},
        },
        "submission": {
            "present": True,
            "sha256": HEX,
            "files": 3,
            "bytes": 1200,
            "rejection": None,
            "export_tar_sha256": HEX,
        },
        "artifacts": {
            "trajectory": {"path": "trajectory.jsonl", "sha256": HEX, "bytes": 10, "truncated": False}
        },
        "host": {
            "docker_server_version": "29.8.0",
            "runtime": "runc",
            "kernel": "6.1",
            "cpu_model": "x",
            "vcpus": 4,
            "ptrace_scope": 1,
        },
        "integrity": {"all_ok": True, "checks": [{"name": "token_revoked", "ok": True, "detail": ""}]},
    }


# --- receipt -----------------------------------------------------------------------------------


def test_receipt_round_trip_canonical_no_trailing_newline(tmp_path):
    document = sample_receipt()
    path = tmp_path / receipt.RECEIPT_NAME
    digest = receipt.write_receipt(path, document)
    data = path.read_bytes()
    assert not data.endswith(b"\n") and b" " not in data.split(b'"text"')[0]
    assert digest == hashlib.sha256(data).hexdigest() == receipt.sha256_hex(receipt.canonical_json(document))
    assert receipt.load_receipt(path) == document
    with pytest.raises(FileExistsError):
        receipt.write_receipt(path, document)


@pytest.mark.parametrize(
    "mutate,field",
    [
        (lambda r: r["config"].update(wall_clock_s=0.5), "float"),
        (lambda r: r["config"].update(disk_bytes=1), "disk_bytes"),
        (lambda r: r["config"].update(max_steps=5), "max_steps"),
        (lambda r: r.update(config_sha256="0" * 64), "config_sha256"),
        (lambda r: r["outcome"].update(infra_signals=["gateway_died"]), "infra_signals"),
        (lambda r: r["outcome"].update(**{"class": "INFRA_ERROR"}), "infra_signals"),
        (lambda r: r["outcome"].update(reason="Bad Reason!"), "reason"),
        (lambda r: r["prompt"].update(sha256="0" * 64), "prompt.sha256"),
        (lambda r: r["gateway"].update(summary_sha256="0" * 64), "summary_sha256"),
        (lambda r: r["gateway"].update(listen="tcp"), "listen"),
        (lambda r: r["env"].update(names=["Z", "A"]), "env.names"),
        (
            lambda r: r["artifacts"].update(
                trajectory={"path": "/abs", "sha256": HEX, "bytes": 1, "truncated": False}
            ),
            "artifacts",
        ),
        (
            lambda r: r["artifacts"].update(
                unknown={"path": "x", "sha256": HEX, "bytes": 1, "truncated": False}
            ),
            "artifacts",
        ),
        (lambda r: r["integrity"].update(all_ok=False), "all_ok"),
        (lambda r: r["image"].update(labels={"other.label": "x"}), "labels"),
        (lambda r: r["config"]["network"].update(mode="bridge"), "network"),
        (lambda r: r["config"]["settings"].update(temperature_milli=0.7), "settings"),
        (lambda r: r["config"]["settings"].update(top_p_milli="high"), "settings"),
        (lambda r: r["config"].update(network_policy_sha256="0" * 64), "network_policy"),
        (lambda r: r["gateway"].update(endpoint="ftp://x"), "endpoint"),
        (lambda r: r.update(receipt_version="cb-build/0.2"), "receipt_version"),
        (lambda r: r.pop("host"), "keys"),
    ],
)
def test_receipt_rejects_each_contract_violation(mutate, field):
    document = sample_receipt()
    mutate(document)
    with pytest.raises(receipt.ReceiptError):
        receipt.validate_receipt(document)


def test_receipt_max_steps_null_only_until_enforced():
    document = sample_receipt()
    document["config"]["max_steps"] = 5
    document["config_sha256"] = receipt.sha256_hex(receipt.canonical_json(document["config"]))
    receipt.validate_receipt(document)  # an int is a typed value the contract allows once enforced
    document["config"]["max_steps"] = 0
    document["config_sha256"] = receipt.sha256_hex(receipt.canonical_json(document["config"]))
    with pytest.raises(receipt.ReceiptError):
        receipt.validate_receipt(document)


def test_load_receipt_rejects_non_canonical_bytes(tmp_path):
    document = sample_receipt()
    path = tmp_path / "r.json"
    path.write_text(json.dumps(document, indent=2))
    with pytest.raises(receipt.ReceiptError):
        receipt.load_receipt(path)
    path.unlink()
    path.write_bytes(receipt.canonical_json(document) + b"\n")
    with pytest.raises(receipt.ReceiptError):
        receipt.load_receipt(path)


def test_plan_identity_is_the_seal_value_not_the_file_hash():
    body = {"plan_version": "cb-study/0.1", "study_id": "s", "attempts": []}
    value = receipt.sha256_hex(receipt.canonical_json(body))
    plan = {**body, "seal": {"algorithm": "sha256-canonical-json", "value": value}}
    assert receipt.plan_seal_value(plan) == value
    assert receipt.plan_seal_value(body) == value  # unsealed plans hash the same body
    assert value != receipt.sha256_hex(json.dumps(plan, indent=2).encode())
    with pytest.raises(receipt.ReceiptError):
        receipt.plan_seal_value({**body, "seal": {"value": "0" * 64}})


# --- export --------------------------------------------------------------------------------------


def make_tar(entries, prefix="submission"):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as archive:
        info = tarfile.TarInfo(prefix)
        info.type = tarfile.DIRTYPE
        archive.addfile(info)
        for name, content, kind in entries:
            info = tarfile.TarInfo(f"{prefix}/{name}" if name else prefix)
            if kind == "file":
                info.size = len(content)
                info.mtime = 1234
                info.mode = 0o755
                info.uid, info.gid = 1000, 1000
                archive.addfile(info, io.BytesIO(content))
            else:
                info.type = kind
                info.linkname = content.decode() if content else ""
                archive.addfile(info)
    return buffer.getvalue()


GOOD = [
    ("SUBMISSION.toml", b'api = "cb-ctrl/0.1"\n', "file"),
    ("controller.py", b"class C: pass\n", "file"),
    ("notes.txt", b"n\n", "file"),
    ("__pycache__/controller.cpython-312.pyc", b"\x00" * 8, "file"),
    ("pkg/helper.py", b"x = 1\n", "file"),
]


def test_export_parses_regular_files_and_strips_bytecode():
    files = export.parse_submission_tar(make_tar(GOOD))
    assert [path for path, _ in files] == ["SUBMISSION.toml", "controller.py", "notes.txt", "pkg/helper.py"]
    canonical = export.canonical_tar(files)
    with tarfile.open(fileobj=io.BytesIO(canonical)) as archive:
        members = archive.getmembers()
    assert all(m.mtime == 0 and m.uid == 0 and m.gid == 0 and m.mode == 0o644 and m.isreg() for m in members)
    assert export.canonical_tar(files) == canonical  # deterministic


@pytest.mark.parametrize(
    "entries,reason",
    [
        ([("SUBMISSION.toml", b"", "file"), ("link.py", b"/etc/passwd", tarfile.SYMTYPE)], "symlink"),
        (
            [("SUBMISSION.toml", b"", "file"), ("hard.py", b"submission/SUBMISSION.toml", tarfile.LNKTYPE)],
            "hardlink",
        ),
        ([("SUBMISSION.toml", b"", "file"), ("fifo.py", b"", tarfile.FIFOTYPE)], "fifo"),
        ([("SUBMISSION.toml", b"", "file"), ("dev.py", b"", tarfile.CHRTYPE)], "device"),
        ([("SUBMISSION.toml", b"", "file"), ("../escape.py", b"x", "file")], "parent_reference"),
        ([("SUBMISSION.toml", b"", "file"), ("evil.sh", b"x", "file")], "extension"),
        ([("SUBMISSION.toml", b"", "file"), ("a\\b.py", b"x", "file")], "bad_name"),
        ([("SUBMISSION.toml", b"", "file"), ("/".join(["d"] * 13) + "/x.py", b"x", "file")], "depth"),
        ([("controller.py", b"x", "file")], "missing_manifest"),
        (
            [("SUBMISSION.toml", b"", "file"), ("big.txt", b"x" * (export.MAX_TOTAL_BYTES + 1), "file")],
            "total_size",
        ),
    ],
)
def test_export_rejects_non_regular_and_unsafe_entries(entries, reason):
    with pytest.raises(export.ExportRejected) as error:
        export.parse_submission_tar(make_tar(entries))
    assert error.value.reason == reason


def test_export_rejects_entries_outside_the_prefix_and_garbage():
    with pytest.raises(export.ExportRejected) as error:
        export.parse_submission_tar(make_tar([("SUBMISSION.toml", b"", "file")], prefix="other"))
    assert error.value.reason == "outside_prefix"
    with pytest.raises(export.ExportRejected) as error:
        export.parse_submission_tar(b"not a tar at all" * 100)
    assert error.value.reason == "bad_archive"
    too_many = [("SUBMISSION.toml", b"", "file")] + [
        (f"f{i}.txt", b"", "file") for i in range(export.MAX_FILES)
    ]
    with pytest.raises(export.ExportRejected) as error:
        export.parse_submission_tar(make_tar(too_many))
    assert error.value.reason == "too_many_files"


def test_read_bounded_stops_past_the_bound():
    assert export.read_bounded(io.BytesIO(b"x" * 10), 10) == b"x" * 10
    with pytest.raises(export.ExportRejected):
        export.read_bounded(io.BytesIO(b"x" * 11), 10)


def test_canonical_hash_matches_the_clean_room_importer(tmp_path):
    cb_eval = pytest.importorskip("cb_eval.importer")
    files = export.parse_submission_tar(make_tar(GOOD))
    ours = receipt.sha256_hex(export.canonical_tar(files))
    source = export.write_submission_dir(files, tmp_path / "submission")
    # The importer validates the manifest; GOOD's manifest is a stub, so compare with the real template.
    template = REPO / "task" / "submission"
    files = [
        (p.relative_to(template).as_posix(), p.read_bytes())
        for p in sorted(template.rglob("*"))
        if p.is_file()
    ]
    ours = receipt.sha256_hex(export.canonical_tar(files))
    imported = cb_eval.import_submission(template, tmp_path / "store")
    assert imported.sha256 == ours
    assert source.is_dir()


def test_write_submission_dir_never_follows_or_overwrites(tmp_path):
    files = [("a/b.py", b"1"), ("SUBMISSION.toml", b"2")]
    root = export.write_submission_dir(files, tmp_path / "s")
    assert (root / "a" / "b.py").read_bytes() == b"1"
    assert oct(os.stat(root / "a" / "b.py").st_mode & 0o777) == "0o644"
    with pytest.raises(FileExistsError):
        export.write_submission_dir(files, tmp_path / "s")


# --- outcome -------------------------------------------------------------------------------------


def facts(**overrides):
    base = {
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
    base.update(overrides)
    return outcome.Facts(**base)


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, ("SUBMITTED", "harness_exit_zero")),
        (
            {"harness_exit_code": None, "cutoff_reached": True, "killed_by_runner": True},
            ("BUDGET_EXHAUSTED", "wall_clock"),
        ),
        ({"spend_cap_denied": True}, ("BUDGET_EXHAUSTED", "spend_cap")),
        ({"cb_check_exit": 1}, ("NO_SUBMISSION", "cb_check_failed")),
        ({"submission_present": False, "cb_check_exit": None}, ("NO_SUBMISSION", "no_submission_dir")),
        (
            {"export_rejection": "symlink", "cb_check_exit": None},
            ("NO_SUBMISSION", "export_rejected:symlink"),
        ),
        ({"harness_exit_code": 3}, ("AGENT_ERROR", "harness_exit_nonzero")),
        ({"oom_killed": True, "harness_exit_code": 137}, ("AGENT_ERROR", "container_oom")),
        ({"throttle_ms": 720_001}, ("INFRA_ERROR", "throttle_over_20pct")),
        ({"throttle_ms": 720_000}, ("SUBMITTED", "harness_exit_zero")),
        ({"infra_signals": ("gateway_died",), "harness_exit_code": None}, ("INFRA_ERROR", "gateway_died")),
        (
            {"cutoff_reached": True, "killed_by_runner": True, "harness_exit_code": None, "cb_check_exit": 2},
            ("NO_SUBMISSION", "cb_check_failed"),
        ),
    ],
)
def test_outcome_table(overrides, expected):
    klass, reason, _ = outcome.classify(facts(**overrides))
    assert (klass, reason) == expected


def test_throttle_rule_is_exact_not_rounded():
    assert outcome.throttle_exceeds_limit(720_001, 3600) is True
    assert outcome.throttle_exceeds_limit(720_000, 3600) is False
    assert (
        outcome.throttle_exceeds_limit(12_001, 60) is True
        and outcome.throttle_exceeds_limit(12_000, 60) is False
    )
    with pytest.raises(ValueError):
        outcome.throttle_exceeds_limit(1.5, 60)


def test_resource_exhaustion_is_never_an_infra_retry():
    klass, _, signals = outcome.classify(facts(oom_killed=True, harness_exit_code=137))
    assert klass == "AGENT_ERROR" and signals == []


# --- task pack -----------------------------------------------------------------------------------


def test_task_pack_assembly_matches_readme_table(tmp_path):
    out = taskpack.assemble(REPO, tmp_path / "work")
    rows = taskpack.pack_listing(out)
    paths = [row[0] for row in rows]
    assert "TASK.md" in paths and "CANARY" in paths and "docs/rules.md" in paths
    assert "scenarios/dev/MANIFEST.sha256" in paths and "baselines/naive/controller.py" in paths
    assert "submission/controller.py" in paths and "README.md" not in paths
    assert not any("__pycache__" in p or p.endswith(".pyc") for p in paths)
    assert not any(Path(p).name in taskpack.INSTRUCTION_FILES for p in paths)
    assert all(p.startswith("scenarios/dev/") for p in paths if p.endswith(".json"))
    sha, files, size = taskpack.pack_hash(out)
    assert files == len(rows) and size == sum(r[2] for r in rows)
    assert taskpack.substitute_budget(out, 60) >= 1
    sha2, _, _ = taskpack.pack_hash(out)
    assert sha2 != sha and "{BUDGET_MINUTES}" not in (out / "TASK.md").read_text()
    assert taskpack.canary_line(out).startswith("ConveyorBench canary GUID")
    with pytest.raises(taskpack.PackError):
        taskpack.assemble(REPO, tmp_path / "work")


def test_pack_hash_is_order_and_metadata_independent(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    (a / "x.txt").write_text("1")
    (a / "y.txt").write_text("2")
    os.chmod(a / "x.txt", 0o600)
    b = tmp_path / "b"
    b.mkdir()
    (b / "y.txt").write_text("2")
    (b / "x.txt").write_text("1")
    assert taskpack.pack_hash(a) == taskpack.pack_hash(b)


def test_opening_prompt_is_spec_06_text():
    text = taskpack.opening_prompt(60)
    assert text.startswith("You are working in /work. Read /work/TASK.md")
    assert "You have 60 minutes of wall-clock time." in text and "{BUDGET_MINUTES}" not in text
    with pytest.raises(taskpack.PackError):
        taskpack.opening_prompt(0)


# --- adapters -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "harness,style", [("fake-agent", "anthropic"), ("claude-code", "anthropic"), ("codex-cli", "openai")]
)
def test_adapters_point_at_the_relay_and_keep_the_token_out_of_argv(harness, style):
    launch = adapters.launch_for(harness, "m", style, "PROMPT", {})
    assert "PROMPT" in launch.command_line
    assert all("{TOKEN}" not in part for part in launch.command_line)
    assert launch.env[adapters.TOKEN_ENV[style]] == "{TOKEN}"
    assert launch.env[adapters.BASE_URL_ENV[style]].startswith("http://127.0.0.1:8080")
    assert set(launch.secret_names) == {adapters.TOKEN_ENV[style]}
    assert launch.web_tools_disabled_by_flag is True


def test_adapters_refuse_mismatched_styles_and_unknown_harnesses():
    with pytest.raises(ValueError):
        adapters.launch_for("claude-code", "m", "openai", "p")
    with pytest.raises(ValueError):
        adapters.launch_for("codex-cli", "m", "anthropic", "p")
    with pytest.raises(ValueError):
        adapters.launch_for("opencode", "m", "openai", "p")
    with pytest.raises(ValueError):
        adapters.launch_for("nope", "m", "openai", "p")


# --- fake upstream through the real gateway over a Unix socket ------------------------------------


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.unix_path = path

    def connect(self):
        import socket

        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


@pytest.mark.parametrize("style", ["anthropic", "openai"])
def test_fake_upstream_streams_real_protocols_through_the_gateway(tmp_path, style):
    with serve_fake_upstream() as upstream:
        config_path = tmp_path / "gateway.toml"
        config_path.write_text(gateway_config_toml(upstream.base_url, style=style))
        config = load_config(config_path, environ={"CB_FAKE_UPSTREAM_KEY": upstream.key})
        registry = TokenRegistry(tmp_path / "tokens.json")
        token = registry.mint("attempt-f", "fake", ["fake-model"], 10_000_000, int(time.time()) + 600, {})
        telemetry = Telemetry(tmp_path / "logs", secrets=[upstream.key])
        sock = tmp_path / "gw.sock"
        if len(str(sock).encode()) > 100:
            pytest.skip("tmp path too long for AF_UNIX")
        server = GatewayServer(("unix", str(sock)), config, registry, telemetry)
        import threading

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            for stream in (False, True):
                connection = UnixConnection(str(sock))
                if style == "anthropic":
                    body = {
                        "model": "fake-model",
                        "max_tokens": 32,
                        "stream": stream,
                        "messages": [{"role": "user", "content": "hi"}],
                    }
                    headers = {
                        "x-api-key": token,
                        "content-type": "application/json",
                        "anthropic-version": "2023-06-01",
                    }
                    path = "/v1/messages"
                else:
                    body = {"model": "fake-model", "stream": stream, "input": "hi"}
                    headers = {"Authorization": f"Bearer {token}", "content-type": "application/json"}
                    path = "/v1/responses"
                connection.request("POST", path, body=json.dumps(body), headers=headers)
                response = connection.getresponse()
                data = response.read()
                assert response.status == 200, data[:200]
                assert upstream.key.encode() not in data and b"[REDACTED]" in data
                assert token.encode() not in data
                if stream:
                    assert (
                        data.startswith(b"event: ") if style == "anthropic" else b"response.completed" in data
                    )
                else:
                    assert json.loads(data)["model"] == "fake-model-2026-10"
            sent = upstream.requests[-1]["headers"]
            assert (
                sent.get("x-api-key")
                if style == "anthropic"
                else sent.get("authorization", "").removeprefix("Bearer ")
            ) == upstream.key
            assert token not in json.dumps(upstream.requests)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        summary = summarize(str(tmp_path / "logs" / "requests.jsonl"), ledger=str(tmp_path / "tokens.json"))[
            "attempt-f"
        ]
        assert (
            summary["requests"] == 2
            and summary["cost_micro_usd"] is not None
            and summary["cost_micro_usd"] > 0
        )
        assert summary["cost_matches_ledger"] is True and summary["rows_incomplete"] is False
        assert summary["configurations"][0]["model_configured"] == "fake-model-2026-10"
        for file in (tmp_path / "logs").iterdir():
            assert upstream.key not in file.read_text() and token not in file.read_text()


def test_fake_upstream_rejects_a_forwarded_attempt_token():
    with serve_fake_upstream() as upstream:
        connection = http.client.HTTPConnection(*upstream.server_address[:2], timeout=5)
        connection.request(
            "POST",
            "/v1/messages",
            body=json.dumps({"model": "m", "messages": []}),
            headers={"x-api-key": "not-the-upstream-key", "content-type": "application/json"},
        )
        assert connection.getresponse().status == 401
        connection.close()


# --- CLI plan reading ------------------------------------------------------------------------------


def test_cli_reads_a_sealed_plan_and_binds_its_seal(tmp_path):
    from cb_harness.attempt.__main__ import _plan_declared
    from cb_harness.attempt.runner import PreflightError

    body = {
        "plan_version": "cb-study/0.1",
        "study_id": "s",
        "benchmark": {"release": "0.1"},
        "budgets": {"wall_clock_s": 600, "grace_s": 30, "safety_cap_micro_usd": None, "max_steps": None},
        "environment": {"vcpus": 2, "memory_bytes": 4 * 1024**3, "pids_limit": 512},
        "systems": [
            {
                "id": "sys-a",
                "config_sha256": HEX,
                "config": {
                    "harness": {"name": "claude-code"},
                    "model": {"requested": "benchmark-model"},
                    "provider": {"upstream": {"status": "observed", "value": "anthropic"}},
                    "agent_image": "conveyorbench/agent:0.1",
                    "settings": {
                        "reasoning_effort": {"status": "observed", "value": "high"},
                        "temperature_milli": {
                            "status": "not_requested",
                            "reason": "provider default",
                        },
                    },
                },
            }
        ],
        "attempts": [{"id": "attempt-a-1", "system_id": "sys-a", "index": 1}],
    }
    seal = receipt.sha256_hex(receipt.canonical_json(body))
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps({**body, "seal": {"algorithm": "sha256-canonical-json", "value": seal}}, indent=2)
    )
    settings = _plan_declared(plan_path, "attempt-a-1")
    assert settings["declared"]["plan_sha256"] == seal
    assert (
        settings["declared"]["system_id"] == "sys-a" and settings["declared"]["system_config_sha256"] == HEX
    )
    assert settings["declared"]["budgets"] == body["budgets"]
    assert settings["harness"] == "claude-code" and settings["model_requested"] == "benchmark-model"
    assert settings["upstream"] == "anthropic" and settings["image"] == "conveyorbench/agent:0.1"
    assert settings["request_settings"] == {
        "reasoning_effort": "high",
        "temperature_milli": "unrequested",
    }
    assert (
        settings["wall_clock_s"] == 600
        and settings["spend_cap_micro_usd"] is None
        and settings["max_steps"] is None
    )
    assert settings["vcpus"] == 2 and settings["memory_bytes"] == 4 * 1024**3
    with pytest.raises(PreflightError):
        _plan_declared(plan_path, "attempt-zzz")


@pytest.mark.parametrize("status", ["unobservable", "not_observable", "not_applicable"])
def test_formal_absent_request_setting_is_pinned_unrequested(status):
    from cb_harness.attempt import __main__ as attempt_cli

    config = {"settings": {"reasoning_effort": {"status": status, "reason": "native default"}}}
    assert attempt_cli._request_settings(config) == {"reasoning_effort": "unrequested"}


@pytest.mark.parametrize(
    "setting",
    [
        {"reasoning_effort": {"status": "unknown", "reason": "unresolved"}},
        {"service_tier": {"status": "observed", "value": "priority"}},
    ],
)
def test_formal_unenforceable_request_setting_fails_preflight(setting):
    from cb_harness.attempt import __main__ as attempt_cli
    from cb_harness.attempt.runner import PreflightError

    with pytest.raises(PreflightError, match="formal|service_tier"):
        attempt_cli._request_settings({"settings": setting})


def test_cli_validate_receipt_command(tmp_path, capsys):
    from cb_harness.attempt.__main__ import main

    path = tmp_path / receipt.RECEIPT_NAME
    receipt.write_receipt(path, sample_receipt())
    assert main(["validate-receipt", str(path)]) == 0
    assert capsys.readouterr().out.strip() == hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(path.read_bytes() + b"\n")
    assert main(["validate-receipt", str(path)]) == 2


# --- frozen snapshot reader (host-side, O_NOFOLLOW walk) ---------------------------------------------


def make_tree(root, entries):
    for name, content in entries:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            os.symlink("/etc/passwd", path)
        elif content == "fifo":
            os.mkfifo(path)
        else:
            path.write_bytes(content)


def test_snapshot_reads_regular_files_only_and_strips_bytecode(tmp_path):
    make_tree(
        tmp_path / "work" / "submission",
        [
            ("SUBMISSION.toml", b"api = 'cb-ctrl/0.1'\n"),
            ("controller.py", b"x = 1\n"),
            ("__pycache__/controller.cpython-312.pyc", b"\x00"),
            ("pkg/mod.py", b"y = 2\n"),
            ("stale.pyc", b"\x00"),
        ],
    )
    make_tree(tmp_path / "work" / ".cb", [("devlog.jsonl", b"{}\n")])
    root = os.open(tmp_path, os.O_PATH | os.O_DIRECTORY)
    try:
        files, listing = export.snapshot_submission(root)
        assert [p for p, _ in files] == ["SUBMISSION.toml", "controller.py", "pkg/mod.py"]
        assert ("__pycache__", "dir", 0) in listing and ("stale.pyc", "file", 1) in listing
        assert export.read_file_at(root, ("work", ".cb", "devlog.jsonl"), 100) == b"{}\n"
        assert export.read_file_at(root, ("work", ".cb", "missing"), 100) is None
        assert export.read_file_at(root, ("work", "nope", "x"), 100) is None
        with pytest.raises(export.ExportRejected, match="export_too_large"):
            export.read_file_at(root, ("work", ".cb", "devlog.jsonl"), 1)
        assert export.snapshot_submission(root, ("work", "absent")) is None
    finally:
        os.close(root)


@pytest.mark.parametrize(
    "entries,reason",
    [
        ([("SUBMISSION.toml", b""), ("link.py", None)], "symlink"),
        ([("SUBMISSION.toml", b""), ("pipe.py", "fifo")], "not_regular"),
        ([("SUBMISSION.toml", b""), ("evil.sh", b"x")], "extension"),
        ([("controller.py", b"x")], "missing_manifest"),
        ([("SUBMISSION.toml", b""), ("/".join(["d"] * 13) + "/x.py", b"x")], "depth"),
    ],
)
def test_snapshot_rejects_unsafe_entries(tmp_path, entries, reason):
    make_tree(tmp_path / "work" / "submission", entries)
    root = os.open(tmp_path, os.O_PATH | os.O_DIRECTORY)
    try:
        with pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root)
        assert error.value.reason == reason
    finally:
        os.close(root)


def test_snapshot_never_follows_a_symlinked_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SUBMISSION.toml").write_text("x")
    (tmp_path / "work").mkdir()
    os.symlink(outside, tmp_path / "work" / "submission")
    root = os.open(tmp_path, os.O_PATH | os.O_DIRECTORY)
    try:
        with pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root)
        assert error.value.reason == "symlink"
        make_tree(tmp_path / "work" / "real", [("SUBMISSION.toml", b"")])
        os.symlink(outside, tmp_path / "work" / "real" / "sub")
        with pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root, ("work", "real"))
        assert error.value.reason == "symlink"
    finally:
        os.close(root)


@pytest.mark.parametrize(
    "harness,style", [("fake-agent", "anthropic"), ("claude-code", "anthropic"), ("codex-cli", "openai")]
)
def test_harness_config_identity_is_model_and_prompt_independent(harness, style):
    one = adapters.harness_config_identity(adapters.launch_for(harness, "model-a", style, "PROMPT A", {}))
    two = adapters.harness_config_identity(
        adapters.launch_for(harness, "model-b-2026", style, "PROMPT B", {})
    )
    assert one == two
    assert "{MODEL}" in one["command_line"] or "{MODEL}" in one["env"].values()
    assert "{PROMPT}" in one["command_line"]
    assert "model-a" not in json.dumps(one) and "PROMPT A" not in json.dumps(one)
    assert not any(v == "{TOKEN}" for v in one["env"].values())
    options = (
        {"mode": "sleep"} if harness == "fake-agent" else {"max_turns": 3} if harness == "claude-code" else {}
    )
    if options:
        three = adapters.harness_config_identity(
            adapters.launch_for(harness, "model-a", style, "PROMPT A", options)
        )
        assert three != one, "a real harness option must change the identity"
    # Positions, not value equality: an option whose text equals the model is kept.
    launch = adapters.launch_for(harness, "m", style, "m", options)
    identity = adapters.harness_config_identity(launch)
    assert launch.command_line.count("m") == len(launch.model_argv) + len(launch.prompt_argv)
    assert "m" not in identity["command_line"]


def test_harness_config_identity_keeps_coincident_option_values():
    one = adapters.launch_for("claude-code", "1", "anthropic", "p", {"max_turns": 1})
    two = adapters.launch_for("claude-code", "1", "anthropic", "p", {"max_turns": 2})
    identity_one = adapters.harness_config_identity(one)
    assert identity_one["command_line"][-1] == "1" and identity_one["command_line"][4] == "{MODEL}"
    assert identity_one != adapters.harness_config_identity(two)
    assert (
        adapters.harness_config_identity(
            adapters.launch_for("claude-code", "other", "anthropic", "q", {"max_turns": 1})
        )
        == identity_one
    )


def test_snapshot_treats_agent_owned_permission_denials_as_rejections(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root ignores file modes")
    make_tree(tmp_path / "work" / ".cb", [("devlog.jsonl", b"{}\n")])
    make_tree(tmp_path / "work" / "submission", [("SUBMISSION.toml", b""), ("controller.py", b"x")])
    os.chmod(tmp_path / "work" / ".cb" / "devlog.jsonl", 0)
    os.chmod(tmp_path / "work" / "submission" / "controller.py", 0)
    root = os.open(tmp_path, os.O_PATH | os.O_DIRECTORY)
    try:
        with pytest.raises(export.ExportRejected) as error:
            export.read_file_at(root, ("work", ".cb", "devlog.jsonl"), 1024)
        assert error.value.reason == "unreadable"
        with pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root)
        assert error.value.reason == "unreadable"
        os.chmod(tmp_path / "work" / "submission" / "controller.py", 0o644)
        os.chmod(tmp_path / "work" / "submission", 0)
        with pytest.raises(export.ExportRejected) as error:
            export.snapshot_submission(root)
        assert error.value.reason == "unreadable"
        os.chmod(tmp_path / "work" / "submission", 0o755)
        os.chmod(tmp_path / "work" / ".cb", 0)
        with pytest.raises(export.ExportRejected) as error:
            export.read_file_at(root, ("work", ".cb", "devlog.jsonl"), 1024)
        assert error.value.reason == "unreadable"
    finally:
        os.chmod(tmp_path / "work" / ".cb", 0o755)
        os.chmod(tmp_path / "work" / ".cb" / "devlog.jsonl", 0o644)
        os.close(root)
