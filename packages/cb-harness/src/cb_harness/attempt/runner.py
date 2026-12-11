"""One sealed attempt, foreground, host-controlled from first byte to receipt.

Sequence: preflight -> gateway child on a private Unix socket -> container (PID 1 =
init + loopback relay, trusted only until the harness starts; --network none, tmpfs /work) ->
the sandbox as the daemon reports it is compared with what was asked for, and the host opens
its handle on the container root -> mint -> `docker exec` the harness -> watchdog (wall
clock, gateway liveness, container state) -> freeze (revoke token, `docker pause` verified
through `docker inspect`) -> export (the host reads the frozen tmpfs from the handle it took
on /proc/<init pid>/root before the harness started, with O_NOFOLLOW, regular files only,
bounded; nothing in the container runs) -> `cb check` in a throwaway container -> close
gateway, summarize telemetry, receipt. Everything is bounded; any failure cleans up.

INFRA_ERROR attempts are retried and do not count (spec 05 §6.1), so nothing a process in the
sandbox can bring about is ever filed as an infra signal here; see outcome.py.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..gateway import telemetry as gateway_telemetry
from ..gateway.config import Config as GatewayDefaults
from . import adapters, export, outcome, receipt, taskpack
from .dockerctl import CONTAINER_LABEL, OWNER_LABEL, Docker, DockerError, owner_identity
from .gateway_process import GatewayFailed, GatewayProcess

GIB = 1024 * 1024 * 1024
MIB = 1024 * 1024
PTRACE_SCOPE_PATH = "/proc/sys/kernel/yama/ptrace_scope"
INIT_COMMAND = ["python3", "-P", "-s", "/opt/cb/bin/cb-attempt-init.py"]
CHECK_HARDENING = (
    "--network",
    "none",
    "--read-only",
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
    "1000:1000",
    "--tmpfs",
    "/tmp:rw,size=256m,uid=1000,gid=1000",
    "--tmpfs",
    "/home/agent:rw,size=64m,uid=1000,gid=1000",
    "--workdir",
    "/tmp",
    "--env",
    "HOME=/home/agent",
    "--log-driver",
    "none",
)


class PreflightError(RuntimeError):
    pass


@dataclass
class AttemptConfig:
    attempt_id: str
    harness: str
    model_requested: str
    upstream: str
    gateway_config: str
    image: str = "conveyorbench/agent:0.1"
    wall_clock_s: int = 3600
    grace_s: int = 60
    spend_cap_micro_usd: int | None = None
    max_output_tokens: int = 4096
    max_steps: int | None = None
    rate: dict = field(default_factory=lambda: {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2})
    cpus_milli: int = 2000
    memory_bytes: int = 4 * GIB
    pids_limit: int = 512
    tmpfs_bytes: dict = field(
        default_factory=lambda: {"/work": 1 * GIB, "/home/agent": 512 * MIB, "/tmp": 512 * MIB}
    )
    export_max_bytes: int = 64 * MIB
    log_max_bytes: int = 64 * MIB
    harness_options: dict = field(default_factory=dict)
    request_settings: dict | None = None
    docker: str = "docker"
    python: str | None = None
    declared: dict = field(
        default_factory=lambda: {
            "plan_sha256": None,
            "system_id": None,
            "system_config_sha256": None,
            "budgets": None,
            "benchmark": None,
            "environment": None,
        }
    )
    poll_s: float = 0.5
    environ: dict | None = None
    # Run although the host lets same-uid processes trace each other. The receipt then carries
    # a failed integrity check, so the attempt cannot be published.
    allow_ptrace_scope_0: bool = False


def host_ptrace_scope(path=PTRACE_SCOPE_PATH):
    """This host's kernel.yama.ptrace_scope, or None when it cannot be read (no Yama).

    At 0 any process in the sandbox may attach to any other one of its uid, the container's
    init and the harness included. From 1 on a process may attach only to its own descendants,
    and neither init nor the harness descends from anything the agent starts.
    """
    try:
        text = Path(path).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    return int(text) if text.isdecimal() and len(text) < 4 else None


def _now_ms():
    return int(time.time() * 1000)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class _BoundedSink(threading.Thread):
    """Copy a pipe into a file up to a byte bound; count what was dropped."""

    def __init__(self, stream, path, max_bytes):
        super().__init__(daemon=True)
        self.stream, self.path, self.max_bytes = stream, Path(path), max_bytes
        self.written = 0
        self.truncated = False

    def run(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = self.stream.read(1 << 16)
                if not chunk:
                    break
                room = self.max_bytes - self.written
                if room <= 0:
                    self.truncated = True
                    continue
                handle.write(chunk[:room])
                self.written += min(len(chunk), room)
                if len(chunk) > room:
                    self.truncated = True
        self.stream.close()


class AttemptRunner:
    def __init__(self, config, attempt_dir):
        self.config = config
        self.dir = Path(attempt_dir).resolve()  # docker -v needs absolute host paths
        self.docker = Docker(config.docker)
        self.log_lines = []
        self.container = None
        self.checker = None
        self.gateway = None
        self.socket_dir = None
        self.env_file = None
        self.root_fd = None  # O_PATH on the container root, taken before the harness starts
        self.init_pid = None
        self.ptrace_scope = receipt.not_observed("preflight did not run")
        self.timing = {name: None for name in receipt.TIMING_KEYS}
        self.infra = []
        self.checks = []
        self.artifacts = {}

    # --- utilities -------------------------------------------------------------------------

    def log(self, message):
        line = f"{_now_ms()} {message}"
        self.log_lines.append(line)
        with (self.dir / "runner.log").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def check(self, name, ok, detail=""):
        self.checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:256]})
        self.log(f"check {name} {'ok' if ok else 'FAILED'} {detail}")

    def artifact(self, name, path, truncated=False):
        path = Path(path)
        if not path.is_file() or path.is_symlink():
            return
        self.artifacts[name] = {
            "path": path.relative_to(self.dir).as_posix(),
            "sha256": receipt.file_sha256(path),
            "bytes": path.stat().st_size,
            "truncated": bool(truncated),
        }

    # --- preflight -------------------------------------------------------------------------

    def preflight(self):
        c = self.config
        if not receipt.ATTEMPT_ID.fullmatch(c.attempt_id):
            raise PreflightError("attempt id must match [A-Za-z0-9._-]{1,64}")
        if c.harness not in receipt.HARNESSES:
            raise PreflightError("unknown harness")
        if c.wall_clock_s < 60 or c.grace_s < 5:
            raise PreflightError("wall_clock_s must be >= 60 and grace_s >= 5")
        if c.max_steps is not None:
            raise PreflightError("max_steps is not enforced by this runner; the plan must declare null")
        rate = {"requests_per_minute": 60, "burst": 10, "max_concurrent": 2, **c.rate}
        if any(type(value) is not int or value <= 0 for value in rate.values()):
            raise PreflightError("rate limits must be positive integers")
        scope = host_ptrace_scope()
        restricted = scope is not None and scope >= 1
        if not restricted and not c.allow_ptrace_scope_0:
            raise PreflightError(
                f"kernel.yama.ptrace_scope is {'unreadable' if scope is None else scope}, not >= 1: a "
                "process in the sandbox could attach to the container's init or to the harness and choose "
                "the recorded outcome. Set it with `sudo sysctl kernel.yama.ptrace_scope=1`, or pass "
                "--allow-ptrace-scope-0 for an attempt that is recorded as not publishable"
            )
        self.dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        (self.dir / "gateway").mkdir(mode=0o700)
        (self.dir / "export").mkdir(mode=0o755)
        self.log(f"attempt {c.attempt_id} harness={c.harness} image={c.image}")
        self.ptrace_scope = (
            scope if scope is not None else receipt.not_observed("kernel.yama.ptrace_scope unreadable")
        )
        self.check("host_ptrace_scope_restricted", restricted, f"kernel.yama.ptrace_scope={scope}")
        try:
            self.host = self.docker.info()
        except DockerError as error:
            raise PreflightError(f"docker unavailable: {error}") from None
        try:
            self.image = self.docker.image_inspect(c.image)
        except DockerError:
            raise PreflightError(f"agent image not present: {c.image}") from None
        if self.image["labels"].get("org.conveyorbench.image") != "agent":
            raise PreflightError("image is not a ConveyorBench agent image (label missing)")
        config_bytes = Path(c.gateway_config).read_bytes()
        try:
            raw = tomllib.loads(config_bytes.decode("utf-8"))
            upstream = raw["upstreams"][c.upstream]
            self.api_style = upstream["api_style"]
            self.endpoint = upstream["base_url"].rstrip("/")
            provider = upstream.get("provider")
            self.provider_name = (
                provider
                if isinstance(provider, str) and provider
                else receipt.not_observed("provider not named in the gateway config")
            )
            models = upstream["models"]
            priced = "pricing" in upstream and not upstream.get("self_hosted")
            key_env = upstream.get("key_env", "")
            settings = raw.get("gateway", {})
            log_limits = {
                name: settings.get(name, getattr(GatewayDefaults({}), name))
                for name in ("max_log_bytes", "denial_log_burst", "denial_log_interval")
            }
        except (KeyError, ValueError, TypeError, AttributeError):
            raise PreflightError("gateway config lacks the named upstream") from None
        if any(type(value) is not int or value <= 0 for value in log_limits.values()):
            raise PreflightError("gateway log limits must be positive integers")
        # The request log must hold every row the attempt can write under its rate limit, or a
        # flood of permitted requests could push rows out of the one backup the log keeps.
        worst = gateway_telemetry.request_log_worst_case_bytes(
            rate,
            c.wall_clock_s + c.grace_s,
            denial_burst=log_limits["denial_log_burst"],
            denial_interval=log_limits["denial_log_interval"],
        )
        kept = gateway_telemetry.request_log_kept_bytes(log_limits["max_log_bytes"])
        if worst > kept:
            raise PreflightError(
                f"request log too small for this attempt: up to {worst} bytes of rows at "
                f"{rate['requests_per_minute']} requests/minute over {c.wall_clock_s + c.grace_s} s, "
                f"{kept} bytes kept; raise [gateway] max_log_bytes or lower the rate"
            )
        if c.model_requested not in models:
            raise PreflightError("model is not in the upstream's model map")
        environ = os.environ if c.environ is None else c.environ
        if key_env and key_env not in environ:
            raise PreflightError(
                f"credential environment variable {key_env} is not set (names only are logged)"
            )
        if priced and c.spend_cap_micro_usd is None:
            raise PreflightError("a priced upstream needs an explicit spend_cap_micro_usd")
        if type(c.spend_cap_micro_usd) is not int or c.spend_cap_micro_usd <= 0:
            # The gateway's budget gate refuses at spent >= cap, so a zero cap refuses everything.
            raise PreflightError(
                "spend_cap_micro_usd must be a positive integer: a zero cap makes the gateway deny "
                "every request (an unpriced upstream needs a positive placeholder cap)"
            )
        self.spend_cap = c.spend_cap_micro_usd
        self.gateway_config_sha256 = _sha(config_bytes)
        running = [name for name, status in self.docker.running_attempts() if status.startswith("Up")]
        if running:
            raise PreflightError(f"another attempt container is running: {len(running)}")
        self.docker.reap_stale()
        free = shutil.disk_usage(self.dir).free
        if free < 10 * GIB:
            raise PreflightError("less than 10 GiB free disk")
        # Run from a git checkout? Record the runner's own commit when observable.
        self.runner_commit = receipt.not_observed("not a git checkout")
        self.runner_dirty = receipt.not_observed("not a git checkout")
        try:
            root = Path(__file__).resolve().parents[4]
            head = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
                check=False,
            )
            if head.returncode == 0 and receipt.HEX40.fullmatch(head.stdout.strip()):
                self.runner_commit = head.stdout.strip()
                status = subprocess.run(
                    ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
                self.runner_dirty = (
                    bool(status.stdout.strip())
                    if status.returncode == 0
                    else receipt.not_observed("git status failed")
                )
        except (OSError, subprocess.SubprocessError):
            pass
        self.budget_minutes = c.wall_clock_s // 60
        self.prompt = taskpack.opening_prompt(self.budget_minutes)

    # --- gateway ---------------------------------------------------------------------------

    def start_gateway(self):
        c = self.config
        runtime = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        self.socket_dir = Path(tempfile.mkdtemp(prefix="cb-gw-", dir=runtime))
        os.chmod(self.socket_dir, 0o700)
        self.gateway = GatewayProcess(
            config_path=c.gateway_config,
            tokens_path=self.dir / "gateway" / "tokens.json",
            log_dir=self.dir / "gateway" / "logs",
            socket_path=self.socket_dir / "gw.sock",
            log_file=self.dir / "gateway" / "gateway.log",
            python=c.python,
            environ=c.environ,
            drain_timeout=min(30, c.grace_s),
        )
        try:
            self.gateway.start()
        except GatewayFailed as error:
            raise PreflightError(f"gateway failed to start: {error}") from None
        self.log("gateway ready on unix socket")

    def mint_token(self):
        """Mint the attempt's token through the shared ledger, immediately before the harness.

        The expiry is a backstop behind the host cutoff (which revokes the token). It is counted
        from here, not from gateway start, so the time the verification containers took can
        never bring it forward of the wall-clock budget.
        """
        c = self.config
        self.token_expires_at = int(time.time()) + c.wall_clock_s + c.grace_s + 60
        token, self.token_digest = self.gateway.mint(
            c.attempt_id,
            c.upstream,
            [c.model_requested],
            self.spend_cap,
            self.token_expires_at,
            c.rate,
            c.max_output_tokens,
            c.request_settings,
            c.harness if isinstance(c.declared.get("plan_sha256"), str) else None,
        )
        return token

    # --- container -------------------------------------------------------------------------

    def sandbox_argv(self):
        c = self.config
        tmpfs = []
        for mount, size in sorted(c.tmpfs_bytes.items()):
            tmpfs += ["--tmpfs", f"{mount}:rw,size={size},uid=1000,gid=1000,mode=0755"]
        return [
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(c.pids_limit),
            "--cpus",
            f"{c.cpus_milli / 1000:g}",
            "--memory",
            str(c.memory_bytes),
            "--memory-swap",
            str(c.memory_bytes),
            "--user",
            "1000:1000",
            "--log-driver",
            "json-file",
            "--log-opt",
            "max-size=1m",
            "--log-opt",
            "max-file=1",
            *tmpfs,
            "--env",
            "HOME=/home/agent",
            "--env",
            f"CB_BUDGET_MINUTES={self.budget_minutes}",
            "--env",
            "CB_RELAY_PORT=8080",
            self.image["id"],
            *INIT_COMMAND,
        ]

    def start_container(self):
        c = self.config
        self.container = f"cb-attempt-{c.attempt_id}-{os.urandom(4).hex()}"
        argv = [
            "run",
            "-d",
            "--name",
            self.container,
            "--label",
            f"{CONTAINER_LABEL}=1",
            "--label",
            f"{OWNER_LABEL}={owner_identity()}",
            "--label",
            f"org.conveyorbench.attempt_id={c.attempt_id}",
            "-v",
            f"{self.socket_dir}:/run/cb:ro",
            *self.sandbox_argv(),
        ]
        code, _, err = self.docker.run(*argv, timeout=120)
        if code:
            self.infra.append("docker_failure")
            raise PreflightError(f"docker run failed: {err[:300].decode(errors='replace')}")
        self.timing["container_start_utc_ms"] = _now_ms()
        deadline = time.monotonic() + 120
        ready = None
        while time.monotonic() < deadline:
            logs = self.docker.logs(self.container, 65536).decode(errors="replace")
            for line in logs.splitlines():
                if line.startswith("cb-attempt-init: ready "):
                    ready = dict(part.split("=", 1) for part in line.split()[2:] if "=" in part)
            state = self.docker.inspect_state(self.container)
            if ready or state is None or state["status"] != "running":
                break
            time.sleep(0.25)
        if not ready:
            self.infra.append("docker_failure")
            raise PreflightError("container init did not report readiness")
        self.pack_in_container = ready
        self.log(f"container ready pack={ready.get('sha')}")
        if not self.verify_sandbox():
            # Nothing of the agent has run yet: refuse rather than run it in another sandbox.
            self.infra.append("docker_failure")
            raise PreflightError("the running container differs from the requested sandbox")
        # Take the handle on the container root now, while nothing but the image's own init has
        # run. Opening /proc/<pid>/root needs ptrace-level access to init; a process of the same
        # uid can withdraw that later (PR_SET_DUMPABLE), but a held directory handle needs no
        # further permission, so the export never depends on init's state at the cutoff.
        state = self.docker.inspect_state(self.container)
        try:
            if state is None or state["status"] != "running" or state["pid"] <= 1:
                raise OSError("container init is not running")
            self.root_fd = export.open_container_root(state["pid"])
        except OSError as error:
            self.check("proc_root_readable", False, type(error).__name__)
            self.infra.append("docker_failure")
            raise PreflightError("container root is not readable before the harness starts") from None
        self.init_pid = state["pid"]
        self.check("proc_root_readable", True)

    def expected_sandbox(self):
        """What `docker inspect` must report for the container that sandbox_argv() asked for."""
        c = self.config
        return {
            "image": self.image["id"],
            "network_mode": "none",
            "readonly_rootfs": True,
            "privileged": False,
            "cap_drop": ["ALL"],
            "cap_add": [],
            "security_opt": ["no-new-privileges"],
            "tmpfs": {
                mount: f"rw,size={size},uid=1000,gid=1000,mode=0755" for mount, size in c.tmpfs_bytes.items()
            },
            "mounts": [("bind", str(self.socket_dir), "/run/cb", False)],
            "user": "1000:1000",
        }

    def verify_sandbox(self):
        """Compare the daemon's record of the running container with the expected sandbox.

        One integrity check per property, each able to fail. Returns False when any differs or
        the daemon could not be asked; the caller then never starts the harness.
        """
        expected = self.expected_sandbox()
        observed = self.docker.inspect_sandbox(self.container)
        names = {
            "network_none": ("network_mode",),
            "sandbox_read_only_root": ("readonly_rootfs",),
            "sandbox_capabilities_dropped": ("cap_drop", "cap_add", "privileged"),
            "sandbox_security_options": ("security_opt",),
            "sandbox_mounts": ("mounts", "tmpfs"),
            "sandbox_user": ("user",),
            "sandbox_image": ("image",),
        }
        ok = True
        for name, keys in names.items():
            if observed is None:
                same, detail = False, "docker inspect unreadable"
            else:
                differing = [key for key in keys if observed[key] != expected[key]]
                same = not differing
                # Mount sources are host paths and stay out of the log; the rest is shown.
                detail = "; ".join(
                    key if key == "mounts" else f"{key}={observed[key]!r}" for key in differing
                )
            self.check(name, same, detail)
            ok = ok and same
        return ok

    def verify_task_pack(self):
        """Recompute the template hash from the image in a throwaway container and compare labels."""
        label = self.image["labels"].get("org.conveyorbench.task_pack_sha256", "")
        code, out, _ = self.docker.run(
            "run",
            "--rm",
            *CHECK_HARDENING,
            self.image["id"],
            "python3",
            "-P",
            "-s",
            "/opt/cb/bin/cb_taskpack.py",
            "hash",
            "/opt/cb/work-template",
            timeout=300,
        )
        fields = out.decode(errors="replace").split()
        template_sha = fields[0] if code == 0 and fields and receipt.HEX64.fullmatch(fields[0]) else ""
        self.check(
            "task_pack_label_matches_recompute",
            bool(template_sha) and template_sha == label,
            f"label={label[:12]} recomputed={template_sha[:12]}",
        )
        substituted = self.docker.run(
            "run",
            "--rm",
            *CHECK_HARDENING,
            self.image["id"],
            "python3",
            "-P",
            "-s",
            "/opt/cb/bin/cb_taskpack.py",
            "hash",
            "/opt/cb/work-template",
            "--budget-minutes",
            str(self.budget_minutes),
            timeout=300,
        )
        parts = substituted[1].decode(errors="replace").split()
        pack_sha = parts[0] if substituted[0] == 0 and len(parts) == 3 else ""
        self.check(
            "task_pack_in_container_matches",
            bool(pack_sha) and pack_sha == self.pack_in_container.get("sha"),
            f"expected={pack_sha[:12]} container={self.pack_in_container.get('sha', '')[:12]}",
        )
        canary = self.docker.run(
            "run",
            "--rm",
            *CHECK_HARDENING,
            self.image["id"],
            "/bin/cat",
            "/opt/cb/work-template/CANARY",
            "/opt/cb/work-template/scenarios/dev/MANIFEST.sha256",
            timeout=120,
        )
        text = canary[1]
        canary_line = text.split(b"\n", 1)[0] + b"\n"
        manifest = text[len(canary_line) :]
        return {
            "sha256": pack_sha or "0" * 64,
            "template_sha256": template_sha or "0" * 64,
            "files": int(parts[1]) if pack_sha else 1,
            "bytes": int(parts[2]) if pack_sha else 1,
            "dev_set_manifest_sha256": _sha(manifest),
            "canary_sha256": _sha(canary_line),
            "verified_in_image": bool(template_sha)
            and template_sha == label
            and pack_sha == self.pack_in_container.get("sha"),
        }

    def harness_identity(self, launch):
        version = receipt.not_observed("no version command")
        binary = receipt.not_observed("no binary path")
        if launch.version_command:
            code, out, _ = self.docker.run(
                "run", "--rm", *CHECK_HARDENING, self.image["id"], *launch.version_command, timeout=120
            )
            text = "".join(ch for ch in out.decode(errors="replace") if 32 <= ord(ch) < 127).strip()[:256]
            version = text if code == 0 and text else receipt.not_observed(f"version command exited {code}")
        if launch.binary_path:
            code, out, _ = self.docker.run(
                "run",
                "--rm",
                *CHECK_HARDENING,
                self.image["id"],
                "/usr/bin/sha256sum",
                launch.binary_path,
                timeout=300,
            )
            digest = out.decode(errors="replace").split()[:1]
            binary = (
                digest[0]
                if code == 0 and digest and receipt.HEX64.fullmatch(digest[0])
                else receipt.not_observed("binary not found")
            )
        return version, binary

    # --- harness ---------------------------------------------------------------------------

    def start_harness(self, launch, token):
        env = {name: value.replace("{TOKEN}", token) for name, value in launch.env.items()}
        self.env_names = sorted(env)
        nonsecret = {k: v for k, v in env.items() if k not in launch.secret_names}
        self.env_nonsecret_sha256 = _sha(receipt.canonical_json(nonsecret))
        self.env_file = self.dir / "harness.env"
        fd = os.open(self.env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for name in sorted(env):
                handle.write(f"{name}={env[name]}\n")
        stdout_r, stdout_w = os.pipe()
        stderr_r, stderr_w = os.pipe()
        process = self.docker.exec_popen(
            self.container,
            launch.command_line,
            user="1000:1000",
            workdir="/work",
            env_file=self.env_file,
            stdout=stdout_w,
            stderr=stderr_w,
        )
        os.close(stdout_w)
        os.close(stderr_w)
        self.timing["agent_start_utc_ms"] = _now_ms()
        self.sinks = [
            _BoundedSink(os.fdopen(stdout_r, "rb"), self.dir / "trajectory.jsonl", self.config.log_max_bytes),
            _BoundedSink(
                os.fdopen(stderr_r, "rb"), self.dir / "harness-stderr.log", self.config.log_max_bytes
            ),
        ]
        for sink in self.sinks:
            sink.start()
        self.log("harness started")
        return process

    def watch(self, process):
        """Return (harness_exit_code or None, cutoff_reached)."""
        c = self.config
        deadline = time.monotonic() + c.wall_clock_s
        while True:
            code = process.poll()
            if code is not None:
                self.log(f"harness exited {code}")
                return code, False
            if time.monotonic() >= deadline:
                code = process.poll()  # an exit between the poll above and this check is still an exit
                if code is not None:
                    self.log(f"harness exited {code}")
                    return code, False
                self.log("wall clock budget reached")
                return None, True
            if not self.gateway.alive():
                self.infra.append("gateway_died")
                self.log("gateway process died")
                return None, True
            state = self.docker.inspect_state(self.container)
            if state is None or state["status"] != "running":
                self.log("container is no longer running")
                return process.wait(timeout=30) if state else None, False
            time.sleep(c.poll_s)

    def freeze(self, process):
        """Revoke the token and freeze the whole container (cgroup freezer) under host control.

        Nothing inside the container runs again until cleanup. Returns the frozen state, or None
        when the container exited on its own (including between the inspection and the pause:
        PID 1 runs as the agent's uid and may be terminated by it; that is the agent's ending,
        recorded through the container exit code and OOM flag). Only a container that is still
        running and cannot be paused is a Docker failure (INFRA).
        """
        c = self.config
        self.timing["cutoff_utc_ms"] = _now_ms()
        self.revoked_utc_ms = _now_ms() if self.gateway.revoke(c.attempt_id) else None
        self.check("token_revoked", self.revoked_utc_ms is not None)
        try:
            state = self.docker.inspect_state(self.container)
            frozen = None
            for _ in range(2):
                if state is None:
                    # Unknown daemon state is not a proven exit: never the agent's ending.
                    self.log("container state unobservable before the freeze")
                    self.infra.append("docker_failure")
                    return None
                if state["status"] not in ("running", "paused"):
                    self.log("container exited before the freeze; the agent's own ending")
                    return None
                paused = state["paused"] or self.docker.pause(self.container)
                # Always re-inspect: a failed pause usually means the container just exited.
                state = self.docker.inspect_state(self.container)
                if paused and state and state["paused"] and state["pid"] > 1:
                    frozen = state
                    break
            if frozen is None and state is None:
                self.log("container state unobservable while being frozen")
                self.infra.append("docker_failure")
                return None
            if frozen is None and state["status"] not in ("running", "paused"):
                self.log("container exited while being frozen; the agent's own ending")
                return None
            self.check("container_paused_for_export", frozen is not None)
            if frozen is None:
                self.infra.append("docker_failure")
            return frozen
        finally:
            # The docker exec client has nothing left to do: the harness is frozen or gone.
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

    # --- export ----------------------------------------------------------------------------

    def export(self, frozen):
        """Read the frozen container's tmpfs from the host through /proc/<init>/root.

        The walk starts from the handle taken in start_container(), before the harness ran. No
        process inside the container runs (cgroup freezer), no host execution touches the
        tree, every path component is opened with O_NOFOLLOW, only regular files are read, and
        the container is verified still paused afterwards. Whatever the agent can make
        unreadable is an export rejection (its own outcome), never an infrastructure failure.
        """
        c = self.config
        result = {
            "present": False,
            "sha256": None,
            "files": 0,
            "bytes": 0,
            "rejection": None,
            "export_tar_sha256": None,
        }
        diff, truncated = self.docker.diff(self.container, c.log_max_bytes)
        if diff is not None:
            (self.dir / "diff.txt").write_bytes(diff)
            self.artifact("diff", self.dir / "diff.txt", truncated)
        root = self.root_fd
        if root is not None:
            # Same init process as when the handle was taken, or the handle shows another tree.
            self.check("init_pid_unchanged", frozen["pid"] == self.init_pid)
        else:
            # No handle was taken at container start (export driven on its own). Whether
            # /proc/<pid>/root opens now depends on init's dumpable flag, which any process of
            # the agent's uid may have cleared: a refusal here is the agent's doing.
            try:
                root = export.open_container_root(frozen["pid"])
            except PermissionError:
                self.log("export rejected: container root unreadable")
                result["rejection"] = "unreadable"
                return result
            except OSError as error:
                self.check("proc_root_readable", False, type(error).__name__)
                self.infra.append("docker_failure")
                return result
            self.check("proc_root_readable", True)
        try:
            try:
                devlog = export.read_file_at(root, ("work", ".cb", "devlog.jsonl"), c.log_max_bytes)
            except export.ExportRejected as error:
                self.log(f"devlog not exported: {error.reason}")
                devlog = None
            except OSError as error:
                # The devlog is the agent's own file in its own tmpfs: any read failure there is
                # bounded and non-fatal, never an infrastructure retry. Host write errors stay raw.
                self.log(f"devlog not exported: {type(error).__name__}")
                devlog = None
            if devlog is not None:
                (self.dir / "devlog.jsonl").write_bytes(devlog)
                self.artifact("devlog", self.dir / "devlog.jsonl")
            try:
                snapshot = export.snapshot_submission(
                    root, max_total=min(export.MAX_TOTAL_BYTES, c.export_max_bytes)
                )
            except export.ExportRejected as error:
                result["present"] = True
                result["rejection"] = error.reason
                self.log(f"export rejected: {error.reason}")
                return result
            except OSError as error:
                result["present"] = True
                result["rejection"] = "read_failed"
                self.log(f"export read failed: {type(error).__name__}")
                return result
        finally:
            os.close(root)
            self.root_fd = None
            state = self.docker.inspect_state(self.container)
            self.check(
                "container_paused_throughout_export",
                bool(state and state["paused"] and state["pid"] == frozen["pid"]),
            )
        if snapshot is None:
            self.log("no /work/submission at export")
            return result
        files, listing = snapshot
        result["present"] = True
        self.check("export_within_bound", True, f"{len(listing)} entries")
        canonical = export.canonical_tar(files)
        (self.dir / "submission.tar").write_bytes(canonical)
        self.artifact("submission_tar", self.dir / "submission.tar")
        export.write_submission_dir(files, self.dir / "export" / "submission")
        result.update(sha256=_sha(canonical), files=len(files), bytes=sum(len(b) for _, b in files))
        return result

    def cb_check(self):
        submission = self.dir / "export" / "submission"
        if not submission.is_dir():
            return {"ran": False, "exit_code": None, "output_sha256": None}
        # The checker runs the submission's own code: a named, labelled container that the
        # runner removes itself (never --rm, so a killed client cannot leave it unaccounted),
        # with host-side capture bounded while it runs. A hang or flood is the submission's.
        name = f"cb-check-{self.config.attempt_id}-{os.urandom(4).hex()}"
        self.checker = name
        try:
            code, out, err, timed_out, truncated = self.docker.run_bounded(
                "run",
                "--name",
                name,
                "--label",
                f"{CONTAINER_LABEL}=1",
                "--label",
                f"{OWNER_LABEL}={owner_identity()}",
                *CHECK_HARDENING,
                "-v",
                f"{submission}:/submission:ro",
                self.image["id"],
                "cb",
                "check",
                "/submission",
                timeout=600,
                max_bytes=MIB,
            )
        finally:
            removed = self.docker.remove(name)
            if removed:
                self.checker = None  # otherwise cleanup retries the removal
        self.check("checker_container_removed", removed)
        output = (out + err)[:MIB]
        (self.dir / "cb-check.log").write_bytes(output)
        # Integrity checks describe the trusted boundary only. A submission whose check hangs or
        # floods is agent performance: it is recorded in the outcome (exit_code null) and the log.
        if timed_out:
            self.log("cb check timed out: the submission's check did not finish (exit recorded as null)")
            code = None
        elif truncated:
            self.log("cb check output truncated at the host bound")
        self.log(f"cb check exit {code}")
        return {"ran": True, "exit_code": code, "output_sha256": _sha(output)}

    # --- close -----------------------------------------------------------------------------

    def close_gateway(self, attempt_end_ms):
        """Stop the gateway and read its telemetry. Returns (receipt gateway block, whether the
        spend cap was reached)."""
        code = self.gateway.stop()
        self.check("gateway_exited_clean", code == 0, f"exit {code}")
        drained = self.gateway.drained()
        self.check("gateway_drained", drained is not None, f"{drained}")
        if drained and drained["forced"]:
            # A worker that did not unwind after its sockets were shut is a gateway anomaly: its
            # row exists (conservative), but the host's own component misbehaved.
            self.infra.append("gateway_unsettled")
        logs = self.dir / "gateway" / "logs"
        requests_log = logs / "requests.jsonl"
        audit_log = logs / "audit.jsonl"
        ledger = self.dir / "gateway" / "tokens.json"
        summary = None
        if requests_log.exists():
            try:
                summary = gateway_telemetry.summarize(
                    str(requests_log),
                    attempt_ends={self.config.attempt_id: attempt_end_ms},
                    ledger=str(ledger),
                ).get(self.config.attempt_id)
            except (OSError, ValueError, KeyError) as error:
                self.log(f"summarize failed: {type(error).__name__}")
                self.infra.append("telemetry_unreadable")
        spent = self.gateway.spent(self.config.attempt_id)
        metered_spent = self.gateway.metered_spent(self.config.attempt_id)
        self.artifact("requests_log", requests_log)
        # The rotated half of the request log and the pending suppressed-denial snapshot are
        # telemetry the summary was computed from: hashed like the live file.
        self.artifact("requests_log_backup", logs / "requests.jsonl.1")
        self.artifact("requests_suppressed", logs / "requests-suppressed.jsonl")
        self.artifact("audit_log", audit_log)
        self.artifact("ledger", ledger)
        models = []
        cancelled_ids = set()  # this attempt's own terminal gateway_shutdown rows, by request id
        sampled = {"temperature_milli": set(), "top_p_milli": set()}

        def lines():
            # The backup holds the older rows after one rotation; they count like the rest.
            for source in (logs / "requests.jsonl.1", requests_log):
                if source.exists():
                    with source.open("rb") as handle:
                        yield from handle

        for line in lines():
            if not line.startswith(b"{"):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("attempt") != self.config.attempt_id:
                continue
            if isinstance(row.get("model_upstream"), str) and row["model_upstream"] not in models:
                models.append(row["model_upstream"][:128])
            if row.get("event") != "request_start" and row.get("denied_reason") == "gateway_shutdown":
                cancelled_ids.add(str(row.get("request_id") or id(row)))
            provenance = row.get("provenance")
            if (
                type(row.get("request_start_utc_ms")) is int
                and isinstance(provenance, dict)
                and isinstance(provenance.get("settings"), dict)
            ):
                for name, seen in sampled.items():
                    value = provenance["settings"].get(name)
                    if value == "unrequested" or (type(value) is int and value >= 0):
                        seen.add(value)
        # The durable safety debit remains pessimistic for uncertain provider failures, but only
        # metered usage can turn a later harness failure into a scored budget ending. Otherwise an
        # agent could deliberately force an unparseable/timeout response whose reservation settles
        # at its upper bound, then hide a crash behind BUDGET_EXHAUSTED.
        spend_cap_reached = metered_spent >= self.spend_cap
        self.log(f"gateway spend: safety={spent} metered={metered_spent} micro-USD")
        if summary is not None:
            self.check(
                "ledger_matches_summary",
                summary.get("cost_mismatch") is not True,
                f"ledger={spent} logged={summary.get('cost_micro_usd')}",
            )
            if summary.get("rows_incomplete"):
                # One rotation is not loss (both files are read and hashed) and preflight sized
                # the log for the attempt's rate limit, so an incomplete row now means telemetry
                # was genuinely lost (crash, kill, disk), not that the agent sent many requests.
                self.infra.append("rows_incomplete")
        self.observed_settings = {}
        for name, values in sampled.items():
            if not values:
                self.observed_settings[name] = receipt.not_observed(
                    "no validated request reached the gateway"
                )
            elif len(values) == 1:
                self.observed_settings[name] = next(iter(values))
            else:
                self.observed_settings[name] = receipt.not_observed("varies across requests")
        throttle = summary["throttle_ms"] if summary else 0
        if type(throttle) is not int or throttle < 0:
            throttle = 0
            self.infra.append("telemetry_unreadable")
        return {
            "config_sha256": self.gateway_config_sha256,
            "provider_name": self.provider_name,
            "endpoint": self.endpoint,
            "listen": "unix",
            "token_digest": self.token_digest,
            "token_expires_at": self.token_expires_at,
            "revoked_utc_ms": self.revoked_utc_ms,
            "ledger_sha256": receipt.file_sha256(ledger),
            "ledger_spend_micro_usd": spent,
            "requests_log_sha256": receipt.file_sha256(requests_log) if requests_log.exists() else None,
            "audit_log_sha256": receipt.file_sha256(audit_log) if audit_log.exists() else None,
            "attempt_end_utc_ms": attempt_end_ms,
            # Only this attempt's attributed requests that the drain cancelled, from the hashed log;
            # the drain's own connection count (idle or unauthenticated sockets included) is a
            # diagnostic in the gateway_drained check, never evidence about the attempt.
            "cancelled_at_shutdown": len(cancelled_ids),
            "summary": summary,
            "summary_sha256": _sha(receipt.canonical_json(summary)) if summary is not None else None,
            "throttle_ms": throttle,
            "throttle_fraction_permille": throttle * 1000 // (self.config.wall_clock_s * 1000),
            "model_upstream_reported": sorted(models)[:64],
        }, spend_cap_reached

    def cleanup(self):
        if self.root_fd is not None:  # no export happened: release the container's root first
            os.close(self.root_fd)
            self.root_fd = None
        if self.gateway is not None and self.gateway.alive():
            self.gateway.stop()
        if getattr(self, "checker", None) and self.docker.remove(self.checker):
            self.checker = None
        if self.container is not None:
            state = self.docker.inspect_state(self.container)
            if state and state["paused"]:
                self.docker.unpause(self.container)
            removed = self.docker.remove(self.container)
            self.check("container_removed", removed)
            self.container = None
        if self.env_file is not None and self.env_file.exists():
            self.env_file.unlink()
        if self.socket_dir is not None:
            shutil.rmtree(self.socket_dir, ignore_errors=True)
            self.socket_dir = None

    # --- the attempt -----------------------------------------------------------------------

    def run(self):
        c = self.config
        self.timing["created_utc_ms"] = _now_ms()
        self.revoked_utc_ms = None
        harness_exit = None
        cutoff_reached = False
        oom = False
        container_exit = None
        submission = {
            "present": False,
            "sha256": None,
            "files": 0,
            "bytes": 0,
            "rejection": None,
            "export_tar_sha256": None,
        }
        check = {"ran": False, "exit_code": None, "output_sha256": None}
        try:
            self.preflight()
            launch = adapters.launch_for(
                c.harness, c.model_requested, self.api_style, self.prompt, c.harness_options
            )
            self.start_gateway()
            self.start_container()
            pack = self.verify_task_pack()
            harness_version, harness_binary = self.harness_identity(launch)
            token = self.mint_token()
            process = self.start_harness(launch, token)
            del token
            harness_exit, cutoff_reached = self.watch(process)
            frozen = self.freeze(process)
            self.timing["agent_end_utc_ms"] = _now_ms()
            for sink in self.sinks:
                sink.join(timeout=30)
            self.artifact("trajectory", self.dir / "trajectory.jsonl", self.sinks[0].truncated)
            self.artifact("harness_stderr", self.dir / "harness-stderr.log", self.sinks[1].truncated)
            state = self.docker.inspect_state(self.container) or {}
            oom = bool(state.get("oom_killed"))
            container_exit = state.get("exit_code") if state.get("status") == "exited" else None
            if frozen is not None:
                submission = self.export(frozen)
            self.timing["export_done_utc_ms"] = _now_ms()
            check = self.cb_check()
            gateway, spend_cap_reached = self.close_gateway(self.timing["agent_end_utc_ms"])
        finally:
            self.cleanup()
        self.artifact("runner_log", self.dir / "runner.log")
        facts = outcome.Facts(
            harness_exit_code=harness_exit,
            cutoff_reached=cutoff_reached,
            killed_by_runner=cutoff_reached,
            oom_killed=oom,
            submission_present=submission["present"],
            export_rejection=submission["rejection"],
            cb_check_exit=check["exit_code"],
            spend_cap_denied=bool(spend_cap_reached),
            throttle_ms=gateway["throttle_ms"],
            wall_clock_s=c.wall_clock_s,
            infra_signals=tuple(dict.fromkeys(self.infra)),
        )
        klass, reason, signals = outcome.classify(facts)
        config = {
            "harness": c.harness,
            "command_line": list(launch.command_line),
            "model_requested": c.model_requested,
            "upstream": c.upstream,
            "api_style": self.api_style,
            "wall_clock_s": c.wall_clock_s,
            "grace_s": c.grace_s,
            "budget_minutes": self.budget_minutes,
            "spend_cap_micro_usd": self.spend_cap,
            "max_output_tokens": c.max_output_tokens,
            "max_steps": None,
            "rate": dict(c.rate),
            "cpus_milli": c.cpus_milli,
            "memory_bytes": c.memory_bytes,
            "pids_limit": c.pids_limit,
            "tmpfs_bytes": dict(c.tmpfs_bytes),
            "disk_bytes": sum(c.tmpfs_bytes.values()),
            "export_max_bytes": c.export_max_bytes,
            "log_max_bytes": c.log_max_bytes,
            "network": {
                "mode": "none",
                "egress": "gateway",
                "gateway_transport": "unix-socket",
                "relay": "127.0.0.1:8080",
            },
            "web_tools": {"disabled_by_flag": launch.web_tools_disabled_by_flag, "gateway_rejects": True},
            "sandbox_argv": self.sandbox_argv(),
            "settings": {
                **self.observed_settings,
                "context_window_tokens": receipt.not_observed("not reported by the gateway or the harness"),
                "compaction": receipt.not_observed("harness-internal; not observable from the host"),
            },
        }
        config["network_policy_sha256"] = _sha(
            receipt.canonical_json({"network": config["network"], "sandbox_argv": config["sandbox_argv"]})
        )
        # The harness configuration actually executed, prompt and model selector normalised.
        harness_config = adapters.harness_config_identity(launch)
        cpu_model = receipt.not_observed("cpuinfo unreadable")
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()[:256]
                    break
        except OSError:
            pass
        document = {
            "receipt_version": receipt.RECEIPT_VERSION,
            "attempt_id": c.attempt_id,
            "declared": dict(c.declared),
            "runner": {
                "package": "cb_harness.attempt",
                "repo_commit": self.runner_commit,
                "worktree_dirty": self.runner_dirty,
            },
            "config": config,
            "config_sha256": _sha(receipt.canonical_json(config)),
            "env": {
                "names": self.env_names,
                "secret_names": sorted(launch.secret_names),
                "nonsecret_sha256": self.env_nonsecret_sha256,
            },
            "image": {
                **self.image,
                "harness_version": harness_version,
                "harness_binary_sha256": harness_binary,
                "harness_config_sha256": _sha(receipt.canonical_json(harness_config)),
            },
            "task_pack": pack,
            "prompt": {
                "text": self.prompt,
                "sha256": _sha(self.prompt.encode("utf-8")),
                "instruction_files": {},
            },
            "gateway": gateway,
            "timing": {**self.timing, "receipt_utc_ms": _now_ms()},
            "outcome": {
                "class": klass,
                "reason": reason,
                "harness_exit_code": harness_exit,
                "container_exit_code": container_exit,
                "oom_killed": oom,
                "killed_by_runner": cutoff_reached,
                "cutoff_reached": cutoff_reached,
                "infra_signals": signals,
                "cb_check": check,
            },
            "submission": submission,
            "artifacts": self.artifacts,
            "host": {**self.host, "cpu_model": cpu_model, "ptrace_scope": self.ptrace_scope},
            "integrity": {"all_ok": all(item["ok"] for item in self.checks), "checks": self.checks},
        }
        # runner.log is already hashed in `artifacts`: nothing may be appended to it from here on.
        digest = receipt.write_receipt(self.dir / receipt.RECEIPT_NAME, document)
        (self.dir / "receipt.sha256").write_text(f"{digest}  {receipt.RECEIPT_NAME}\n", encoding="utf-8")
        return document


def run_attempt(config, attempt_dir):
    return AttemptRunner(config, attempt_dir).run()
