"""Pre-submission diagnostics using the runner's best-effort local mode."""

from __future__ import annotations

import ast
import io
import sys
import tempfile
import tokenize
from contextlib import redirect_stderr
from pathlib import Path

from conveyorbench.runner import run_episode
from conveyorbench.sdk.host import _ImageImports
from conveyorbench.sdk.submission import (
    SubmissionRejected,
    copy_submission,
    open_source,
    validate_submission,
)

from .text import safe_text


class CheckInputError(ValueError):
    """A parser resource limit, rather than a failed controller smoke test."""


CHECK_DISCLOSURE = (
    "Local execution is not a sandbox. "
    "cb check executes the submission's code with the caller's file access in local subprocesses; "
    "it must not be used on untrusted code."
)


def inspect_submission(directory: Path):
    """Use exactly the importer's file and manifest policy."""
    try:
        entries, manifest = validate_submission(directory)
    except (RecursionError, MemoryError) as error:
        raise CheckInputError("SUBMISSION.toml: TOML nesting exceeds parser resource limits") from error
    except SubmissionRejected as error:
        if "__pycache__" in str(error) or ".pyc" in str(error):
            raise ValueError(
                f"{error}; remove __pycache__ directories and .pyc files before submitting"
            ) from error
        raise
    _check_imports(directory, entries)
    return manifest, entries


def _check_imports(directory: Path, entries) -> None:
    # Use the host's image allowlist for static diagnostics, including unused modules.
    allowed = _ImageImports(directory).allowed
    for entry in sorted(entries, key=lambda e: e.path):
        if not entry.path.endswith(".py"):
            continue
        try:
            with open_source(directory, entry) as source:
                data = source.read(entry.size + 1)
            encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
            tree = ast.parse(data.decode(encoding), filename=entry.path)
        except (RecursionError, MemoryError) as error:
            raise CheckInputError(
                f"{entry.path}: Python expression exceeds parser resource limits"
            ) from error
        except (SyntaxError, UnicodeError) as error:
            raise ValueError(f"invalid Python in {entry.path}: {error}") from error
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                modules = [node.module]
            for module in modules:
                if module.split(".")[0] not in allowed:
                    raise ValueError(
                        f"import allowlist: {entry.path}:{node.lineno}: {module!r}; "
                        "allowed: stdlib, conveyorbench, local modules, numpy, networkx"
                    )


def check_submission(directory: Path) -> int:
    print(CHECK_DISCLOSURE, flush=True)
    try:
        _manifest, entries = inspect_submission(directory)
        with tempfile.TemporaryDirectory(prefix="cb-check-") as temporary:
            copied = copy_submission(directory, Path(temporary) / "submission", entries=entries)
            scenario = Path(__file__).with_name("smoke.json")
            previous = None
            warned = False
            for phase in ("protocol", "determinism"):
                with redirect_stderr(sys.stdout):
                    result = run_episode(scenario, copied, mode="subprocess")
                if not result.network_namespace and not warned:
                    print("WARNING: network namespace unavailable; local execution has host network access.")
                    warned = True
                if result.status != "OK":
                    detail = result.log_tail.strip().splitlines()
                    raise ValueError(
                        f"{phase} smoke test: {result.status}; {detail[-1] if detail else result.detail}"
                    )
                if previous is not None and previous != result.summary["fingerprint"]:
                    raise ValueError("determinism smoke test: fingerprints differ")
                previous = result.summary["fingerprint"]
                print(
                    "Protocol: PASS" if phase == "protocol" else f"Determinism: PASS; fingerprint={previous}"
                )
        print(f"Submission: PASS ({len(entries)} files)")
        return 0
    except CheckInputError as error:
        print(f"cb check: {safe_text(error)}", file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError) as error:
        print(f"cb check: {safe_text(error)}", file=sys.stderr)
        return 1
