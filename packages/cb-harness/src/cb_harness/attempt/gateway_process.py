"""The gateway as a child process of the runner, serving one attempt on a private Unix socket.

The runner mints and revokes through the shared flock'd ledger; it never sees provider keys
(the gateway resolves them from its own environment) and never sees the token after writing
it to the 0600 env file."""

import hashlib
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from ..gateway.server import SETTLE_SECONDS
from ..gateway.tokens import TokenRegistry

# Parent allowance over the child's drain + settle: signal delivery, poll overshoot, forced
# finalisation (ledger flock, log write) and process exit. The parent must never SIGKILL a
# gateway that is still inside its own bounded shutdown.
STOP_ALLOWANCE_SECONDS = 25


class GatewayFailed(OSError):
    pass


class GatewayProcess:
    def __init__(
        self,
        *,
        config_path,
        tokens_path,
        log_dir,
        socket_path,
        log_file,
        python=None,
        environ=None,
        drain_timeout=30,
        settle_timeout=SETTLE_SECONDS,
        launcher=("-P", "-m", "cb_harness.gateway"),
    ):
        self.config_path = Path(config_path)
        self.tokens_path = Path(tokens_path)
        self.log_dir = Path(log_dir)
        self.socket_path = Path(socket_path)
        self.log_file = Path(log_file)
        self.python = python or sys.executable
        self.environ = dict(os.environ if environ is None else environ)
        self.drain_timeout = int(drain_timeout)
        self.settle_timeout = int(settle_timeout)
        self.launcher = list(launcher)  # tests may wrap the gateway module with a scheduling barrier
        self.process = None
        self.registry = TokenRegistry(self.tokens_path)

    def mint(
        self,
        attempt_id,
        upstream,
        models,
        spend_cap_micro_usd,
        expires_at,
        rate,
        max_output_tokens,
        request_settings=None,
        request_profile=None,
    ):
        token = self.registry.mint(
            attempt_id,
            upstream,
            list(models),
            spend_cap_micro_usd,
            expires_at,
            dict(rate),
            max_output_tokens=max_output_tokens,
            request_settings=request_settings,
            request_profile=request_profile,
        )
        return token, hashlib.sha256(token.encode()).hexdigest()

    def revoke(self, attempt_id):
        return self.registry.revoke(attempt_id)

    def spent(self, attempt_id):
        import json

        data = json.loads(self.tokens_path.read_text(encoding="utf-8"))
        return sum(item["spent"] for item in data["tokens"].values() if item["attempt_id"] == attempt_id)

    def metered_spent(self, attempt_id):
        import json

        data = json.loads(self.tokens_path.read_text(encoding="utf-8"))
        return sum(
            item.get("metered_spent", 0)
            for item in data["tokens"].values()
            if item["attempt_id"] == attempt_id
        )

    def start(self, *, ready_timeout=20):
        if len(str(self.socket_path).encode()) > 100:
            raise GatewayFailed("socket path too long for AF_UNIX")
        env = dict(self.environ)
        src = Path(__file__).resolve().parents[2]
        env["PYTHONPATH"] = str(src) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        with open(self.log_file, "ab", buffering=0) as log:
            self.process = subprocess.Popen(
                [
                    self.python,
                    *self.launcher,
                    "serve",
                    "--config",
                    str(self.config_path),
                    "--tokens",
                    str(self.tokens_path),
                    "--log-dir",
                    str(self.log_dir),
                    "--listen",
                    "unix:" + str(self.socket_path),
                    "--drain-timeout",
                    str(self.drain_timeout),
                    "--settle-timeout",
                    str(self.settle_timeout),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                close_fds=True,
            )
        deadline = time.monotonic() + ready_timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise GatewayFailed(f"gateway exited {self.process.returncode} during startup")
            if self.socket_path.exists() and self._probe():
                return
            time.sleep(0.1)
        self.stop()
        raise GatewayFailed("gateway did not become ready")

    def _probe(self):
        """An unauthenticated GET must be refused with 401: the listener is up and enforcing."""
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(5)
                s.connect(str(self.socket_path))
                s.sendall(b"GET /v1/models HTTP/1.1\r\nHost: gateway\r\nConnection: close\r\n\r\n")
                head = s.recv(64)
            return head.startswith(b"HTTP/1.1 401")
        except OSError:
            return False

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def stop_timeout(self):
        """Strictly more than the child's whole shutdown budget (drain + settle + finalisation)."""
        return self.drain_timeout + self.settle_timeout + STOP_ALLOWANCE_SECONDS

    def stop(self, timeout=None):
        """SIGINT, then wait for the drain (in-flight requests settle, are cancelled, or are
        finalised by the drain itself); only after that budget is the child killed."""
        if self.process is None:
            return None
        if timeout is None:
            timeout = self.stop_timeout()
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        return self.process.returncode

    def drained(self):
        """{"cancelled": n, "forced": m} from the gateway's own stdout at shutdown; None if the
        gateway never reported draining (it died, or was killed before it could)."""
        try:
            text = self.log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for line in reversed(text.splitlines()):
            if line.startswith("cb-gateway: drained "):
                fields = dict(part.split("=", 1) for part in line.split()[2:] if "=" in part)
                if all(fields.get(k, "").isdigit() for k in ("cancelled", "forced")):
                    return {"cancelled": int(fields["cancelled"]), "forced": int(fields["forced"])}
                return None
        return None
