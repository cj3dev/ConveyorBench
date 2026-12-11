"""One episode with the engine in this trusted process and the controller alone in Docker.

Spec 07 section 3.2 (revised): the controller container never contains
scenario files, keys or evaluator state. It speaks cb-ctrl/0.1 over its
stdin/stdout (`conveyorbench.sdk.host --stdio`); the runner's protocol and
deadline logic (`conveyorbench.runner.local`) drives it unchanged. On any
fatal status the container is killed and removed.

Every episode mounts its own copy of the imported submission (new inodes,
mtime/atime 0) from a neutral per-episode directory that is removed
afterwards, so no file under /submission is shared between two episodes.
After every episode the container must be proven absent; if it cannot be,
the result says so (``cleanup_error``) and the caller must stop launching.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from conveyorbench.engine import Engine, load_scenario
from conveyorbench.rng import derive_controller_seed
from conveyorbench.runner.local import (
    DEV_CONTROLLER_SECRET,
    MAX_LOG_BYTES,
    BoundedLog,
    EpisodeResult,
    ProtocolReader,
    _ControllerCrash,
    _ControllerTimeout,
    abort_engine,
    drive_protocol,
    send_message,
)
from conveyorbench.runner.replay import ReplayWriter
from conveyorbench.sdk.container import PIDS_LIMIT_EXIT

from .importer import copy_imported, import_submission

DEFAULT_IMAGE = "conveyorbench/controller-py312:0.1"
CONTAINER_SUBMISSION = "/submission"
HOST_COMMAND = (
    "python",
    "-P",
    "-s",
    "-m",
    "conveyorbench.sdk.container",
    "--submission",
    CONTAINER_SUBMISSION,
    "--stdio",
)
HARDENING = (
    "--network",
    "none",
    "--read-only",
    "--tmpfs",
    "/tmp:rw,noexec,nosuid,size=64m",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges",
    "--pids-limit",
    "64",
    "--memory",
    "1g",
    "--memory-swap",
    "1g",
    "--cpus",
    "1",
    "--user",
    "65534:65534",
    "--log-driver",
    "none",
    "--workdir",
    "/tmp",
    "--env",
    "LANG=C.UTF-8",
    "--env",
    "PYTHONHASHSEED=0",
    "--env",
    "PYTHONUNBUFFERED=1",
    "--env",
    "OPENBLAS_NUM_THREADS=1",
    "--env",
    "OMP_NUM_THREADS=1",
    "--env",
    "MKL_NUM_THREADS=1",
    "--env",
    "HOME=/tmp",
)
CONTAINER_LABEL = "org.conveyorbench.controller"
OWNER_LABEL = "org.conveyorbench.owner"
CGROUP_ROOT = Path("/sys/fs/cgroup/system.slice")
DOCKER_CLIENT_ERROR_EXIT = 125
END_GRACE_SECONDS = 5
# Parent of the per-episode submission copies. The controller can read this name in
# /proc/self/mountinfo, so it must say nothing about the operator, study or submission.
EPISODE_ROOT = Path("/tmp")
EPISODE_PREFIX = "cb-ep-"
REMOVE_ATTEMPTS = 3
REMOVE_RETRY_SECONDS = 1.0
REMOVE_SETTLE_SECONDS = 0.2


@dataclass(frozen=True, slots=True)
class DockerEpisodeResult(EpisodeResult):
    """Keep the timeout origin when host evidence relabels its status.

    ``cleanup_error`` is set when the container could not be proven removed. The
    episode's own outcome stands, but that container may still be running.
    """

    timed_out: bool = False
    cleanup_error: str = ""


class _CountingReader(ProtocolReader):
    """ProtocolReader that remembers whether the controller ever spoke (infra-error attribution)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.messages = 0

    def read(self, deadline: float) -> dict:
        value = super().read(deadline)
        self.messages += 1
        return value


def container_name() -> str:
    return f"cb-ctrl-{uuid.uuid4().hex[:16]}"


