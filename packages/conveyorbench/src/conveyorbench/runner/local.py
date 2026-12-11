"""Run one controller episode locally.

Local subprocess execution is not a sandbox: controllers run as the same user
and can access host files, undo chmod, and escape process groups. Namespace
probes and resource limits are best effort. Use only trusted code locally.
In-process mode provides no isolation or enforceable limits. Official evaluation
uses hardened containers; third-party submissions require gVisor or a microVM.
"""

from __future__ import annotations

import ctypes
import json
import os
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from conveyorbench.canon import MAX_SAFE_INT
from conveyorbench.rng import derive_controller_seed
from conveyorbench.sdk.submission import copy_submission, import_controller
from conveyorbench.sdk.submission import manifest as _manifest
from conveyorbench.sdk.types import Observation, StaticInfo

from .replay import ReplayWriteError

PROTOCOL = "cb-ctrl/0.1"
DEV_CONTROLLER_SECRET = b"conveyorbench-public-dev-controller-2026.1"
MAX_MESSAGE_BYTES = 1024 * 1024
MAX_TICK_ACTION_BYTES = 1024 * 1024
MAX_EPISODE_ACTION_BYTES = 64 * 1024 * 1024
MAX_EPISODE_ACTIONS = 250_000
MAX_REPLAY_BYTES = 128 * 1024 * 1024
MAX_LOG_BYTES = 1024 * 1024
LOG_TAIL_BYTES = 4096
MEMORY_HEADROOM_MB = 256
TMP_BYTES = 64 * 1024 * 1024
TMP_ISOLATION_WARNING = (
    "WARNING: /tmp isolation is not emulated; controller file size is capped at 64 MiB. "
    "Host /tmp is shared; cross-episode state and total disk usage are not isolated."
)


@dataclass(frozen=True, slots=True)
class EpisodeResult:
    status: str
    summary: dict
    replay_path: str | None
    timing_ms: list[int]
    log_tail: str
    error_code: str | None = None
    detail: str = ""
    log_bytes: dict[str, int] = field(default_factory=dict)
    log_dropped_bytes: dict[str, int] = field(default_factory=dict)
    network_namespace: bool = False
    tmp_isolation: bool = False

    @property
    def timing(self) -> list[int]:
        """Compatibility alias for the implementation-plan field name."""
        return self.timing_ms


class _ProtocolError(Exception):
    def __init__(self, detail: str, code: str = "P_BAD_MESSAGE"):
        super().__init__(detail)
        self.code = code


class _ControllerCrash(Exception):
    pass


class _ControllerTimeout(Exception):
    pass


def _protocol_int(text: str) -> int:
    value = int(text)
    if not -MAX_SAFE_INT <= value <= MAX_SAFE_INT:
        raise ValueError("protocol integer outside the schema's safe range")
    return value


class BoundedLog:
    """Keeps the last ``limit`` bytes written to it (controller logs are capped per episode)."""

    def __init__(self, limit: int = MAX_LOG_BYTES) -> None:
        self.limit = limit
        self.total = 0
        self._data = bytearray()

    def write(self, data: bytes) -> None:
        if not data:
            return
        self.total += len(data)
        self._data.extend(data[-self.limit :])
        del self._data[: -self.limit]

    @property
    def dropped_bytes(self) -> int:
        return self.total - len(self._data)

    def getvalue(self) -> bytes:
        return bytes(self._data)

    def tail(self, size: int = LOG_TAIL_BYTES) -> str:
        return self.getvalue()[-size:].decode("utf-8", errors="replace")


