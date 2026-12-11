"""Thin, bounded wrapper over the docker CLI. Every call has a timeout and a byte bound; the
container's output is data, never interpreted as evidence of anything but itself."""

import contextlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

CONTAINER_LABEL = "org.conveyorbench.attempt"
OWNER_LABEL = "org.conveyorbench.owner"
HEX = set("0123456789abcdef")


class DockerError(OSError):
    pass


class _Drain(threading.Thread):
    """Read a pipe to EOF keeping at most max_bytes on the host; the rest is counted, not stored."""

    def __init__(self, stream, max_bytes):
        super().__init__(daemon=True)
        self.stream, self.max_bytes = stream, max_bytes
        self.chunks, self.kept, self.total = [], 0, 0

    def run(self):
        try:
            while True:
                chunk = self.stream.read(1 << 16)
                if not chunk:
                    break
                self.total += len(chunk)
                room = self.max_bytes - self.kept
                if room > 0:
                    self.chunks.append(chunk[:room])
                    self.kept += min(len(chunk), room)
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                self.stream.close()

    @property
    def data(self):
        return b"".join(self.chunks)

    @property
    def truncated(self):
        return self.total > self.max_bytes


def _process_start(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stream:
            return stream.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def owner_identity():
    machine = Path("/etc/machine-id").read_text().strip()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return f"{machine}:{boot}:{os.getpid()}:{_process_start(os.getpid())}"


class Docker:
    def __init__(self, binary="docker"):
        self.binary = binary

    def run_bounded(self, *args, timeout=60, max_bytes=1 << 20, stdin_bytes=None):
        """Run a docker command keeping at most max_bytes of each stream on the host.

        Both streams are drained concurrently while the child runs (a full pipe can never stall
        it), the deadline kills the client, and the result reports what happened:
        (returncode or None, stdout, stderr, timed_out, truncated).
        """
        try:
            process = subprocess.Popen(
                [self.binary, *args],
                stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                close_fds=True,
            )
        except OSError as error:
            raise DockerError(f"docker {args[0]} failed to start") from error
        drains = [_Drain(process.stdout, max_bytes), _Drain(process.stderr, max_bytes)]
        for drain in drains:
            drain.start()
        if stdin_bytes is not None:
            with contextlib.suppress(OSError):
                process.stdin.write(stdin_bytes)
            with contextlib.suppress(OSError):
                process.stdin.close()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait(timeout=10)
        for drain in drains:
            drain.join(timeout=10)
        code = None if timed_out else process.returncode
        return code, drains[0].data, drains[1].data, timed_out, any(d.truncated for d in drains)

    def run(self, *args, timeout=60, max_bytes=1 << 20, check=False, stdin_bytes=None):
        code, out, err, timed_out, _ = self.run_bounded(
            *args, timeout=timeout, max_bytes=max_bytes, stdin_bytes=stdin_bytes
        )
        if timed_out:
            raise DockerError(f"docker {args[0]} timed out")
        if check and code:
            raise DockerError(f"docker {args[0]} exited {code}: {err[:400].decode(errors='replace')}")
        return code, out, err

    def popen(self, *args, stdout, stderr):
        return subprocess.Popen(
            [self.binary, *args], stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, close_fds=True
        )

    def image_inspect(self, reference):
        code, out, _ = self.run(
            "image",
            "inspect",
            "--format",
            "{{.Id}}\t{{.Created}}\t{{json .RepoDigests}}\t{{json .Config.Labels}}",
            reference,
            timeout=30,
        )
        if code:
            raise DockerError("image not present")
        image_id, created, digests, labels = out.decode().rstrip("\n").split("\t", 3)
        if not (image_id.startswith("sha256:") and len(image_id) == 71 and set(image_id[7:]) <= HEX):
            raise DockerError("unexpected image id")
        labels = json.loads(labels) or {}
        return {
            "reference": reference,
            "id": image_id,
            "created": created[:64],
            "repo_digests": sorted(json.loads(digests) or []),
            "labels": {
                k: str(v)[:512] for k, v in sorted(labels.items()) if k.startswith("org.conveyorbench.")
            },
        }

    def inspect_state(self, name):
        code, out, _ = self.run(
            "inspect",
            "--format",
            "{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}} {{.State.StartedAt}} {{.State.FinishedAt}}"
            " {{.State.Paused}} {{.State.Pid}}",
            name,
            timeout=30,
        )
        if code:
            return None
        parts = out.decode().split()
        if len(parts) != 7:
            return None
        return {
            "status": parts[0],
            "oom_killed": parts[1] == "true",
            "exit_code": int(parts[2]) if parts[2].lstrip("-").isdigit() else None,
            "started_at": parts[3],
            "finished_at": parts[4],
            "paused": parts[5] == "true",
            "pid": int(parts[6]) if parts[6].isdigit() else 0,
        }

    def inspect_sandbox(self, name):
        """The daemon's own record of how the container was created, or None when unreadable.

        Only the fields that define the sandbox, in the daemon's spelling: network mode,
        read-only root, capabilities, security options, tmpfs and bind mounts, user, image.
        """
        code, out, _ = self.run("inspect", "--type", "container", name, timeout=30, max_bytes=1 << 20)
        if code:
            return None
        try:
            item = json.loads(out)[0]
            host, config = item["HostConfig"], item["Config"]
            return {
                "image": item["Image"],
                "network_mode": host["NetworkMode"],
                "readonly_rootfs": host["ReadonlyRootfs"],
                "privileged": host["Privileged"],
                "cap_drop": sorted(host.get("CapDrop") or []),
                "cap_add": sorted(host.get("CapAdd") or []),
                "security_opt": sorted(host.get("SecurityOpt") or []),
                "tmpfs": dict(host.get("Tmpfs") or {}),
                "mounts": sorted(
                    (m.get("Type"), m.get("Source"), m.get("Destination"), bool(m.get("RW")))
                    for m in item.get("Mounts") or []
                ),
                "user": config["User"],
            }
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return None

    def pause(self, name):
        return self.run("pause", name, timeout=60)[0] == 0

    def unpause(self, name):
        return self.run("unpause", name, timeout=60)[0] == 0

    def top(self, name):
        """[(pid, args)] from the daemon's own view of the container's processes."""
        code, out, _ = self.run("top", name, "-eo", "pid,args", timeout=30)
        if code:
            raise DockerError("docker top failed")
        rows = []
        for line in out.decode(errors="replace").splitlines()[1:]:
            pid, _, args = line.strip().partition(" ")
            if pid.isdigit():
                rows.append((int(pid), args.strip()))
        return rows

    def kill(self, name, signal_name="KILL"):
        return self.run("kill", "--signal", signal_name, name, timeout=30)[0] == 0

    def remove(self, name):
        return self.run("rm", "-f", name, timeout=60)[0] == 0

    def diff(self, name, max_bytes):
        code, out, _ = self.run("diff", name, timeout=60, max_bytes=max_bytes + 1)
        if code:
            return None, False
        return out[:max_bytes], len(out) > max_bytes

    def logs(self, name, max_bytes):
        code, out, err = self.run("logs", name, timeout=30, max_bytes=max_bytes)
        return (out + err) if code == 0 else b""

    def exec_popen(self, name, argv, *, user, workdir, env_file, stdout, stderr):
        return self.popen(
            "exec",
            "--user",
            user,
            "--workdir",
            workdir,
            "--env-file",
            str(env_file),
            name,
            *argv,
            stdout=stdout,
            stderr=stderr,
        )

    def exec_bounded(self, name, argv, *, user, max_bytes, timeout):
        """Run a command in the container and read its stdout up to max_bytes (+1 to detect overflow)."""
        # stderr is discarded: a blocked stderr pipe must never stall the bounded stdout read.
        process = self.popen(
            "exec", "--user", user, name, *argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        chunks, total, overflow = [], 0, False
        deadline = time.monotonic() + timeout
        try:
            while True:
                chunk = process.stdout.read(1 << 16)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    overflow = True
                    break
                chunks.append(chunk)
                if time.monotonic() > deadline:
                    overflow = True
                    break
        finally:
            if overflow:
                process.kill()
            try:
                process.wait(timeout=max(1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
            process.stdout.close()
        return process.returncode, b"".join(chunks), overflow

    def info(self):
        code, out, _ = self.run(
            "info",
            "--format",
            "{{.ServerVersion}}\t{{.DefaultRuntime}}\t{{.KernelVersion}}\t{{.NCPU}}",
            timeout=30,
        )
        if code:
            raise DockerError("docker info failed")
        version, runtime, kernel, ncpu = out.decode().rstrip("\n").split("\t")
        return {
            "docker_server_version": version[:64],
            "runtime": runtime[:64],
            "kernel": kernel[:128],
            "vcpus": int(ncpu) if ncpu.isdigit() else 1,
        }

    def running_attempts(self):
        """Names of every labelled attempt container (any state)."""
        code, out, _ = self.run(
            "ps",
            "-a",
            "--filter",
            f"label={CONTAINER_LABEL}=1",
            "--format",
            "{{.Names}}|{{.Status}}",
            timeout=30,
        )
        if code:
            raise DockerError("cannot enumerate attempt containers")
        return [line.split("|", 1) for line in out.decode().splitlines() if line]

    def reap_stale(self):
        """Remove labelled attempt containers whose owner process on this boot is gone."""
        machine, boot, _, _ = owner_identity().split(":")
        code, out, _ = self.run(
            "ps",
            "-a",
            "--filter",
            f"label={CONTAINER_LABEL}=1",
            "--format",
            '{{.ID}}|{{.Label "' + OWNER_LABEL + '"}}',
            timeout=30,
        )
        if code:
            raise DockerError("cannot enumerate attempt containers")
        removed = []
        for line in out.decode().splitlines():
            container, sep, owner = line.partition("|")
            parts = owner.split(":")
            if not sep or len(parts) != 4 or parts[0] != machine or not parts[2].isdigit():
                continue
            if parts[1] != boot or _process_start(int(parts[2])) != parts[3]:
                self.remove(container)
                removed.append(container)
        return removed