def docker_command(submission_dir: Path, image: str, name: str, docker: str = "docker") -> list[str]:
    """Lane X flags with explicit removal and sdk.container as protocol-safe PID 1."""
    return [
        docker,
        "run",
        "-i",
        "--name",
        name,
        *HARDENING,
        "--label",
        f"{CONTAINER_LABEL}=1",
        "--label",
        f"{OWNER_LABEL}={owner_identity()}",
        "-v",
        f"{submission_dir}:{CONTAINER_SUBMISSION}:ro",
        image,
        *HOST_COMMAND,
    ]


def _process_start(pid: int) -> str | None:
    try:
        # comm may contain spaces or ')'; fields after the last ')' are stable.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def owner_identity() -> str:
    machine = Path("/etc/machine-id").read_text().strip()
    namespace = os.readlink("/proc/self/ns/pid").split("[")[1].rstrip("]")
    host = f"{machine}-{namespace}"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return f"{host}:{boot}:{os.getpid()}:{_process_start(os.getpid())}"


def reap_stale_containers(docker: str = "docker") -> None:
    """Reap only this host's labelled containers whose owner process has gone.

    Boot and process start identities protect concurrent evaluators and PID reuse.
    Unknown/remote owners are preserved for explicit operator cleanup.
    """
    current_host, current_boot, _, _ = owner_identity().split(":")
    done = _docker(
        docker,
        "ps",
        "-a",
        "--filter",
        f"label={CONTAINER_LABEL}=1",
        "--format",
        '{{.ID}}|{{.Label "' + OWNER_LABEL + '"}}',
    )
    if done.returncode:
        raise OSError("cannot enumerate evaluator containers")
    for line in done.stdout.splitlines():
        container, sep, owner = line.partition("|")
        parts = owner.split(":")
        if not sep or len(parts) != 4 or parts[0] != current_host or not parts[2].isdigit():
            continue
        if parts[1] != current_boot or _process_start(int(parts[2])) != parts[3]:
            removed = _docker(docker, "rm", "-f", container)
            if removed.returncode:
                raise OSError("cannot reap stale evaluator container")