class ProtocolReader:
    """Reads newline-delimited protocol messages from ``fd`` under a deadline.

    ``process`` only needs a ``poll()`` method returning ``None`` while the
    controller is alive. ``log_fd`` (optional) is drained into ``log`` whenever
    it is readable, so a controller that floods its log can never block.
    """

    def __init__(
        self,
        fd: int,
        process,
        *,
        log_fd: int | None = None,
        log: BoundedLog | None = None,
        logs: dict[int, BoundedLog] | None = None,
    ) -> None:
        self.fd = fd
        self.process = process
        self.log = log if log is not None else BoundedLog()
        self.logs = dict(logs or {})
        if log_fd is not None:
            self.logs[log_fd] = self.log
        self.buffer = bytearray()
        self.last_message_bytes = 0
        self.error_code: str | None = None
        self.detail = ""
        for watched in self.logs:
            os.set_blocking(watched, False)

    @property
    def log_fd(self) -> int | None:
        return next(iter(self.logs), None)

    def _deadline_expired(self) -> None:
        if self.process.poll() is not None:
            raise _ControllerCrash("controller exited")
        raise _ControllerTimeout("controller deadline exceeded")

    def _drain_log(self, fd: int) -> None:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if chunk:
            self.logs[fd].write(chunk)
        else:
            os.close(fd)
            del self.logs[fd]

    def drain_log(self, deadline: float) -> None:
        """Drain logs until EOF or deadline, without waiting on descendants forever."""
        while self.logs:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            readable, _, _ = select.select(list(self.logs), [], [], remaining)
            if not readable:
                return
            for fd in readable:
                self._drain_log(fd)

    def read(self, deadline: float) -> dict:
        while True:
            if time.monotonic() >= deadline:
                self._deadline_expired()
            newline = self.buffer.find(b"\n")
            if newline >= 0:
                if newline > MAX_MESSAGE_BYTES:
                    raise _ProtocolError("protocol message exceeds 1 MiB", "P_MESSAGE_TOO_LARGE")
                self.last_message_bytes = newline + 1
                line = bytes(self.buffer[:newline])
                del self.buffer[: newline + 1]
                try:
                    value = json.loads(line.decode("utf-8"), parse_int=_protocol_int)
                except (UnicodeDecodeError, ValueError, RecursionError) as error:
                    raise _ProtocolError("invalid protocol JSON", "P_INVALID_JSON") from error
                if not isinstance(value, dict):
                    raise _ProtocolError("protocol message is not an object")
                return value

            if len(self.buffer) > MAX_MESSAGE_BYTES:
                raise _ProtocolError("protocol message exceeds 1 MiB without newline", "P_MESSAGE_TOO_LARGE")

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._deadline_expired()
            watched = [self.fd, *self.logs]
            # Descendants can keep inherited pipes open after the controller
            # exits. Poll the actual host as well as the pipe, without dropping
            # a complete final response that is already readable/buffered.
            readable, _, _ = select.select(watched, [], [], min(remaining, 0.05))
            if not readable:
                if self.process.poll() is not None:
                    raise _ControllerCrash("controller exited with protocol pipe still open")
                continue
            for fd in readable:
                if fd in self.logs:
                    self._drain_log(fd)
            if self.fd not in readable:
                if self.process.poll() is not None:
                    raise _ControllerCrash("controller exited with protocol pipe still open")
                continue
            chunk = os.read(self.fd, 65536)
            if not chunk:
                raise _ControllerCrash("controller protocol pipe closed")
            self.buffer.extend(chunk)


_ProtocolReader = ProtocolReader


def _default_loader(src):
    from conveyorbench.engine import load_scenario

    return load_scenario(src)


def _default_engine_factory():
    from conveyorbench.engine import Engine

    return Engine


def _make_replay_writer(path: str | None):
    if path is None:
        return None
    from .replay import ReplayWriter

    return ReplayWriter(path, retain=False)


def send_message(fd: int, value: dict, deadline: float, reader: ProtocolReader | None = None) -> None:
    """Nonblocking writes share the response deadline and keep draining logs."""
    data = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
    view = memoryview(data)
    os.set_blocking(fd, False)
    while view:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ControllerTimeout("controller did not read protocol before deadline")
        readable, writable, _ = select.select(
            list(reader.logs) if reader else [], [fd], [], min(remaining, 0.05)
        )
        if reader:
            for log_fd in readable:
                reader._drain_log(log_fd)
        if writable:
            try:
                written = os.write(fd, view[:65536])
            except BlockingIOError:
                continue
            except BrokenPipeError as error:
                raise _ControllerCrash("controller closed the protocol pipe") from error
            view = view[written:]
        elif reader is not None and reader.process.poll() is not None:
            raise _ControllerCrash("controller exited with protocol pipe still open")


_send = send_message


