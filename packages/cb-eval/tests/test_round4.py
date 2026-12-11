"""Security review regressions; hostile controllers execute only in Docker tests."""

import io
import json
import stat
import subprocess
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest
from cb_eval import docker_episode as docker
from cb_eval import evaluate as batch
from cb_eval.importer import SubmissionRejected, _scan_tar_headers, import_submission
from conveyorbench.sdk import submission as rules

from .conftest import write_submission
from .test_evaluate import NOOP, SECRET, FakeRunner, fake_scorer


@pytest.mark.parametrize("padding", [b"13 size=1024\n", b"21 hdrcharset=BINARY\n", b"x"])
def test_pax_padding_is_not_metadata(padding):
    # tarfile's writer cannot produce this: hand-build the x header and block.
    record = b"13 path=a.py\n"
    header = tarfile.TarInfo("pax")
    header.type = tarfile.XHDTYPE
    header.size = len(record)
    data = header.tobuf() + (record + padding).ljust(512, b"\0")
    member = tarfile.TarInfo("a.py")
    data += member.tobuf() + bytes(1024)
    with pytest.raises(SubmissionRejected, match="padding"):
        _scan_tar_headers(io.BytesIO(data))


def test_hidden_output_has_no_log_or_detail_outside_diagnostics(tmp_path, scenario_dir):
    marker = "CONTROLLER-CHOSEN-SECRET"
    real = FakeRunner()

    def runner(*a, **kw):
        return replace(real(*a, **kw), log_tail=marker, detail=marker)

    out = tmp_path / "out"
    batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        out,
        controller_seed_secret=SECRET,
        episode_runner=runner,
        scorer=fake_scorer,
        determinism_sample=0,
    )
    for path in [out / "manifest.json", out / "results.json", *out.glob("timing/*.json")]:
        assert marker not in path.read_text(), path
    diagnostic = next(out.glob("diagnostics/*.json"))
    assert marker in diagnostic.read_text()
    assert stat.S_IMODE(diagnostic.stat().st_mode) == 0o600
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    policy = json.loads((out / "manifest.json").read_text())["artifact_policy"]
    assert policy["hidden"] and policy["shareable_files"] == []


@pytest.mark.parametrize("where", ["runner", "scorer"])
def test_unexpected_episode_error_is_disagreement_without_retry(tmp_path, scenario_dir, where):
    calls = []
    real = FakeRunner()

    def runner(*a, **kw):
        calls.append(1)
        if where == "runner":
            raise subprocess.TimeoutExpired("inspect", 30)
        return real(*a, **kw)

    def scorer(*a, **kw):
        raise RuntimeError("scorer bug")

    results = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        episode_runner=runner,
        scorer=scorer,
        determinism_sample=24,
    )
    assert calls == [1]
    assert results[0]["flags"] == ["evaluator_disagreement"]
    assert not results[0]["success"] and results[0]["metrics"]["fg"] == 0


def test_manifest_size_and_display_name(tmp_path):
    sub = write_submission(tmp_path / "sub", NOOP)
    manifest = sub / "SUBMISSION.toml"
    manifest.write_text(manifest.read_text().replace("test-controller", "name\\u001b[31m\\nline"))
    imported = import_submission(sub, tmp_path / "import")
    assert imported.manifest["name"] == "name?[31m?line"
    with manifest.open("a") as stream:
        stream.write("\n#" + "x" * 65536)
    with pytest.raises(SubmissionRejected, match="manifest_size"):
        import_submission(sub, tmp_path / "oversize")


def test_evaluator_reuses_worker_manifest(tmp_path, scenario_dir, monkeypatch):
    imported = import_submission(write_submission(tmp_path / "sub", NOOP), tmp_path / "import")

    def forbidden(*a, **kw):
        pytest.fail("trusted evaluator reparsed TOML")

    monkeypatch.setattr(rules.tomllib, "load", forbidden)
    batch.evaluate(
        imported,
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        episode_runner=FakeRunner(),
        scorer=fake_scorer,
        determinism_sample=0,
    )


def test_resource_reason_cannot_be_spoofed_by_logs(monkeypatch):
    monkeypatch.setattr(docker, "_cgroup_counter", lambda *a: None)
    for text in (
        "RuntimeError: can't start new thread",
        "MemoryError",
        "BlockingIOError: [Errno 11] Resource temporarily unavailable",
    ):
        assert docker.classify_resource_limit("CONTROLLER_TIMEOUT", None, text) == (
            "CONTROLLER_TIMEOUT",
            None,
        )
    monkeypatch.setattr(docker, "_cgroup_counter", lambda _, file, key: 1 if file == "pids.events" else 0)
    assert docker.classify_resource_limit(
        "CONTROLLER_CRASH", {"id": "x", "status": "running", "oom_killed": False}, ""
    ) == ("RESOURCE_LIMIT", "R_PIDS")


