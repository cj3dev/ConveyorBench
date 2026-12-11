"""Static submission policy shared by local checks, host and clean-room import.

Only file inspection lives here; no submission code is executed by validation.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import os
import re
import stat
import sys
import tomllib
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_IDENT = r"[A-Za-z_][A-Za-z_0-9]*"
_ENTRY = re.compile(rf"{_IDENT}(?:\.{_IDENT})*:{_IDENT}\Z")
MANIFEST = "SUBMISSION.toml"
_CHUNK = 65536

PROTOCOL = "cb-ctrl/0.1"
ALLOWED_EXTENSIONS = frozenset({".py", ".json", ".toml", ".txt", ".md"})
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_FILES = 2000
MAX_DEPTH = 12
MAX_MANIFEST_BYTES = 64 * 1024


def display_name(name: str) -> str:
    """One bounded printable-ASCII representation for all displayed identities."""
    return "".join(c if 32 <= ord(c) <= 126 else "?" for c in name[:200]) or "anonymous"


class SubmissionRejected(ValueError):
    """The submission violates an import rule. ``reason`` is a stable machine-readable code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass(frozen=True, slots=True)
class _Entry:
    path: str  # relative POSIX path
    size: int
    source: object  # tarfile.TarInfo or Path
    identity: tuple | None = None


def _check_name(raw: str) -> str:
    """Validate one archive path and return it in canonical relative POSIX form."""
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError as error:
        raise SubmissionRejected("bad_name", "path is not valid UTF-8") from error
    if any(unicodedata.category(c) == "Cc" for c in raw):
        raise SubmissionRejected("bad_name", "path contains control characters")
    if "\\" in raw:
        raise SubmissionRejected("bad_name", f"path contains a backslash: {raw!r}")
    if raw.startswith("/"):
        raise SubmissionRejected("absolute_path", raw)
    pure = PurePosixPath(raw)
    if pure.is_absolute() or pure.anchor:
        raise SubmissionRejected("absolute_path", raw)
    parts = pure.parts
    if not parts:
        raise SubmissionRejected("bad_name", "empty path")
    if ".." in parts:
        raise SubmissionRejected("parent_reference", raw)
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{n}" for n in range(1, 10)),
        *(f"LPT{n}" for n in range(1, 10)),
    }
    if any(
        part.split(".")[0].upper() in reserved or ":" in part or part.endswith((".", " ")) for part in parts
    ):
        raise SubmissionRejected("bad_name", f"reserved submission name: {raw!r}")
    if any(part == "." for part in parts):
        raise SubmissionRejected("bad_name", f"path contains '.': {raw!r}")
    if len(parts) > MAX_DEPTH:
        raise SubmissionRejected("depth", f"{raw!r} has {len(parts)} components (max {MAX_DEPTH})")
    return "/".join(parts)


