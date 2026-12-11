"""Assemble the agent-facing `/work` template from the repository (task/README.md assembly table),
hash it, substitute the budget, and produce the opening prompt (spec 06 §3.2)."""

import hashlib
import os
import re
import shutil
from pathlib import Path

OPENING_PROMPT = (
    "You are working in /work. Read /work/TASK.md and complete the task it describes.\n"
    "Your final controller must be in /work/submission and must pass `cb check /work/submission`.\n"
    "You have {BUDGET_MINUTES} minutes of wall-clock time. Work autonomously; nobody will answer questions.\n"
)
PLACEHOLDER = "{BUDGET_MINUTES}"
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".cursorrules", "codex.md", "CODEX.md")
TEMPLATE_LABEL = "org.conveyorbench.task_pack_sha256"


class PackError(ValueError):
    pass


def _copy_file(source, target):
    if source.is_symlink() or not source.is_file():
        raise PackError(f"not a regular file: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    os.chmod(target, 0o644)


def _copy_tree_files(source, target, *, suffixes=None):
    for path in sorted(source.rglob("*")):
        if path.is_dir() or "__pycache__" in path.parts:
            continue
        if suffixes is not None and path.suffix not in suffixes:
            continue
        _copy_file(path, target / path.relative_to(source))


def assemble(repo_root, out_dir):
    """Build the `/work` template (before budget substitution). Fails on any missing source."""
    repo = Path(repo_root)
    out = Path(out_dir)
    if out.exists():
        raise PackError("output directory already exists")
    task = repo / "task"
    out.mkdir(parents=True, mode=0o755)
    _copy_file(task / "TASK.md", out / "TASK.md")
    _copy_file(task / "CANARY", out / "CANARY")
    for name in ("rules.md", "api.md", "glossary.md"):
        _copy_file(task / "docs" / name, out / "docs" / name)
    dev = repo / "scenarios" / "dev"
    scenarios = sorted(p for p in dev.glob("*.json") if p.is_file())
    if not scenarios:
        raise PackError("no dev scenarios")
    for path in scenarios:
        _copy_file(path, out / "scenarios" / "dev" / path.name)
    _copy_file(dev / "MANIFEST.sha256", out / "scenarios" / "dev" / "MANIFEST.sha256")
    baselines = repo / "packages" / "conveyorbench" / "src" / "conveyorbench" / "baselines"
    for name in ("noop", "naive"):
        _copy_tree_files(
            baselines / name, out / "baselines" / name, suffixes={".py", ".toml", ".json", ".txt", ".md"}
        )
    _copy_tree_files(task / "submission", out / "submission")
    verify_template(out)
    return out


def verify_template(template):
    """Assembly rules (spec 06 §3.1): no bytecode, no harness instruction files, no private material."""
    root = Path(template)
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise PackError(f"symlink in template: {rel}")
        if path.name == "__pycache__" or path.suffix == ".pyc":
            raise PackError(f"bytecode in template: {rel}")
        if path.name in INSTRUCTION_FILES:
            raise PackError(f"harness instruction file in template: {rel}")
        if path.name == ".git":
            raise PackError("git metadata in template")
    for required in (
        "TASK.md",
        "CANARY",
        "docs/rules.md",
        "docs/api.md",
        "docs/glossary.md",
        "scenarios/dev/MANIFEST.sha256",
        "baselines/noop/SUBMISSION.toml",
        "baselines/naive/SUBMISSION.toml",
        "submission/SUBMISSION.toml",
        "submission/controller.py",
    ):
        if not (root / required).is_file():
            raise PackError(f"missing from template: {required}")
    text = (root / "TASK.md").read_text(encoding="utf-8")
    if PLACEHOLDER not in text:
        raise PackError("TASK.md lacks the budget placeholder")


def pack_listing(template):
    """Sorted (posix path, sha256, size) of every regular file."""
    root = Path(template)
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            continue
        if path.is_symlink() or not path.is_file():
            raise PackError(f"not a regular file: {path}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append((path.relative_to(root).as_posix(), digest, path.stat().st_size))
    rows.sort()
    return rows


def pack_hash(template):
    """sha256 over `"<sha256>  <path>\\n"` lines, sorted by path; plus file count and total bytes."""
    rows = pack_listing(template)
    digest = hashlib.sha256()
    for path, sha, _ in rows:
        digest.update(f"{sha}  {path}\n".encode())
    return digest.hexdigest(), len(rows), sum(size for _, _, size in rows)


def substitute_budget(template, minutes):
    """Replace the placeholder in TASK.md only; returns the number of substitutions."""
    if type(minutes) is not int or minutes <= 0:
        raise PackError("budget minutes must be a positive integer")
    path = Path(template) / "TASK.md"
    text = path.read_text(encoding="utf-8")
    count = text.count(PLACEHOLDER)
    if not count:
        raise PackError("TASK.md has no budget placeholder")
    path.write_text(text.replace(PLACEHOLDER, str(minutes)), encoding="utf-8")
    return count


def opening_prompt(minutes):
    if type(minutes) is not int or minutes <= 0:
        raise PackError("budget minutes must be a positive integer")
    return OPENING_PROMPT.replace(PLACEHOLDER, str(minutes))


def canary_line(template):
    text = (Path(template) / "CANARY").read_text(encoding="utf-8")
    if not re.fullmatch(r"ConveyorBench canary GUID [0-9a-f-]{36}\. .*\n", text):
        raise PackError("CANARY content is not the canary line")
    return text


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(prog="python -m cb_harness.attempt.taskpack")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("assemble", help="copy the /work template out of a repository checkout")
    build.add_argument("--repo", required=True)
    build.add_argument("--out", required=True)
    digest = sub.add_parser("hash", help="print the pack hash of a template directory")
    digest.add_argument("template")
    digest.add_argument("--budget-minutes", type=int, help="hash as substituted for this budget")
    args = parser.parse_args(argv)
    if args.command == "assemble":
        out = assemble(args.repo, args.out)
        sha, files, size = pack_hash(out)
        print(f"{sha} {files} {size}")
        return 0
    template = Path(args.template)
    if args.budget_minutes:
        import tempfile

        with tempfile.TemporaryDirectory(prefix="cb-pack-") as stage:
            copy = Path(stage) / "work"
            shutil.copytree(template, copy, symlinks=True)
            substitute_budget(copy, args.budget_minutes)
            sha, files, size = pack_hash(copy)
    else:
        sha, files, size = pack_hash(template)
    print(f"{sha} {files} {size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
