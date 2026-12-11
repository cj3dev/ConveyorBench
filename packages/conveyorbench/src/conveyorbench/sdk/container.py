"""PID 1: reap children, forward signals and exit as soon as the host ends.

Docker's attached stdout reaches EOF only when the container exits, even with
all writers closed. Snapshot PID exhaustion into a reserved exit status before
the cgroup disappears; Docker retains OOMKilled independently. No submission
module is imported here, but same-uid ptrace can tamper with failure labels.
"""

from __future__ import annotations

import os
import selectors
import signal
import sys
from pathlib import Path

PIDS_LIMIT_EXIT = 251
CGROUP_ROOT = Path("/sys/fs/cgroup")


def _counter(root: Path, file: str, key: str) -> int:
    try:
        for line in (root / file).read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == key and value.strip().isdigit():
                return int(value)
    except OSError:
        pass
    return 0


def _exit_status(host_status: int, cgroup_root: Path) -> int:
    # Read before this process exits: the container's cgroup disappears with it.
    # OOM needs no label here: Docker records OOMKilled host-side and keeps it.
    pids_max = _counter(cgroup_root, "pids.events", "max")
    if pids_max > 0:
        return PIDS_LIMIT_EXIT
    status = host_status if host_status >= 0 else 128 - host_status
    # Controllers must never synthesize Docker client errors or our PID label.
    return 1 if status in {125, 126, 127, PIDS_LIMIT_EXIT} else status


def main(*, cgroup_root: Path = CGROUP_ROOT) -> int:
    # cgroup_root is a Python-only test seam, never an env/command-line option.
    # Block lifecycle signals across fork/group/handler setup, including the
    # fast-host-exit case. The wakeup pipe makes SIGCHLD interrupt select even
    # though Python retries interrupted system calls (PEP 475).
    lifecycle = {signal.SIGCHLD, signal.SIGTERM, signal.SIGINT}
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, lifecycle)
    wake_in, wake_out = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    selector = selectors.DefaultSelector()
    selector.register(wake_in, selectors.EVENT_READ)
    pid = os.fork()
    if pid == 0:
        selector.close()
        os.close(wake_in)
        os.close(wake_out)
        os.setpgid(0, 0)
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        os.execv(sys.executable, [sys.executable, "-P", "-s", "-m", "conveyorbench.sdk.host", *sys.argv[1:]])
    # The host alone owns protocol stdout; this process is Docker PID 1
    # directly, with no --init intermediary to manage its lifetime.
    os.close(1)
    try:
        os.setpgid(pid, pid)
    except (PermissionError, ProcessLookupError):
        # The child already set its group and exec'd, or has already exited.
        pass

    def forward(signum, _frame):
        try:
            os.killpg(pid, signum)
        except ProcessLookupError:
            pass

    previous = {sig: signal.getsignal(sig) for sig in lifecycle}
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    old_wakeup = signal.set_wakeup_fd(wake_out, warn_on_full_buffer=False)
    signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
    try:
        while True:
            # PID 1 adopts orphaned descendants while the host is running.
            while True:
                try:
                    child, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    break
                if child == 0:
                    break
                if child == pid:
                    # Exiting namespace PID 1 kills remaining descendants.
                    return _exit_status(os.waitstatus_to_exitcode(status), cgroup_root)
            selector.select()
            os.read(wake_in, 65536)
    finally:
        signal.set_wakeup_fd(old_wakeup)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        selector.close()
        os.close(wake_in)
        os.close(wake_out)


if __name__ == "__main__":
    raise SystemExit(main())