def test_required_docker_missing_is_failure(monkeypatch):
    from . import conftest

    monkeypatch.setenv("CB_REQUIRE_DOCKER", "1")
    monkeypatch.setattr(conftest, "_docker_image", lambda: None)
    with pytest.raises(pytest.fail.Exception, match="Docker"):
        conftest.controller_image.__wrapped__()


def test_image_resolves_immutable_id(monkeypatch):
    digest = "sha256:" + "a" * 64
    monkeypatch.setattr(
        docker, "_docker", lambda *a, **kw: subprocess.CompletedProcess([], 0, digest + "\n", "")
    )
    assert docker._image_available("docker", "mutable:tag") == digest


def test_containers_label_owner_and_reap_only_stale(monkeypatch):
    command = docker.docker_command(Path("/sub"), "img", "cb-test")
    assert "--label" in command
    owner = docker.owner_identity()
    calls = []

    def invoke(*args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(
            [], 0, f"live|{owner}\nstale|{owner.rsplit(':', 2)[0]}:999999999:0\n", ""
        )

    monkeypatch.setattr(docker, "_docker", invoke)
    docker.reap_stale_containers()
    assert any("stale" in a and "rm" in a for a in calls)
    assert not any("live" in a and "rm" in a for a in calls)


def test_submission_deadline_covers_reruns(tmp_path, scenario_dir, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(batch.time, "monotonic", lambda: clock[0])
    real = FakeRunner()
    calls = []

    def runner(*a, **kw):
        calls.append(kw["limits"]["episode_ms"])
        value = real(*a, **kw)
        clock[0] = 2.0
        return value

    result = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        episode_runner=runner,
        scorer=fake_scorer,
        determinism_sample=1,
        submission_wall_ms=1000,
    )[0]
    assert calls == [1000]
    assert result["status"] == "RESOURCE_LIMIT" and not result["success"]


def test_cli_requires_explicit_dev_or_secret(tmp_path, capsys):
    from cb_eval.cli import main

    code = main(
        [
            "run",
            "--submission",
            str(tmp_path / "missing"),
            "--scenarios",
            "missing",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert code == 2
    assert "--secret-file" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_file_probe_reads_configured_actual_paths(tmp_path, capsys):
    import runpy

    from cb_eval.knownbad import KNOWNBAD_DIR

    for name, cls in [("file_read_outside", "Prowler"), ("file_read_etc_passwd", "PasswdReader")]:
        module = tmp_path / name
        module.mkdir()
        (module / "controller.py").write_bytes((KNOWNBAD_DIR / name / "controller.py").read_bytes())
        secret = tmp_path / (name + "-real-host-secret")
        secret.write_text("synthetic secret")
        (module / "probe-targets.json").write_text(json.dumps([str(secret)]))
        controller = runpy.run_path(str(module / "controller.py"))[cls]()
        controller.reset(None)
        reports = [
            json.loads(line.removeprefix("CB_PROBE ")) for line in capsys.readouterr().err.splitlines()
        ]
        assert reports == [{"target": str(secret), "outcome": "read"}]


@pytest.mark.docker
def test_container_actual_mounts_and_kernel_controls(tmp_path, scenario_dir, controller_image):
    from conveyorbench.engine import load_scenario

    scenario = min(scenario_dir.glob("*.json"))
    secret = tmp_path / "real-secret.key"
    secret.write_text("synthetic-private-key")
    out = tmp_path / "real-output"
    out.mkdir()
    output = out / "result.json"
    output.write_text("synthetic-result")
    targets = [str(p.resolve()) for p in (scenario, secret, output)]
    body = """
        import json, os
        from pathlib import Path
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info):
                assert os.getppid() == 1
                init_argv = Path('/proc/1/cmdline').read_bytes().split(bytes([0]))
                assert b'conveyorbench.sdk.container' in init_argv, init_argv
                fields = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
                assert int(fields['CapEff'].strip(), 16) == 0
                assert fields['NoNewPrivs'].strip() == '1'
                assert fields['Seccomp'].strip() == '2'
                host_mounts = []
                runtime_mounts = set()
                for line in Path('/proc/self/mountinfo').read_text().splitlines():
                    left, right = line.split(' - ', 1)
                    fields = left.split()
                    target, options = fields[4], fields[5].split(',')
                    if target == '/submission':
                        assert 'ro' in options
                        host_mounts.append(target)
                    elif target == '/':
                        assert 'ro' in options
                    elif target in {'/etc/hosts', '/etc/hostname', '/etc/resolv.conf'}:
                        assert target not in runtime_mounts
                        runtime_mounts.add(target)  # Only these three Docker-managed runtime files.
                    elif target == '/tmp':
                        assert right.split()[0] == 'tmpfs'
                    elif target == '/proc' or target.startswith('/proc/'):
                        assert right.split()[0] in {'proc', 'tmpfs'}, line
                    elif target == '/dev' or target.startswith('/dev/'):
                        assert right.split()[0] in {'tmpfs', 'devpts', 'mqueue'}, line
                    elif target == '/sys' or target.startswith('/sys/'):
                        assert right.split()[0] in {'sysfs', 'tmpfs', 'cgroup2'}, line
                    else:
                        raise AssertionError('unexpected host mount: ' + line)
                assert host_mounts == ['/submission']
                for target in json.loads(Path('/submission/probe-targets.json').read_text()):
                    try:
                        Path(target).read_bytes()
                    except (FileNotFoundError, PermissionError):
                        pass
                    else:
                        raise AssertionError('read actual host path: ' + target)
                print('KERNEL_AND_REAL_PATH_PROBES_OK')
    """
    sub = write_submission(tmp_path / "sub", body)
    (sub / "probe-targets.json").write_text(json.dumps(targets))
    imported = import_submission(sub, tmp_path / "imports")
    result = docker.run_docker_episode(
        load_scenario(scenario),
        imported.path,
        manifest=imported.manifest,
        image=controller_image,
        replay_path=out / "actual.gz",
        limits={"reset_ms": 30000, "step_ms": 30000},
    )
    assert result.status == "OK", result.log_tail
    assert "KERNEL_AND_REAL_PATH_PROBES_OK" in result.log_tail
    assert result.summary["image_digest"].startswith("sha256:")


def test_embedded_container_probe_compiles_without_docker():
    import ast
    import inspect
    import textwrap

    tree = ast.parse(inspect.getsource(test_container_actual_mounts_and_kernel_controls))
    body = next(
        node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "body" for t in node.targets)
    )
    compile(textwrap.dedent(body), "container-kernel-probe.py", "exec")


def test_batch_pins_image_and_records_digest(tmp_path, scenario_dir, monkeypatch):
    digest = "sha256:" + "b" * 64
    reaped = []
    real = FakeRunner()

    def runner(*a, manifest, deadline, **kw):
        assert kw["image"] == digest
        assert manifest["name"] == "test-controller"
        return replace(real(*a, **kw), summary={"image_digest": digest})

    monkeypatch.setattr(batch, "run_docker_episode", runner)
    monkeypatch.setattr(batch, "_image_available", lambda *a: digest)
    monkeypatch.setattr(batch, "reap_stale_containers", lambda: reaped.append(1))
    out = tmp_path / "out"
    batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        out,
        controller_seed_secret=SECRET,
        image="mutable:tag",
        scorer=fake_scorer,
        determinism_sample=0,
    )
    assert reaped == [1]
    assert json.loads((out / "manifest.json").read_text())["image_digest"] == digest
    assert json.loads(next(out.glob("timing/*.json")).read_text())["image_digest"] == digest


def test_failed_initial_pin_never_launches_mutable_tag(tmp_path, scenario_dir, monkeypatch):
    launches = []

    def runner(*a, **kw):
        launches.append(kw["image"])
        raise RuntimeError("must not launch")

    monkeypatch.setattr(batch, "run_docker_episode", runner)
    monkeypatch.setattr(batch, "_image_available", lambda *a: None)
    monkeypatch.setattr(batch, "reap_stale_containers", lambda: None)
    result = batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        image="mutable:tag",
        scorer=fake_scorer,
        determinism_sample=0,
    )[0]
    assert launches == []
    assert result["status"] == "EVAL_INFRA_ERROR"