def _docker(docker: str, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        [docker, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def _image_available(docker: str, image: str) -> str | None:
    done = _docker(docker, "image", "inspect", "--format", "{{.Id}}", image)
    digest = done.stdout.strip()
    if (
        done.returncode == 0
        and len(digest) == 71
        and digest.startswith("sha256:")
        and all(c in "0123456789abcdef" for c in digest[7:])
    ):
        return digest
    return None


def _inspect(docker: str, name: str) -> dict | None:
    done = _docker(
        docker,
        "inspect",
        "--format",
        "{{.Id}} {{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}} {{.State.StartedAt}}",
        name,
    )
    if done.returncode != 0:
        return None
    parts = done.stdout.split()
    if len(parts) != 5:
        return None
    return {
        "id": parts[0],
        "status": parts[1],
        "oom_killed": parts[2] == "true",
        "exit_code": parts[3],
        "started_at": parts[4],
    }


def _cgroup_counter(container_id: str, file: str, key: str) -> int | None:
    for path in (
        CGROUP_ROOT / f"docker-{container_id}.scope" / file,
        Path("/sys/fs/cgroup/docker") / container_id / file,
    ):
        try:
            text = path.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            name, _, value = line.partition(" ")
            if name == key and value.strip().isdigit():
                return int(value)
    return None


def classify_resource_limit(status: str, info: dict | None, log_tail: str) -> tuple[str, str | None]:
    """Prefer host evidence, then PID 1's failure label; logs are never evidence.

    Same-uid ptrace can spoof PID 1's label, but only relabels a failure and
    never grants success or an infrastructure retry.
    """
    if status not in {"CONTROLLER_CRASH", "CONTROLLER_TIMEOUT"}:
        return status, None
    if info is not None:
        if info["oom_killed"]:
            return "RESOURCE_LIMIT", "R_MEMORY"
        if info.get("status") == "running":
            if (_cgroup_counter(info["id"], "memory.events", "oom_kill") or 0) > 0:
                return "RESOURCE_LIMIT", "R_MEMORY"
            if (_cgroup_counter(info["id"], "pids.events", "max") or 0) > 0:
                return "RESOURCE_LIMIT", "R_PIDS"
        if info.get("status") == "exited" and str(info.get("exit_code")) == str(PIDS_LIMIT_EXIT):
            return "RESOURCE_LIMIT", "R_PIDS"
    return status, None


def _kill_client(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _container_absent(docker: str, name: str) -> bool:
    """True only when Docker itself answers that no such container exists.

    A daemon that is unreachable, slow or failing proves nothing and does not count.
    """
    try:
        done = _docker(docker, "inspect", "--type", "container", "--format", "{{.Id}}", name)
    except (OSError, subprocess.SubprocessError):
        return False
    message = done.stderr.lower()
    return done.returncode != 0 and ("no such container" in message or "no such object" in message)


def _remove_container(docker: str, name: str) -> str:
    """Kill and remove the container, then prove it is gone.

    Returns "" once ``docker inspect`` reports that it does not exist, otherwise
    (after ``REMOVE_ATTEMPTS`` tries) the reason removal is unverified.
    """
    for attempt in range(REMOVE_ATTEMPTS):
        if attempt:
            time.sleep(REMOVE_RETRY_SECONDS)
        for verb in (("kill",), ("rm", "-f")):
            try:
                _docker(docker, *verb, name, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass
        if _container_absent(docker, name):
            # Asked twice: a create that the daemon had already accepted may land after the first answer.
            time.sleep(REMOVE_SETTLE_SECONDS)
            if _container_absent(docker, name):
                return ""
    return f"container {name} is not verified as removed after {REMOVE_ATTEMPTS} attempts"


def _private_submission(source: str | os.PathLike[str], root: str | os.PathLike[str] | None) -> Path:
    """A fresh copy of the imported submission in a new 0700 directory under the neutral root."""
    holder = Path(tempfile.mkdtemp(prefix=EPISODE_PREFIX, dir=EPISODE_ROOT if root is None else root))
    try:
        copy_imported(source, holder / "s")
    except BaseException:
        shutil.rmtree(holder, ignore_errors=True)
        raise
    return holder / "s"


def run_docker_episode(
    scenario,
    submission_dir: str | os.PathLike[str],
    *,
    image: str = DEFAULT_IMAGE,
    replay_path: str | os.PathLike[str] | None = None,
    controller_seed: int | None = None,
    limits: dict | None = None,
    docker: str = "docker",
    manifest: dict | None = None,
    deadline: float | None = None,
    episode_root: str | os.PathLike[str] | None = None,
) -> EpisodeResult:
    """Run one episode on a private copy of the submission.

    The replay is streamed even when the caller does not retain an artifact.
    ``episode_root`` (default ``EPISODE_ROOT``) receives the per-episode copy;
    its name is visible to the controller.
    """
    with tempfile.TemporaryDirectory(prefix="cb-episode-") as directory:
        if manifest is None:
            imported = import_submission(submission_dir, Path(directory) / "import")
            submission_dir, manifest = imported.path, imported.manifest
        kwargs = {
            "image": image,
            "controller_seed": controller_seed,
            "limits": limits,
            "docker": docker,
            "manifest": manifest,
            "deadline": deadline,
        }
        path = replay_path if replay_path is not None else Path(directory) / "episode.cbr.jsonl"
        try:
            private = _private_submission(submission_dir, episode_root)
        except OSError as error:
            # Nothing was launched and no replay exists: infrastructure, never the controller.
            return DockerEpisodeResult(
                "EVAL_INFRA_ERROR",
                {
                    "status": "EVAL_INFRA_ERROR",
                    "container_exit": None,
                    "infra_error": "cannot prepare the per-episode submission copy; see diagnostics",
                },
                None,
                [],
                "",
                "I_EPISODE_DIR",
                str(error),
                network_namespace=True,
            )
        try:
            result = _run_docker_episode(scenario, private, replay_path=path, **kwargs)
        finally:
            shutil.rmtree(private.parent, ignore_errors=True)
        return replace(result, replay_path=None) if replay_path is None else result


def _run_docker_episode(
    scenario,
    submission_dir: str | os.PathLike[str],
    *,
    image: str = DEFAULT_IMAGE,
    replay_path: str | os.PathLike[str] | None = None,
    controller_seed: int | None = None,
    limits: dict | None = None,
    docker: str = "docker",
    manifest: dict | None = None,
    deadline: float | None = None,
) -> EpisodeResult:
    """Run one episode with exactly ``submission_dir`` mounted; callers pass a private copy.

    ``scenario`` is a loaded Scenario, a path or a dict; it stays in this
    process. The result's summary carries an extra ``"resource"`` key
    ("R_MEMORY"/"R_PIDS") when the status is RESOURCE_LIMIT and
    ``"container_exit"`` with the docker client's exit code.
    """
    cleanup: list[str] = []
    result = _drive_container(
        scenario,
        submission_dir,
        cleanup,
        image=image,
        replay_path=replay_path,
        controller_seed=controller_seed,
        limits=limits,
        docker=docker,
        manifest=manifest,
        deadline=deadline,
    )
    return replace(result, cleanup_error=cleanup[0]) if cleanup else result


def _drive_container(
    scenario,
    submission_dir: str | os.PathLike[str],
    cleanup: list[str],
    *,
    image: str,
    replay_path: str | os.PathLike[str] | None,
    controller_seed: int | None,
    limits: dict | None,
    docker: str,
    manifest: dict | None,
    deadline: float | None,
) -> DockerEpisodeResult:
    """The episode itself. A removal that cannot be verified is appended to ``cleanup``."""
    submission = Path(submission_dir).resolve()
    loaded = scenario if hasattr(scenario, "sha256") else load_scenario(scenario)
    if controller_seed is None:
        controller_seed = derive_controller_seed(DEV_CONTROLLER_SECRET, loaded.sha256)
    replay = ReplayWriter(replay_path, retain=False)
    engine = Engine(
        loaded,
        controller_seed=controller_seed,
        limits=limits,
        replay=replay,
        controller_name=manifest["name"],
    )
    name = container_name()
    log = BoundedLog(MAX_LOG_BYTES)
    process: subprocess.Popen | None = None
    reader: _CountingReader | None = None
    proto_fd = -1
    reason: str | None = None
    replay_failed = False
    try:
        try:
            # Trusted preflight: if this fails we have not launched docker run,
            # so no controller can have executed. Do not infer this from exit125.
            resolved = _image_available(docker, image)
            if not resolved:
                raise OSError("controller image unavailable or Docker daemon unreachable")
            pinned_image = resolved if isinstance(resolved, str) else image
            process = subprocess.Popen(
                docker_command(submission, pinned_image, name, docker),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                close_fds=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            status, code, detail = abort_engine(engine, "EVAL_INFRA_ERROR", "I_DOCKER", str(error))
            replay_failed = code == "I_REPLAY"
            summary = engine.summary() | {
                "container_exit": None,
                "infra_error": "trusted Docker preflight failed; see diagnostics",
            }
            return DockerEpisodeResult(
                status,
                summary | {"status": status},
                _str(replay_path),
                [],
                str(error),
                code,
                detail,
                network_namespace=True,
            )
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None
        proto_fd = os.dup(process.stdout.fileno())
        log_fd = os.dup(process.stderr.fileno())
        process.stdout.close()
        process.stderr.close()
        # The reader owns log_fd (it closes it on EOF); proto_fd is closed below.
        reader = _CountingReader(proto_fd, process, log_fd=log_fd, log=log)
        out_fd = process.stdin.fileno()

        status, timing = drive_protocol(engine, reader, out_fd, deadline=deadline)
        timed_out = status == "CONTROLLER_TIMEOUT"
        if deadline is not None and time.monotonic() >= deadline and status == "CONTROLLER_TIMEOUT":
            status = "RESOURCE_LIMIT"
            reader.error_code, reader.detail = "R_SUBMISSION_WALL", "submission wall-time budget exceeded"

        if status == "OK":
            try:
                send_message(
                    out_fd,
                    {"type": "end", "reason": "horizon", "tick": engine.tick},
                    time.monotonic() + END_GRACE_SECONDS,
                    reader,
                )
                process.stdin.close()
            except (_ControllerTimeout, _ControllerCrash, OSError):
                pass
            deadline = time.monotonic() + END_GRACE_SECONDS
            reader.drain_log(deadline)
            try:
                process.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
            return DockerEpisodeResult(
                "OK",
                engine.summary() | {"container_exit": process.poll(), "image_digest": pinned_image},
                _str(replay_path),
                timing,
                log.tail(),
                log_bytes={"stderr": len(log.getvalue())},
                log_dropped_bytes={"stderr": log.dropped_bytes},
                network_namespace=True,
            )

        # Fatal: inspect the container BEFORE removing it, then classify.
        replay_failed = reader.error_code == "I_REPLAY"
        info = None if replay_failed else _inspect(docker, name)
        if (
            status == "CONTROLLER_CRASH"
            and reader.messages == 0
            and process.poll() == DOCKER_CLIENT_ERROR_EXIT
            and (
                info is not None
                and info["status"] in {"created", "exited"}
                and info.get("started_at") == "0001-01-01T00:00:00Z"
            )
        ):
            status = "EVAL_INFRA_ERROR"
        reader.drain_log(time.monotonic() + 0.2)
        status, reason = classify_resource_limit(status, info, log.getvalue().decode("utf-8", "replace"))
        status, code, detail = abort_engine(engine, status, reader.error_code, reader.detail)
        replay_failed = code == "I_REPLAY"
        if replay_failed:
            reason = None
        summary = engine.summary() | {
            "status": status,
            "container_exit": process.poll(),
            "image_digest": pinned_image,
        }
        if code == "E_EVALUATOR":
            summary["flags"] = ["evaluator_disagreement"]
        if reason is not None:
            summary["resource"] = reason
        if status == "EVAL_INFRA_ERROR":
            summary["infra_error"] = "trusted replay or Docker failure; see diagnostics"
        return DockerEpisodeResult(
            status,
            summary,
            _str(replay_path),
            timing,
            log.tail(),
            reason or (code if replay_failed else "I_DOCKER" if status == "EVAL_INFRA_ERROR" else code),
            reason or detail,
            {"stderr": len(log.getvalue())},
            {"stderr": log.dropped_bytes},
            network_namespace=True,
            timed_out=timed_out,
        )
    except Exception as error:  # noqa: BLE001 - post-launch trusted failures never earn retries
        status, code, detail = abort_engine(engine, "PROTOCOL_ERROR", "E_EVALUATOR", str(error))
        replay_failed = code == "I_REPLAY"
        # Post-launch exceptions never grant an automatic retry, including failed inspection.
        return DockerEpisodeResult(
            "PROTOCOL_ERROR",
            {"status": "PROTOCOL_ERROR", "flags": ["evaluator_disagreement"], "image_digest": image},
            _str(replay_path),
            [],
            log.tail(),
            "E_EVALUATOR",
            str(error),
            network_namespace=True,
        )
    finally:
        if process is not None:
            # The client goes first: while ``docker run`` is still alive a create may be pending, and
            # an "absent" answer taken before it settles would prove nothing.
            _kill_client(process)
            # Only a launched ``docker run`` can have created the container.
            unverified = _remove_container(docker, name)
            if unverified:
                cleanup.append(unverified)
        if process is not None:
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass
        owned = [proto_fd]
        if reader is not None:
            owned.extend(reader.logs)
        for fd in owned:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if engine._reset and not engine.done and not replay_failed:
            abort_engine(engine, "EVAL_INFRA_ERROR")


def _str(path) -> str | None:
    return None if path is None else str(path)