def _normalize(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _check_collisions(files: list[str], directories=()) -> None:
    seen_exact: set[str] = set()
    keys: dict[str, tuple[str, str]] = {}
    for path in files:
        if path in seen_exact:
            raise SubmissionRejected("duplicate_name", path)
        seen_exact.add(path)
    for path, final_kind in [(p, "file") for p in files] + [(p, "dir") for p in directories]:
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            kind = final_kind if depth == len(parts) else "dir"
            key = _normalize(prefix)
            previous = keys.get(key)
            if previous is None:
                keys[key] = (kind, prefix)
                continue
            if previous == (kind, prefix):
                continue
            if previous[0] == "dir" and kind == "dir" and previous[1] == prefix:
                continue
            if previous[1] == prefix:
                raise SubmissionRejected("path_conflict", f"{prefix!r} is both a file and a directory")
            raise SubmissionRejected(
                "name_collision", f"{previous[1]!r} and {prefix!r} collide after NFC + casefold"
            )


def _check_extension(path: str) -> None:
    suffix = PurePosixPath(path).suffix
    if suffix not in ALLOWED_EXTENSIONS:
        raise SubmissionRejected("extension", f"{path!r} (allowed: {' '.join(sorted(ALLOWED_EXTENSIONS))})")


def _check_limits(entries: list[_Entry]) -> None:
    if len(entries) > MAX_FILES:
        raise SubmissionRejected("too_many_files", f"{len(entries)} files (max {MAX_FILES})")
    total = sum(entry.size for entry in entries)
    if total > MAX_TOTAL_BYTES:
        raise SubmissionRejected("total_size", f"{total} bytes (max {MAX_TOTAL_BYTES})")


def _parse_manifest(data: bytes) -> dict:
    if len(data) > MAX_MANIFEST_BYTES:
        raise SubmissionRejected("manifest_size", "SUBMISSION.toml exceeds 64 KiB")
    try:
        value = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SubmissionRejected("manifest_invalid", f"{MANIFEST} is not valid TOML: {error}") from error
    if value.get("api") != PROTOCOL:
        raise SubmissionRejected("manifest_api", f"api must be {PROTOCOL!r}, got {value.get('api')!r}")
    for key, wanted in (("task", "sorthub"), ("language", "python")):
        if value.get(key) != wanted:
            raise SubmissionRejected("manifest_field", f"{key} must be {wanted!r}, got {value.get(key)!r}")
    entry = value.get("entry")
    if not isinstance(entry, str) or _ENTRY.fullmatch(entry) is None:
        raise SubmissionRejected("manifest_field", "entry must be 'module:Class'")
    if not isinstance(value.get("name"), str):
        raise SubmissionRejected("manifest_field", "name must be a string")
    value["name"] = display_name(value["name"])
    return value


def _enumerate_dir(src: Path) -> tuple[list[_Entry], bytes]:
    if src.is_symlink():
        raise SubmissionRejected("symlink", str(src))
    entries: list[_Entry] = []
    count = 0
    total = 0
    directories = []
    for root, dirs, names in os.walk(src, followlinks=False):
        root_path = Path(root)
        dirs.sort()
        names.sort()
        for name in list(dirs):
            full = root_path / name
            if full.is_symlink():
                raise SubmissionRejected("symlink", str(full.relative_to(src)))
            directories.append(_check_name(full.relative_to(src).as_posix()))
        for name in names:
            full = root_path / name
            info = os.lstat(full)
            rel = full.relative_to(src).as_posix()
            mode = info.st_mode
            if stat.S_ISLNK(mode):
                raise SubmissionRejected("symlink", rel)
            if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
                raise SubmissionRejected("device", rel)
            if stat.S_ISFIFO(mode):
                raise SubmissionRejected("fifo", rel)
            if stat.S_ISSOCK(mode):
                raise SubmissionRejected("socket", rel)
            if not stat.S_ISREG(mode):
                raise SubmissionRejected("not_regular", rel)
            if info.st_nlink > 1:
                raise SubmissionRejected("hardlink", rel)
            path = _check_name(rel)
            _check_extension(path)
            count += 1
            if count > MAX_FILES:
                raise SubmissionRejected("too_many_files", f"more than {MAX_FILES} files")
            total += info.st_size
            if total > MAX_TOTAL_BYTES:
                raise SubmissionRejected("total_size", "submission exceeds 5 MiB")
            entries.append(_Entry(path, info.st_size, full, _identity(info)))
    _check_collisions([e.path for e in entries], directories)
    manifest = _finish_enumeration(entries)
    with open_source(src, manifest) as stream:
        data = stream.read(manifest.size + 1)
    if len(data) != manifest.size:
        raise SubmissionRejected("source_changed", "manifest changed size during import")
    return entries, data


def _finish_enumeration(entries: list[_Entry]) -> _Entry:
    _check_limits(entries)
    _check_collisions([entry.path for entry in entries])
    for entry in entries:
        if entry.path == MANIFEST:
            if entry.size > MAX_MANIFEST_BYTES:
                raise SubmissionRejected("manifest_size", "SUBMISSION.toml exceeds 64 KiB")
            return entry
    raise SubmissionRejected("missing_manifest", f"{MANIFEST} must be at the archive root")


def _copy_bounded(reader, fd: int, expected: int, budget: list[int]) -> None:
    remaining = expected
    while remaining > 0:
        chunk = reader.read(min(_CHUNK, remaining))
        if not chunk:
            raise SubmissionRejected("archive_format", "file shorter than its declared size")
        budget[0] -= len(chunk)
        if budget[0] < 0:
            raise SubmissionRejected("total_size", f"more than {MAX_TOTAL_BYTES} bytes while extracting")
        view = memoryview(chunk)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        remaining -= len(chunk)
    if reader.read(1):
        raise SubmissionRejected("total_size", "file longer than its declared size")


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def open_source(root: Path, entry):
    """Walk each ancestor with O_NOFOLLOW, then verify the enumerated inode."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        parts = entry.path.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = child
        source = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(source, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SubmissionRejected("not_regular", entry.path)
            if entry.identity is not None and _identity(info) != entry.identity:
                raise SubmissionRejected("source_changed", f"{entry.path} changed during copy")
            yield stream
            if entry.identity is not None and _identity(os.fstat(stream.fileno())) != entry.identity:
                raise SubmissionRejected("source_changed", f"{entry.path} changed during copy")
    finally:
        os.close(fd)


def validate_submission(submission: str | Path):
    """Return (enumerated files, parsed manifest), or raise SubmissionRejected."""
    root = Path(submission).absolute()
    entries, data = _enumerate_dir(root)
    return entries, _parse_manifest(data)


def copy_submission(submission: str | Path, dest: str | Path, *, entries=None):
    """Copy a validated tree to a fresh destination with identity/byte checks."""
    root, target = Path(submission).absolute(), Path(dest)
    if entries is None:
        entries, _ = validate_submission(root)
    target.mkdir(mode=0o755)
    budget = [MAX_TOTAL_BYTES]
    for entry in sorted(entries, key=lambda e: e.path):
        path = target / entry.path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            with open_source(root, entry) as stream:
                _copy_bounded(stream, fd, entry.size, budget)
        finally:
            os.close(fd)
    return target


def entry_spec(submission: Path, entry: str):
    if not isinstance(entry, str) or _ENTRY.fullmatch(entry) is None:
        raise ValueError("SUBMISSION.toml entry must be dotted module:Class identifiers")
    root = submission.resolve()
    search = [str(root)]
    spec = None
    components = entry.split(":")[0].split(".")
    for index in range(len(components)):
        name = ".".join(components[: index + 1])
        spec = importlib.machinery.PathFinder.find_spec(name, search)
        if spec is None or spec.origin is None or not Path(spec.origin).resolve().is_relative_to(root):
            raise ValueError("entry module must originate inside the submission directory")
        if index < len(components) - 1:
            search = list(spec.submodule_search_locations or ())
            if not search or any(not Path(p).resolve().is_relative_to(root) for p in search):
                raise ValueError("entry package must originate inside the submission directory")
    return spec


def manifest(submission: Path) -> dict:
    _, value = validate_submission(submission)
    entry_spec(submission, value["entry"])
    return value


def import_controller(submission: Path, entry: str):
    entry_spec(submission, entry)
    module_name, class_name = entry.split(":")
    # Never reuse a module with the entry's name from outside the submission.
    root_name = module_name.split(".")[0]
    for name in list(sys.modules):
        if name == root_name or name.startswith(root_name + "."):
            del sys.modules[name]
    importlib.invalidate_caches()
    module = importlib.import_module(module_name)
    origin = getattr(module, "__file__", None)
    if origin is None or not Path(origin).resolve().is_relative_to(submission.resolve()):
        raise ValueError("entry module must originate inside the submission directory")
    return getattr(module, class_name)
