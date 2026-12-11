"""PID 1 exits with the host so Docker delivers EOF, even with live orphans."""

import os
import select
import signal
import subprocess
import sys
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from conveyorbench.sdk.submission import _parse_manifest


@contextmanager
def _supervisor(tmp_path, source, *, subreaper=False, cgroup_root=None):
    manifest = 'api="cb-ctrl/0.1"\ntask="sorthub"\nlanguage="python"\nentry="controller:C"\nname="test"\n'
    _parse_manifest(manifest.encode())
    (tmp_path / "SUBMISSION.toml").write_text(manifest)
    source = textwrap.dedent(source)
    (tmp_path / "controller.py").write_text(
        f"import os\nfrom pathlib import Path\nPath({str(tmp_path / 'host.pid')!r}).write_text(str(os.getpid()))\n"
        + source
    )
    command = [
        sys.executable,
        "-P",
        "-s",
        "-m",
        "conveyorbench.sdk.container",
        "--submission",
        str(tmp_path),
        "--stdio",
    ]
    if cgroup_root is not None:
        command[3:5] = [
            "-c",
            (
                "from pathlib import Path; from conveyorbench.sdk.container import main; "
                f"raise SystemExit(main(cgroup_root=Path({str(cgroup_root)!r})))"
            ),
        ]
    child = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # PID 1 adopts orphans automatically. Outside a PID namespace, Linux's
        # subreaper flag gives this exact subprocess the same adoption behavior.
        preexec_fn=_become_subreaper if subreaper else None,  # noqa: PLW1509 - single-threaded test only
    )
    try:
        yield child
    finally:
        host_pid = tmp_path / "host.pid"
        if host_pid.exists():
            try:
                os.killpg(int(host_pid.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.stdin.close()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)
        child.stdout.close()
        child.stderr.close()


def _become_subreaper():
    import ctypes

    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")


def _eventually(predicate, message, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), message


def _read_until(stream, marker, *, timeout=10):
    data = b""
    deadline = time.monotonic() + timeout
    while marker not in data:
        ready, _, _ = select.select([stream], [], [], max(0, deadline - time.monotonic()))
        assert ready, f"missing {marker!r} in {data!r}"
        chunk = os.read(stream.fileno(), 65536)
        assert chunk, f"EOF before {marker!r}: {data!r}"
        data += chunk
    return data


@pytest.mark.parametrize(
    "failure,exit_code", [('raise RuntimeError("synthetic crash")', 1), ("os._exit(125)", 1)]
)
def test_supervisor_exits_with_host_while_input_stays_open(tmp_path, failure, exit_code):
    source = f"""
        import time
        os.write(2, b'CRASH_READY\\n')
        while not Path({str(tmp_path / "crash")!r}).exists():
            time.sleep(0.01)
        {failure}
    """
    with _supervisor(tmp_path, source) as child:
        _read_until(child.stderr, b"CRASH_READY\n")
        (tmp_path / "crash").touch()
        ready, _, _ = select.select([child.stdout], [], [], 1)
        assert ready, "user process never terminated"
        assert os.read(child.stdout.fileno(), 1) == b""
        assert child.wait(timeout=1) == exit_code
        assert not child.stdin.closed


@pytest.mark.skipif(sys.platform != "linux", reason="orphan adoption check needs Linux prctl and /proc")
@pytest.mark.parametrize("host_exits", [False, True], ids=["host-alive", "host-exited"])
def test_supervisor_reaps_orphaned_descendants(tmp_path, host_exits):
    import ctypes

    # Also adopt test orphans on a failing implementation so the red test can
    # clean up its zombie after the supervisor is stopped.
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0  # PR_GET_CHILD_SUBREAPER
    _become_subreaper()
    grandchild_pid = None
    orphan_code = f"""
import os, time
from pathlib import Path
if os.fork():
    os._exit(0)
Path({str(tmp_path / "grandchild.pid")!r}).write_text(str(os.getpid()))
while not Path({str(tmp_path / "release")!r}).exists():
    time.sleep(0.01)
os._exit(0)
"""
    source = f"""
        import subprocess, sys, time
        subprocess.Popen([sys.executable, '-c', {orphan_code!r}],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).wait()
        while not Path({str(tmp_path / "exit-host")!r}).exists():
            time.sleep(1)
        os._exit(0)
    """
    try:
        with _supervisor(tmp_path, source, subreaper=True) as child:
            pid_file = tmp_path / "grandchild.pid"
            _eventually(lambda: pid_file.exists() and pid_file.read_text(), "grandchild never started")
            grandchild_pid = int(pid_file.read_text())
            proc = Path(f"/proc/{grandchild_pid}/status")
            _eventually(
                lambda: f"PPid:\t{child.pid}\n" in proc.read_text(),
                "orphan was not adopted by supervisor",
            )
            if host_exits:
                (tmp_path / "exit-host").touch()
                assert child.wait(timeout=2) == 0
                assert not child.stdin.closed and proc.exists()
                # Outside a PID namespace, exiting PID 1 cannot kill its
                # namespace. The test subreaper adopts and cleans this orphan.
            else:
                (tmp_path / "release").touch()
                _eventually(lambda: not proc.exists(), "supervisor left an orphan zombie in /proc", timeout=1)
                assert child.poll() is None
    finally:
        if grandchild_pid is not None:
            try:
                os.kill(grandchild_pid, signal.SIGKILL)
                os.waitpid(grandchild_pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
        assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_supervisor_forwards_signal_to_host_process_group(tmp_path, signum):
    descendant_code = """
import os, signal
def stopped(signum, frame):
    os.write(2, f'DESCENDANT_SIGNAL={signum}\\n'.encode())
    os._exit(0)
signal.signal(signal.SIGTERM, stopped)
signal.signal(signal.SIGINT, stopped)
os.write(2, b'DESCENDANT_READY\\n')
while True:
    signal.pause()
"""
    source = f"""
        import signal, subprocess, sys
        def stopped(signum, frame):
            os.write(2, f'HOST_SIGNAL={{signum}}\\n'.encode())
            os._exit(0)
        signal.signal(signal.SIGTERM, stopped)
        signal.signal(signal.SIGINT, stopped)
        subprocess.Popen([sys.executable, '-c', {descendant_code!r}],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        while True:
            signal.pause()
    """
    with _supervisor(tmp_path, source) as child:
        _read_until(child.stderr, b"DESCENDANT_READY\n")
        child.send_signal(signum)
        reports = _read_until(child.stderr, f"DESCENDANT_SIGNAL={signum}\n".encode(), timeout=1)
        if f"HOST_SIGNAL={signum}\n".encode() not in reports:
            reports += _read_until(child.stderr, f"HOST_SIGNAL={signum}\n".encode())
        assert f"HOST_SIGNAL={signum}\n".encode() in reports
        assert select.select([child.stdout], [], [], 1)[0]
        assert os.read(child.stdout.fileno(), 1) == b""
        assert child.wait(timeout=1) == 0
        assert not child.stdin.closed


@pytest.mark.parametrize(
    "host_status,expected",
    [(0, 0), (1, 1), (42, 42), (-9, 137), (-15, 143), (125, 1), (126, 1), (127, 1), (251, 1)],
)
@pytest.mark.parametrize("pids_max", [0, 1])
def test_supervisor_exit_status_mapping(tmp_path, host_status, expected, pids_max):
    from conveyorbench.sdk import container

    (tmp_path / "pids.events").write_text(f"max {pids_max}\n")
    (tmp_path / "memory.events").write_text("oom 2\noom_kill 1\n")
    assert container._exit_status(host_status, tmp_path) == (251 if pids_max else expected)
    assert container.PIDS_LIMIT_EXIT == 251


@pytest.mark.parametrize("content", [None, "max nope\n", "other 1\n"])
def test_supervisor_ignores_unreadable_or_invalid_counters(tmp_path, content):
    from conveyorbench.sdk import container

    if content is not None:
        (tmp_path / "pids.events").write_text(content)
    assert container._exit_status(42, tmp_path) == 42


def test_supervisor_snapshots_pid_counter_before_exiting(tmp_path):
    cgroup_root = tmp_path / "cgroup"
    cgroup_root.mkdir()
    (cgroup_root / "pids.events").write_text("max 1\n")
    (cgroup_root / "memory.events").write_text("oom_kill 0\n")
    with _supervisor(tmp_path, "os._exit(0)", cgroup_root=cgroup_root) as child:
        assert child.wait(timeout=10) == 251
        assert not child.stdin.closed