def drive_protocol(
    engine, reader: ProtocolReader, out_fd: int, *, deadline: float | None = None
) -> tuple[str, list[int]]:
    """Run the reset/step loop over any transport.

    Returns ``(status, timing_ms)``. The engine is NOT aborted here; the caller
    owns the engine and the controller process on every exit path. Timing is
    wall time per step, recorded outside the deterministic state.
    """
    static = engine.static_info()
    limits = static["limits"]
    timing: list[int] = []
    episode_deadline = time.monotonic() + limits["episode_ms"] / 1000
    if deadline is not None:
        episode_deadline = min(episode_deadline, deadline)
    phase = "T_RESET"
    action_bytes = 0
    action_count = 0
    try:
        # Establish the replay before processing any controller outcome.
        observation = _engine_io(engine.reset)
        reset_deadline = min(episode_deadline, time.monotonic() + limits["reset_ms"] / 1000)
        send_message(
            out_fd,
            {
                "type": "reset",
                "protocol": PROTOCOL,
                "task": "sorthub",
                "task_version": "0.1.0",
                "rules_version": "0.1.0",
                "static": static,
            },
            reset_deadline,
            reader,
        )
        _validate_ready(reader.read(reset_deadline))
        while observation is not None:
            if getattr(getattr(engine, "replay", None), "bytes_written", 0) >= MAX_REPLAY_BYTES:
                reader.error_code, reader.detail = "R_REPLAY_BYTES", "trusted replay-byte budget exceeded"
                return "RESOURCE_LIMIT", timing
            tick = observation["tick"]
            started_ns = time.monotonic_ns()
            phase = "T_STEP"
            step_deadline = min(episode_deadline, time.monotonic() + limits["step_ms"] / 1000)
            send_message(out_fd, {"type": "step", "tick": tick, "obs": observation}, step_deadline, reader)
            actions = _validate_actions(reader.read(step_deadline), tick)
            action_bytes += reader.last_message_bytes
            action_count += len(actions)
            if reader.last_message_bytes > MAX_TICK_ACTION_BYTES or action_bytes > MAX_EPISODE_ACTION_BYTES:
                reader.error_code, reader.detail = "R_ACTION_BYTES", "action-message byte budget exceeded"
                return "RESOURCE_LIMIT", timing
            if action_count > MAX_EPISODE_ACTIONS:
                reader.error_code, reader.detail = "R_ACTION_COUNT", "episode action-count budget exceeded"
                return "RESOURCE_LIMIT", timing
            timing.append((time.monotonic_ns() - started_ns) // 1_000_000)
            observation = _engine_io(engine.step, actions)
    except _ReplayFailure as error:
        reader.error_code, reader.detail = "I_REPLAY", str(error)
        return "EVAL_INFRA_ERROR", timing
    except _ProtocolError as error:
        reader.error_code, reader.detail = error.code, str(error)
        return "PROTOCOL_ERROR", timing
    except _ControllerTimeout as error:
        reader.error_code = "T_EPISODE" if time.monotonic() >= episode_deadline else phase
        reader.detail = str(error)
        return "CONTROLLER_TIMEOUT", timing
    except _ControllerCrash as error:
        reader.error_code, reader.detail = "P_EXITED", str(error)
        return "CONTROLLER_CRASH", timing
    except Exception as error:  # noqa: BLE001 - trusted engine bugs must never earn a controller retry
        reader.error_code, reader.detail = "E_EVALUATOR", str(error)
        return "PROTOCOL_ERROR", timing
    return "OK", timing


class _ReplayFailure(OSError):
    """Trusted engine I/O failed; never attribute this to the controller."""


def _engine_io(method, *args):
    try:
        return method(*args)
    except ReplayWriteError as error:
        raise _ReplayFailure(f"replay I/O failed: {error}") from error


def abort_engine(engine, status: str, error_code=None, detail=""):
    """Abort once; a broken replay must never receive another write attempt."""
    if error_code == "I_REPLAY":
        return "EVAL_INFRA_ERROR", error_code, detail
    try:
        _engine_io(engine.abort, status)
    except _ReplayFailure as error:
        return "EVAL_INFRA_ERROR", "I_REPLAY", str(error)
    except Exception as error:  # noqa: BLE001 - terminate an unexpected trusted failure
        return "PROTOCOL_ERROR", "E_EVALUATOR", str(error)
    return status, error_code, detail


def _child_setup(
    protocol_in: int, protocol_out: int, memory_mb: int, *, cap_file_size: bool = True
) -> Callable[[], None]:
    parent_pid = os.getpid()
    libc = ctypes.CDLL(None, use_errno=True)

    def setup() -> None:
        # Linux best effort: protect the host when the runner dies, too.
        try:
            libc.prctl(1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG
            if os.getppid() != parent_pid:
                os.kill(os.getpid(), signal.SIGKILL)
        except (AttributeError, OSError):
            pass
        pin, pout = os.dup(protocol_in), os.dup(protocol_out)
        os.dup2(pin, 3)
        os.dup2(pout, 4)
        os.close(pin)
        os.close(pout)
        for fd in (protocol_in, protocol_out):
            if fd not in (3, 4):
                os.close(fd)
        if cap_file_size:
            hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
            ceiling = TMP_BYTES if hard == resource.RLIM_INFINITY else min(TMP_BYTES, hard)
            resource.setrlimit(resource.RLIMIT_FSIZE, (ceiling, ceiling))
        try:
            ceiling = (memory_mb + MEMORY_HEADROOM_MB) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
        except (OSError, ValueError):
            # Best effort locally. The official Docker evaluator applies the
            # actual 1 GiB cgroup limit independently.
            pass

    return setup


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def _validate_ready(message: dict) -> None:
    if message.get("type") != "ready" or message.get("protocol") != PROTOCOL:
        raise _ProtocolError("expected compatible ready message")


def _validate_actions(message: dict, tick: int) -> list:
    if message.get("type") != "actions" or not isinstance(message.get("actions"), list):
        raise _ProtocolError("expected actions message")
    if type(message.get("tick")) is not int or message["tick"] != tick:
        raise _ProtocolError("controller tick echo mismatch", "P_TICK_MISMATCH")
    return message["actions"]


def _minimal_environment(home: str) -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "CB_PROTO_IN": "3",
        "CB_PROTO_OUT": "4",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": home,
        "PYTHONHASHSEED": "0",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "HOME": home,
    }


def _network_namespace() -> list[str]:
    unshare = shutil.which("unshare", path=os.defpath)
    if unshare is None:
        return []
    command = [unshare, "--user", "--net", "--"]
    try:
        probe = subprocess.run(
            [*command, "/bin/true"],
            env={"PATH": os.defpath},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return command if probe.returncode == 0 else []


# Trusted bootstrap: execute before importing any submission code. The open
# source directory survives the /tmp overmount, then becomes a read-only bind
# inside it. Nothing from the host's shared /tmp is otherwise exposed there.
_TMPFS_SETUP = """
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                       ctypes.c_ulong, ctypes.c_char_p]
def mount(source, target, kind, flags, data=None):
    if libc.mount(source, target, kind, flags, data) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
def private_tmp():
    mount(None, b'/', None, (1 << 18) | (1 << 14))  # recursive private propagation
    mount(b'tmpfs', b'/tmp', b'tmpfs', 2 | 4 | 8, b'size=67108864,mode=1777')
"""

_TMPFS_LAUNCHER = (
    _TMPFS_SETUP
    + """
source = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
private_tmp()
os.mkdir('/tmp/.submission')
mount(('/proc/self/fd/' + str(source)).encode(), b'/tmp/.submission', None, 4096)
mount(None, b'/tmp/.submission', None, 4096 | 32 | 1 | 2 | 4 | 8)
os.close(source)
os.chdir('/tmp')
os.environ['HOME'] = os.environ['TMPDIR'] = '/tmp'
os.execve(sys.executable,
          [sys.executable, '-P', '-s', '-m', 'conveyorbench.sdk.host',
           '--submission', '/tmp/.submission', '--local-imports'], dict(os.environ))
"""
)


def _tmpfs_namespace() -> list[str]:
    """Probe the actual tmpfs mount, not just support for unshare flags."""
    unshare = shutil.which("unshare", path=os.defpath)
    if unshare is None:
        return []
    command = [unshare, "--user", "--map-root-user", "--mount", "--net", "--"]
    try:
        probe = subprocess.run(
            [*command, sys.executable, "-I", "-c", _TMPFS_SETUP + "\nprivate_tmp()"],
            env={"PATH": os.defpath},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return command if probe.returncode == 0 else []


def _run_subprocess(
    engine, submission: Path, replay_path: str | None, *, env=None, cwd=None
) -> EpisodeResult:
    limits = engine.static_info()["limits"]
    to_child_read = to_child_write = from_child_read = from_child_write = -1
    process = None
    reader = None
    logs = {"stdout": BoundedLog(), "stderr": BoundedLog()}
    with tempfile.TemporaryDirectory(prefix="cb-controller-") as home:
        copied = copy_submission(submission, Path(home) / "submission")
        workdir = Path(home) / "work"
        workdir.mkdir()
        user_home = Path(home) / "home"
        user_home.mkdir()
        tmpdir = Path(home) / "tmp"
        tmpdir.mkdir()
        for path in sorted(copied.rglob("*"), reverse=True):
            path.chmod(0o555 if path.is_dir() else 0o444)
        copied.chmod(0o555)
        tmp_isolation = _tmpfs_namespace() if cwd is None else []
        isolation = tmp_isolation or _network_namespace()
        if not tmp_isolation:
            print(TMP_ISOLATION_WARNING, file=sys.stderr, flush=True)
        environment = _minimal_environment(str(user_home)) | {"TMPDIR": str(tmpdir)} | (env or {})
        # -I ignores PYTHONHASHSEED. A trusted isolated launcher re-execs a
        # scrubbed -P -s interpreter so the controller uses the image's seed 0.
        launcher = (
            "import os,sys; os.execve(sys.executable, "
            "[sys.executable, '-P', '-s', '-m', 'conveyorbench.sdk.host', "
            "'--submission', sys.argv[1], '--local-imports'], dict(os.environ))"
        )
        if tmp_isolation:
            launcher = _TMPFS_LAUNCHER
        try:
            to_child_read, to_child_write = os.pipe()
            from_child_read, from_child_write = os.pipe()
            process = subprocess.Popen(
                [*isolation, sys.executable, "-I", "-c", launcher, str(copied)],
                cwd=str(cwd or workdir),
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=tuple(sorted({3, 4, to_child_read, from_child_write})),
                preexec_fn=_child_setup(  # noqa: PLW1509 - fd mapping and local limits
                    to_child_read, from_child_write, limits["memory_mb"], cap_file_size=not tmp_isolation
                ),
                start_new_session=True,
            )
            os.close(to_child_read)
            to_child_read = -1
            os.close(from_child_write)
            from_child_write = -1
            log_fds = {
                os.dup(process.stdout.fileno()): logs["stdout"],
                os.dup(process.stderr.fileno()): logs["stderr"],
            }
            process.stdout.close()
            process.stderr.close()
            reader = ProtocolReader(from_child_read, process, logs=log_fds)
            status, timing = drive_protocol(engine, reader, to_child_write)
            if status == "OK":
                try:
                    _send(
                        to_child_write,
                        {"type": "end", "reason": "horizon", "tick": engine.tick},
                        time.monotonic() + 5,
                        reader,
                    )
                except (_ControllerTimeout, _ControllerCrash, OSError):
                    pass
                os.close(to_child_write)
                to_child_write = -1
                deadline = time.monotonic() + 5
                while process.poll() is None and time.monotonic() < deadline:
                    reader.drain_log(min(deadline, time.monotonic() + 0.05))
                    if not reader.logs:
                        try:
                            process.wait(timeout=max(0.0, deadline - time.monotonic()))
                        except subprocess.TimeoutExpired:
                            pass
            _kill_group(process)
            reader.drain_log(time.monotonic() + 0.5)
            text = (logs["stdout"].tail() + logs["stderr"].tail())[-LOG_TAIL_BYTES:]
            if status != "OK":
                status, reader.error_code, reader.detail = abort_engine(
                    engine, status, reader.error_code, reader.detail
                )
            return EpisodeResult(
                status,
                engine.summary()
                | {
                    "status": status,
                    "execution_policy": "local execution is not a sandbox; trusted code only",
                    "flags": ["evaluator_disagreement"] if reader.error_code == "E_EVALUATOR" else [],
                },
                replay_path,
                timing,
                text,
                reader.error_code,
                reader.detail,
                {name: len(log.getvalue()) for name, log in logs.items()},
                {name: log.dropped_bytes for name, log in logs.items()},
                bool(isolation),
                bool(tmp_isolation),
            )
        finally:
            if process is not None:
                _kill_group(process)
            # TemporaryDirectory resets read-only permissions during cleanup.
            owned = [to_child_read, to_child_write, from_child_read, from_child_write]
            if reader is not None:
                owned.extend(reader.logs)
            for fd in owned:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass


def _wire_actions(actions) -> list:
    return [value if isinstance(value, dict) else value.to_wire() for value in actions]


def _purge_submission_modules(submission: Path, previous: dict) -> None:
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        paths = getattr(module, "__path__", ()) or ()
        if (origin and Path(origin).resolve().is_relative_to(submission)) or any(
            Path(p).resolve().is_relative_to(submission) for p in paths
        ):
            sys.modules.pop(name, None)
    for name, module in previous.items():
        if name not in sys.modules:
            sys.modules[name] = module


def run_debug_controller(engine, controller_cls, replay_path=None) -> EpisodeResult:
    """Unsafe in-process debug helper; supplied classes have full host access."""
    warnings.warn(
        "in-process controller execution is unsafe; limits and isolation are disabled",
        RuntimeWarning,
        stacklevel=2,
    )
    timing: list[int] = []
    try:
        observation = _engine_io(engine.reset)
        controller = controller_cls()
        controller.reset(StaticInfo.from_wire(engine.static_info()))
        while observation is not None:
            started_ns = time.monotonic_ns()
            actions = controller.step(Observation.from_wire(observation))
            timing.append((time.monotonic_ns() - started_ns) // 1_000_000)
            observation = _engine_io(engine.step, _wire_actions(actions))
    except Exception as error:  # noqa: BLE001 - user exceptions terminate debug episodes
        status, code, detail = abort_engine(
            engine,
            "EVAL_INFRA_ERROR" if isinstance(error, _ReplayFailure) else "CONTROLLER_CRASH",
            "I_REPLAY" if isinstance(error, _ReplayFailure) else "P_EXITED",
            str(error),
        )
        return EpisodeResult(
            status,
            engine.summary() | {"status": status},
            replay_path,
            timing,
            traceback.format_exc()[-LOG_TAIL_BYTES:],
            code,
            detail,
        )
    return EpisodeResult("OK", engine.summary(), replay_path, timing, "")


def _run_inprocess(engine, submission: Path, manifest: dict, replay_path: str | None) -> EpisodeResult:
    previous = dict(sys.modules)
    old_path = list(sys.path)
    # The import must leave no __pycache__ in the submission: the submission rules reject .pyc files, so the
    # next run, `cb check` and the evaluator's import would all refuse the directory.
    old_bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(submission))

        def controller_cls():
            return import_controller(submission, manifest["entry"])()

        return run_debug_controller(engine, controller_cls, replay_path)
    finally:
        sys.path[:] = old_path
        sys.dont_write_bytecode = old_bytecode
        _purge_submission_modules(submission, previous)


def run_episode(
    scenario,
    submission: str | Path,
    *,
    mode: str = "subprocess",
    replay_path: str | None = None,
    controller_seed: int | None = None,
    limits: dict | None = None,
    engine_factory=None,
    scenario_loader=None,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> EpisodeResult:
    """Run one episode; wall timing never affects simulation state.

    Local execution is not a sandbox. ``env`` and ``cwd`` override development
    defaults for tests only. Controllers have the same user's host access.
    """
    if mode not in {"subprocess", "inprocess"}:
        raise ValueError("mode must be 'subprocess' or 'inprocess'")
    submission_path = Path(submission).resolve()
    replay_path = str(replay_path) if replay_path is not None else None
    manifest = _manifest(submission_path)
    loader = scenario_loader or _default_loader
    loaded_scenario = scenario if hasattr(scenario, "sha256") else loader(scenario)
    if controller_seed is None:
        controller_seed = derive_controller_seed(DEV_CONTROLLER_SECRET, loaded_scenario.sha256)
    factory = engine_factory or _default_engine_factory()
    replay = _make_replay_writer(replay_path) if replay_path is not None else None
    engine = factory(
        loaded_scenario,
        controller_seed=controller_seed,
        limits=limits,
        replay=replay,
        controller_name=manifest["name"],
    )
    if mode == "subprocess":
        return _run_subprocess(engine, submission_path, replay_path, env=env, cwd=cwd)
    return _run_inprocess(engine, submission_path, manifest, replay_path)