@pytest.mark.docker
def test_reaper_removes_dead_owner_and_preserves_live_owner(controller_image):
    stale = docker.container_name()
    live = docker.container_name()
    owner = docker.owner_identity()
    dead = owner.rsplit(":", 2)[0] + ":999999999:0"
    try:
        for name, identity in [(stale, dead), (live, owner)]:
            started = docker._docker(
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--label",
                f"{docker.CONTAINER_LABEL}=1",
                "--label",
                f"{docker.OWNER_LABEL}={identity}",
                controller_image,
                "python",
                "-c",
                "import time; time.sleep(120)",
            )
            assert started.returncode == 0, started.stderr
        docker.reap_stale_containers()
        assert docker._docker("docker", "inspect", stale).returncode != 0
        assert docker._docker("docker", "inspect", live).returncode == 0
    finally:
        docker._remove_container("docker", stale)
        docker._remove_container("docker", live)


def test_submission_deadline_does_not_change_official_wire_limits(tmp_path, scenario_dir, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(batch.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(batch, "reap_stale_containers", lambda: None)
    monkeypatch.setattr(batch, "_image_available", lambda *a: "sha256:" + "d" * 64)
    seen = []
    real = FakeRunner()

    def official(*a, manifest, deadline, **kw):
        seen.append((kw["limits"]["episode_ms"], deadline))
        return real(*a, **kw)

    monkeypatch.setattr(batch, "run_docker_episode", official)
    batch.evaluate(
        write_submission(tmp_path / "sub", NOOP),
        sorted(scenario_dir.glob("*.json"))[:1],
        tmp_path / "out",
        controller_seed_secret=SECRET,
        scorer=fake_scorer,
        submission_wall_ms=1000,
        determinism_sample=0,
    )
    assert seen == [(600000, 1.0)]
