"""Controller subprocess host for the cb-ctrl/0.1 protocol."""

from __future__ import annotations

import argparse
import importlib.abc
import inspect
import json
import os
import sys
from pathlib import Path

from .submission import import_controller
from .submission import manifest as _manifest
from .types import Observation, StaticInfo

PROTOCOL = "cb-ctrl/0.1"
SDK_NAME = "conveyorbench-sdk 0.1.0"


class _ImageImports(importlib.abc.MetaPathFinder):
    """Local fidelity check, not a security boundary against hostile Python."""

    def __init__(self, submission):
        self.allowed = set(sys.stdlib_module_names) | {"numpy", "networkx", "conveyorbench"}
        for path in sorted(submission.iterdir()):
            if path.suffix == ".py":
                self.allowed.add(path.stem)
            elif path.is_dir():
                # Python also imports namespace packages without __init__.py.
                self.allowed.add(path.name)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in self.allowed:
            raise ModuleNotFoundError(
                f"{fullname!r} is not available in the ConveyorBench controller image "
                "(allowed: stdlib, numpy, networkx, conveyorbench, submission modules)",
                name=fullname,
            )


def _send(stream, value: dict) -> None:
    stream.write(json.dumps(value, separators=(",", ":"), ensure_ascii=False) + "\n")
    stream.flush()


def _actions_to_wire(actions) -> list:
    result = []
    for action in actions:
        if isinstance(action, dict):
            result.append(action)
        else:
            result.append(action.to_wire())
    return result


def _move_fd(fd: int, target: int) -> None:
    if fd != target:
        os.dup2(target_fd := fd, target)
        os.close(target_fd)


def _enter_stdio_mode() -> None:
    """Docker mode (spec 07 section 3.2): the protocol arrives on stdin/stdout.

    Duplicate fds 0/1 for the protocol, then point fd 1 at stderr and fd 0 at
    /dev/null. This runs BEFORE any user code is imported, so even C-level
    writes to stdout become logs and reads of stdin see EOF. The protocol
    copies are then pinned at fds 3/4, as in the local fd-based transport.
    """
    proto_in = os.dup(0)
    proto_out = os.dup(1)
    os.dup2(2, 1)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    if proto_out == 3:
        proto_out = os.dup(proto_out)
        os.close(3)
    _move_fd(proto_in, 3)
    _move_fd(proto_out, 4)
    os.environ["CB_PROTO_IN"] = "3"
    os.environ["CB_PROTO_OUT"] = "4"


def serve(submission: Path, *, stdio: bool = False, local_imports: bool = False) -> int:
    if stdio:
        _enter_stdio_mode()
    manifest = _manifest(submission)

    # Duplicate the dedicated protocol descriptors before user code can run or
    # stdout can be redirected. The originals intentionally remain available as
    # fd 3/4, as specified by the language-neutral protocol.
    protocol_in = os.fdopen(os.dup(int(os.environ.get("CB_PROTO_IN", "3"))), "r", encoding="utf-8")
    protocol_out = os.fdopen(
        os.dup(int(os.environ.get("CB_PROTO_OUT", "4"))),
        "w",
        encoding="utf-8",
        buffering=1,
    )
    sys.stdout = sys.stderr

    if local_imports:
        sys.meta_path.insert(0, _ImageImports(submission))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(submission))
    controller_cls = import_controller(submission, manifest["entry"])
    if local_imports:
        # Check the original entry here: a probe outside /tmp would be hidden
        # by the per-episode tmpfs. Keep these diagnostics in the child host.
        if not inspect.isclass(controller_cls):
            raise TypeError("entry must be a class")
        for method in ("reset", "step"):
            if not callable(getattr(controller_cls, method, None)):
                raise TypeError("entry class must define callable " + method)
    controller = controller_cls()

    for line in protocol_in:
        message = json.loads(line)
        message_type = message.get("type")
        if message_type == "reset":
            controller.reset(StaticInfo.from_wire(message["static"]))
            _send(
                protocol_out,
                {"type": "ready", "protocol": PROTOCOL, "sdk": SDK_NAME, "name": manifest["name"]},
            )
        elif message_type == "step":
            actions = _actions_to_wire(controller.step(Observation.from_wire(message["obs"])))
            _send(protocol_out, {"type": "actions", "tick": message["tick"], "actions": actions})
        elif message_type == "end":
            return 0
        else:
            raise ValueError(f"unexpected protocol message type: {message_type!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", required=True, type=Path)
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="protocol on stdin/stdout (Docker mode); fd 1 becomes stderr and fd 0 /dev/null for user code",
    )
    parser.add_argument(
        "--local-imports", action="store_true", help="enforce evaluation image import allowlist"
    )
    args = parser.parse_args(argv)
    submission = args.submission.resolve()
    # The runner owns cwd/HOME/TMPDIR so SIGKILL cannot leak host-owned dirs.
    # Docker owns its /tmp mount and removes it with the container.
    return serve(submission, stdio=args.stdio, local_imports=args.local_imports)


if __name__ == "__main__":
    raise SystemExit(main())
