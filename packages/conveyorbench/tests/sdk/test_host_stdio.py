"""--stdio host mode: protocol on duplicated stdin/stdout, user stdout becomes a log (spec 07 section 3.2)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parents[1]
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))
from runner.fakes import observation, static_info

LIMITS = {
    "reset_ms": 1000,
    "step_ms": 500,
    "episode_ms": 5000,
    "max_actions_per_tick": 100,
    "memory_mb": 1024,
}


def submission(tmp_path: Path, body: str) -> Path:
    directory = tmp_path / "sub"
    directory.mkdir()
    (directory / "SUBMISSION.toml").write_text(
        'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\n'
        'entry = "controller:TestController"\nname = "stdio-test"\n'
    )
    (directory / "controller.py").write_text(textwrap.dedent(body))
    return directory


def run_stdio(directory: Path, messages: list[dict], *, module="conveyorbench.sdk.host") -> tuple[list[dict], bytes, int]:
    payload = b"".join(json.dumps(m, separators=(",", ":")).encode() + b"\n" for m in messages)
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    env.pop("CB_PROTO_IN", None)
    env.pop("CB_PROTO_OUT", None)
    proc = subprocess.run(
        [sys.executable, "-m", module, "--submission", str(directory), "--stdio"],
        input=payload,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return lines, proc.stderr, proc.returncode


@pytest.mark.parametrize("module", ["conveyorbench.sdk.host", "conveyorbench.sdk.container"])
def test_stdio_user_writes_to_fd1_become_logs(tmp_path: Path, module: str) -> None:
    directory = submission(
        tmp_path,
        """
        import os, sys
        from conveyorbench.sdk import Controller, ops
        os.write(1, b'RAW-AT-IMPORT\\n')
        print('PRINT-AT-IMPORT')

        class TestController(Controller):
            def reset(self, info):
                os.write(1, b'RAW-AT-RESET\\n')
                sys.stdout.write('PRINT-AT-RESET\\n')

            def step(self, obs):
                os.write(1, b'{"type":"actions","tick":999,"actions":[]}\\n')
                print('{"type":"ready"}')
                got = os.read(0, 16)
                return [ops.Note(f"stdin={len(got)}")]
        """,
    )
    messages = [
        {
            "type": "reset",
            "protocol": "cb-ctrl/0.1",
            "task": "sorthub",
            "task_version": "0.1.0",
            "rules_version": "0.1.0",
            "static": static_info(LIMITS),
        },
        {"type": "step", "tick": 0, "obs": observation(0)},
        {"type": "end", "reason": "horizon", "tick": 1},
    ]
    lines, stderr, code = run_stdio(directory, messages, module=module)

    assert code == 0, stderr
    assert [line["type"] for line in lines] == ["ready", "actions"], (lines, stderr)
    assert lines[0]["protocol"] == "cb-ctrl/0.1"
    # fd 0 is /dev/null for user code: the controller read EOF rather than the protocol stream.
    assert lines[1] == {"type": "actions", "tick": 0, "actions": [{"op": "note", "text": "stdin=0"}]}
    for marker in (b"RAW-AT-IMPORT", b"PRINT-AT-IMPORT", b"RAW-AT-RESET", b"PRINT-AT-RESET", b'"tick":999'):
        assert marker in stderr, (marker, stderr)


def test_stdio_protocol_fds_are_also_3_and_4(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        import os
        from conveyorbench.sdk import Controller

        class TestController(Controller):
            def reset(self, info):
                os.write(4, b'not-json\\n')
        """,
    )
    messages = [
        {
            "type": "reset",
            "protocol": "cb-ctrl/0.1",
            "task": "sorthub",
            "task_version": "0.1.0",
            "rules_version": "0.1.0",
            "static": static_info(LIMITS),
        },
        {"type": "end", "reason": "horizon", "tick": 0},
    ]
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    payload = b"".join(json.dumps(m, separators=(",", ":")).encode() + b"\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-m", "conveyorbench.sdk.host", "--submission", str(directory), "--stdio"],
        input=payload,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.stdout.startswith(b"not-json\n"), (proc.stdout, proc.stderr)


def test_stdio_requires_no_proto_env(tmp_path: Path) -> None:
    directory = submission(
        tmp_path,
        """
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            pass
        """,
    )
    messages = [
        {
            "type": "reset",
            "protocol": "cb-ctrl/0.1",
            "task": "sorthub",
            "task_version": "0.1.0",
            "rules_version": "0.1.0",
            "static": static_info(LIMITS),
        },
        {"type": "end", "reason": "horizon", "tick": 0},
    ]
    env = {**os.environ, "CB_PROTO_IN": "7", "CB_PROTO_OUT": "8", "PYTHONUNBUFFERED": "1"}
    payload = b"".join(json.dumps(m, separators=(",", ":")).encode() + b"\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-m", "conveyorbench.sdk.host", "--submission", str(directory), "--stdio"],
        input=payload,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.splitlines()[0])["type"] == "ready"
