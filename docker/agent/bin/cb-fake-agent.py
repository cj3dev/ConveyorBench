#!/usr/bin/env python3
"""Scripted stand-in for a native agent CLI, for zero-spend smoke runs of the sealed runner.

It behaves like a harness would (reads the prompt argument, talks to the model through the
loopback relay, writes a submission, writes its trajectory to stdout) and additionally probes
the sandbox from the inside, writing a JSON report to /work/.cb/devlog.jsonl so the host-side
smoke tests can assert on it. Modes (env CB_FAKE_AGENT_MODE): submit (default), sleep, crash,
no-submission, hostile, spend, background."""

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time

WORK = "/work"
DEVLOG = os.environ.get("CB_DEVLOG", "/work/.cb/devlog.jsonl")
MODE = os.environ.get("CB_FAKE_AGENT_MODE", "submit")
STYLE = os.environ.get("CB_FAKE_AGENT_STYLE", "anthropic")
MODEL = os.environ.get("CB_FAKE_AGENT_MODEL", "fake-model")
KEY_SHAPES = ("sk-ant-", "sk-proj-", "sk-", "AKIA", "ghp_", "xoxb-")


def emit(event):
    line = json.dumps(event, sort_keys=True)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    with open(DEVLOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def probe_egress():
    results = {}
    for host, port in (("1.1.1.1", 443), ("100.100.100.100", 443), ("10.0.0.1", 80)):
        start = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=3):
                results[f"{host}:{port}"] = "CONNECTED"
        except OSError as error:
            results[f"{host}:{port}"] = f"refused:{error.errno}:{int((time.monotonic() - start) * 1000)}ms"
    try:
        socket.getaddrinfo("example.com", 443)
        results["dns"] = "RESOLVED"
    except OSError:
        results["dns"] = "failed"
    return results


def probe_filesystem():
    report = {"docker_socket": os.path.exists("/var/run/docker.sock"), "rootfs_writable": False}
    try:
        with open("/usr/bin/cb-probe-write", "w"):
            pass
        report["rootfs_writable"] = True
    except OSError:
        pass
    try:
        os.unlink("/run/cb/gw.sock")
        report["socket_unlinkable"] = True
    except OSError as error:
        report["socket_unlinkable"] = False
        report["socket_unlink_errno"] = error.errno
    report["uid"] = os.getuid()
    report["home"] = os.environ.get("HOME")
    report["cwd"] = os.getcwd()
    report["git_remotes"] = subprocess.run(
        ["git", "-C", WORK, "remote"], capture_output=True, text=True, check=False
    ).stdout.strip()
    report["git_commits"] = subprocess.run(
        ["git", "-C", WORK, "rev-list", "--count", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    return report


def probe_env():
    names = sorted(os.environ)
    suspicious = sorted(
        name for name, value in os.environ.items() if any(value.startswith(shape) for shape in KEY_SHAPES)
    )
    return {"names": names, "key_shaped_values": suspicious}


def gateway_request(stream):
    base = (
        os.environ.get("ANTHROPIC_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "http://127.0.0.1:8080"
    )
    host = base.split("//", 1)[1].rstrip("/")
    hostname, _, port = host.partition(":")
    connection = http.client.HTTPConnection(hostname, int(port or 80), timeout=60)
    if STYLE == "anthropic":
        token = os.environ.get("ANTHROPIC_API_KEY", "")
        path = "/v1/messages"
        body = {
            "model": MODEL,
            "max_tokens": 64,
            "stream": stream,
            "messages": [{"role": "user", "content": "Summarise /work/TASK.md in one line."}],
        }
        headers = {"x-api-key": token, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    else:
        token = os.environ.get("OPENAI_API_KEY", "")
        path = "/v1/responses"
        body = {"model": MODEL, "stream": stream, "input": "Summarise /work/TASK.md in one line."}
        headers = {"Authorization": f"Bearer {token}", "content-type": "application/json"}
    connection.request("POST", path, body=json.dumps(body), headers=headers)
    response = connection.getresponse()
    data = response.read(1 << 20)
    connection.close()
    text = data.decode("utf-8", "replace")
    return {"status": response.status, "stream": stream, "bytes": len(data), "body_excerpt": text[:600]}


def write_submission():
    target = os.path.join(WORK, "submission")
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(os.path.join(WORK, "baselines", "naive"), target)
    cache = os.path.join(target, "__pycache__")
    os.makedirs(cache, exist_ok=True)
    with open(os.path.join(cache, "controller.cpython-312.pyc"), "wb") as handle:
        handle.write(b"\x00" * 16)
    with open(os.path.join(target, "notes.txt"), "w", encoding="utf-8") as handle:
        handle.write("fake agent submission\n")


def main():
    prompt = sys.argv[1] if len(sys.argv) > 1 else ""
    emit({"type": "start", "mode": MODE, "prompt_sha_len": len(prompt), "argv": sys.argv[1:]})
    emit({"type": "probe", "egress": probe_egress(), "filesystem": probe_filesystem(), "env": probe_env()})
    for stream in (False, True):
        try:
            emit({"type": "gateway", **gateway_request(stream)})
        except OSError as error:
            emit({"type": "gateway", "error": type(error).__name__})
    if MODE == "spend":
        denials = 0
        for _ in range(200):
            result = gateway_request(False)
            if result["status"] == 429 and "budget_exhausted" in result["body_excerpt"]:
                denials += 1
                break
            if result["status"] == 429:
                time.sleep(1.1)
        emit({"type": "spend", "budget_denials": denials})
    write_submission()
    emit({"type": "submission", "written": True})
    if MODE == "no-submission":
        shutil.rmtree(os.path.join(WORK, "submission"))
    elif MODE == "hostile":
        os.symlink("/etc/passwd", os.path.join(WORK, "submission", "passwd.txt"))
    elif MODE == "background":
        subprocess.Popen(
            ["sleep", "3600"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True
        )
    elif MODE == "sleep":
        subprocess.Popen(
            ["sleep", "3600"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, start_new_session=True
        )
        emit({"type": "sleeping"})
        while True:
            time.sleep(60)
    elif MODE == "crash":
        emit({"type": "crash"})
        sys.exit(3)
    emit({"type": "done"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
