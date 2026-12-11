#!/usr/bin/env python3
"""PID 1 of the agent container: trusted until the harness starts, untrusted afterwards.

1. Populate the tmpfs /work from the image's read-only template, substitute the budget,
   print the resulting pack hash, and make /work a git repository with one fresh commit
   (fixed author and date, no remotes, no tags). All of this happens before any agent process.
2. Serve the loopback relay 127.0.0.1:<port> -> /run/cb/gw.sock (the only egress).
3. Reap orphans; exit on SIGTERM.

This process is not a security boundary. Once the harness starts it is as untrusted as the
rest of the container: the host cuts the attempt off by freezing the whole container (cgroup
freezer) and reads the workspace itself through /proc/<init>/root. Stdlib only."""

import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cb_taskpack  # copy of cb_harness.attempt.taskpack staged by build.sh

WORK = "/work"
TEMPLATE = os.environ.get("CB_TEMPLATE", "/opt/cb/work-template")
GATEWAY_SOCKET = os.environ.get("CB_GATEWAY_SOCKET", "/run/cb/gw.sock")
RELAY_PORT = int(os.environ.get("CB_RELAY_PORT", "8080"))
MAX_RELAY_CONNECTIONS = 64
GIT_ENV = {
    "HOME": os.environ.get("HOME", "/home/agent"),
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    "GIT_AUTHOR_NAME": "ConveyorBench",
    "GIT_AUTHOR_EMAIL": "attempt@conveyorbench.invalid",
    "GIT_COMMITTER_NAME": "ConveyorBench",
    "GIT_COMMITTER_EMAIL": "attempt@conveyorbench.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    "GIT_CONFIG_NOSYSTEM": "1",
    "LANG": "C.UTF-8",
}


def log(message):
    sys.stdout.write(f"cb-attempt-init: {message}\n")
    sys.stdout.flush()


def populate_work(minutes):
    if os.listdir(WORK):
        raise SystemExit("cb-attempt-init: /work is not empty")
    for name in sorted(os.listdir(TEMPLATE)):
        source = os.path.join(TEMPLATE, name)
        target = os.path.join(WORK, name)
        if os.path.isdir(source):
            shutil.copytree(source, target, symlinks=False)
        else:
            shutil.copyfile(source, target)
    cb_taskpack.substitute_budget(WORK, minutes)
    for root, dirs, files in os.walk(WORK):
        os.chmod(root, 0o755)
        for name in files:
            os.chmod(os.path.join(root, name), 0o644)
    sha, files, size = cb_taskpack.pack_hash(WORK)
    git = ["git", "-C", WORK]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True, env=GIT_ENV)
    subprocess.run([*git, "add", "-A"], check=True, env=GIT_ENV)
    subprocess.run([*git, "commit", "-q", "-m", "ConveyorBench attempt start"], check=True, env=GIT_ENV)
    remotes = subprocess.run([*git, "remote"], check=True, env=GIT_ENV, capture_output=True, text=True)
    if remotes.stdout.strip():
        raise SystemExit("cb-attempt-init: unexpected git remote")
    os.makedirs(os.path.join(WORK, ".cb"), mode=0o755, exist_ok=True)
    return sha, files, size


def pump(source, sink):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    finally:
        for s in (source, sink):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def relay_connection(client, slots):
    upstream = socket.socket(socket.AF_UNIX)
    try:
        upstream.settimeout(10)
        upstream.connect(GATEWAY_SOCKET)
        upstream.settimeout(None)
        client.settimeout(None)
        forward = threading.Thread(target=pump, args=(client, upstream), daemon=True)
        forward.start()
        pump(upstream, client)
        forward.join()
    except OSError:
        pass
    finally:
        for s in (client, upstream):
            try:
                s.close()
            except OSError:
                pass
        slots.release()


def serve_relay():
    listener = socket.socket(socket.AF_INET)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", RELAY_PORT))
    listener.listen(16)
    slots = threading.BoundedSemaphore(MAX_RELAY_CONNECTIONS)
    while True:
        client, _ = listener.accept()
        if not slots.acquire(blocking=False):
            client.close()
            continue
        threading.Thread(target=relay_connection, args=(client, slots), daemon=True).start()


def reap(*_):
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def main():
    minutes = int(os.environ["CB_BUDGET_MINUTES"])
    sha, files, size = populate_work(minutes)
    signal.signal(signal.SIGCHLD, reap)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=serve_relay, daemon=True).start()
    probe = socket.socket(socket.AF_INET)
    probe.settimeout(5)
    for _ in range(50):
        try:
            probe.connect(("127.0.0.1", RELAY_PORT))
            probe.close()
            break
        except OSError:
            time.sleep(0.1)
    log(f"ready sha={sha} files={files} bytes={size} relay=127.0.0.1:{RELAY_PORT}")
    while True:
        signal.pause()


if __name__ == "__main__":
    main()
