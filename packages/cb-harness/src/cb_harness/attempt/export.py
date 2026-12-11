"""Safe import of the untrusted `/work/submission` export: bounded tar stream, regular files
only, validated relative names, bytecode stripped, canonical tar identical to the clean-room
importer's (`cb_eval.importer._canonical_tar`: sorted paths, mtime 0, uid/gid 0, mode 0644,
GNU format, regular files, no pax user data). Nothing here follows a symlink or executes
submission content."""

import io
import os
import tarfile
import unicodedata
from pathlib import Path, PurePosixPath

# Mirrors conveyorbench.sdk.submission; kept literal so this package stays stdlib-only.
ALLOWED_EXTENSIONS = frozenset({".py", ".json", ".toml", ".txt", ".md"})
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_FILES = 2000
MAX_DEPTH = 12
MANIFEST = "SUBMISSION.toml"
DEFAULT_EXPORT_MAX_BYTES = 64 * 1024 * 1024
REGULAR = (tarfile.REGTYPE, tarfile.AREGTYPE)
_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{n}" for n in range(1, 10)),
    *(f"LPT{n}" for n in range(1, 10)),
}


class ExportRejected(ValueError):
    """`reason` is a stable machine-readable code; `detail` never contains file contents."""

    def __init__(self, reason, detail=""):
        self.reason, self.detail = reason, detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


def read_bounded(stream, max_bytes):
    """Read a byte stream up to max_bytes; raise ExportRejected past the bound."""
    chunks, total = [], 0
    while True:
        chunk = stream.read(min(1 << 16, max_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ExportRejected("export_too_large", f"more than {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def check_name(raw):
    """Validate one relative POSIX path the way the SDK importer does."""
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ExportRejected("bad_name", "path is not valid UTF-8") from error
    if any(unicodedata.category(c) == "Cc" for c in raw):
        raise ExportRejected("bad_name", "path contains control characters")
    if "\\" in raw:
        raise ExportRejected("bad_name", "path contains a backslash")
    pure = PurePosixPath(raw)
    if raw.startswith("/") or pure.is_absolute() or pure.anchor:
        raise ExportRejected("absolute_path", "absolute path")
    parts = pure.parts
    if not parts:
        raise ExportRejected("bad_name", "empty path")
    if ".." in parts:
        raise ExportRejected("parent_reference", "parent reference")
    if any(part == "." for part in parts):
        raise ExportRejected("bad_name", "path contains '.'")
    if any(
        part.split(".")[0].upper() in _RESERVED or ":" in part or part.endswith((".", " ")) for part in parts
    ):
        raise ExportRejected("bad_name", "reserved name")
    if len(parts) > MAX_DEPTH:
        raise ExportRejected("depth", f"{len(parts)} components (max {MAX_DEPTH})")
    return "/".join(parts)


def _strip_prefix(name, prefix):
    if name == prefix or name == prefix + "/":
        return ""
    if name.startswith(prefix + "/"):
        return name[len(prefix) + 1 :]
    return None


def parse_submission_tar(data, *, prefix="submission", max_files=MAX_FILES, max_total=MAX_TOTAL_BYTES):
    """Return sorted [(relative path, bytes)] from a tar produced by `tar -C /work -cf - submission`.

    Rejects every non-regular member (symlinks, hard links, devices, fifos), names outside the
    prefix, unsafe names, disallowed extensions, too many files or bytes. `__pycache__`
    directories and `.pyc` files are dropped (TASK.md step 6: the harness removes them).
    """
    files = {}
    total = 0
    try:
        with tarfile.open(
            fileobj=io.BytesIO(data), mode="r:", format=tarfile.GNU_FORMAT, encoding="utf-8"
        ) as archive:
            count = 0
            while True:
                try:
                    member = archive.next()
                except (tarfile.TarError, ValueError, EOFError) as error:
                    raise ExportRejected("bad_archive", type(error).__name__) from None
                if member is None:
                    break
                count += 1
                if count > max_files * 2 + 16:
                    raise ExportRejected("too_many_files", "too many archive entries")
                relative = _strip_prefix(member.name, prefix)
                if relative is None:
                    raise ExportRejected("outside_prefix", "entry outside the submission directory")
                if member.isdir():
                    if relative:
                        check_name(relative)
                    continue
                if member.type not in REGULAR:
                    kind = {
                        tarfile.SYMTYPE: "symlink",
                        tarfile.LNKTYPE: "hardlink",
                        tarfile.CHRTYPE: "device",
                        tarfile.BLKTYPE: "device",
                        tarfile.FIFOTYPE: "fifo",
                    }.get(member.type, "not_regular")
                    raise ExportRejected(kind, "non-regular entry")
                if member.linkname or member.sparse:
                    raise ExportRejected("not_regular", "link name or sparse data")
                path = check_name(relative)
                parts = path.split("/")
                if "__pycache__" in parts or path.endswith(".pyc"):
                    continue
                if PurePosixPath(path).suffix not in ALLOWED_EXTENSIONS:
                    raise ExportRejected("extension", "disallowed extension")
                if path in files:
                    raise ExportRejected("duplicate_name", "duplicate entry")
                if len(files) >= max_files:
                    raise ExportRejected("too_many_files", f"more than {max_files} files")
                if member.size < 0 or member.size > max_total:
                    raise ExportRejected("total_size", "entry larger than the total bound")
                total += member.size
                if total > max_total:
                    raise ExportRejected("total_size", f"more than {max_total} bytes")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ExportRejected("not_regular", "unreadable entry")
                with stream:
                    content = stream.read(member.size + 1)
                if len(content) != member.size:
                    raise ExportRejected("bad_archive", "truncated entry")
                files[path] = content
    except tarfile.TarError as error:
        raise ExportRejected("bad_archive", type(error).__name__) from None
    if MANIFEST not in files:
        raise ExportRejected("missing_manifest", MANIFEST)
    return sorted(files.items())


def canonical_tar(files):
    """Byte-identical to cb_eval.importer._canonical_tar for the same file set."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT, encoding="utf-8") as archive:
        for path, content in sorted(files):
            info = tarfile.TarInfo(name=path)
            info.size = len(content)
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o644
            info.type = tarfile.REGTYPE
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def write_submission_dir(files, dest):
    """Materialise regular files (0644) under a fresh directory tree; never follows symlinks."""
    root = Path(dest)
    root.mkdir(parents=True, mode=0o755)
    for path, content in sorted(files):
        target = root / path
        for ancestor in reversed(target.relative_to(root).parents):
            full = root / ancestor
            if full != root and not full.is_dir():
                os.mkdir(full, 0o755)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
    return root


# --- frozen snapshot through /proc/<init pid>/root -------------------------------------------------


def _open_dir_at(dir_fd, name):
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    except PermissionError:
        # The agent owns these modes: an unreadable directory is its choice, not a host fault.
        raise ExportRejected("unreadable", name) from None


def _open_file_at(dir_fd, name):
    try:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except PermissionError:
        raise ExportRejected("unreadable", name) from None


def _stat_at(dir_fd, name):
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except PermissionError:
        raise ExportRejected("unreadable", name) from None


def open_container_root(init_pid):
    """O_PATH handle on a (paused) container's root filesystem as seen by its init process."""
    return os.open(f"/proc/{int(init_pid)}/root", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)


def read_file_at(root_fd, parts, max_bytes):
    """Read one regular file by walking directories with O_NOFOLLOW; None when absent.

    Raises ExportRejected for a symlink anywhere on the path, a non-regular file, or more than
    max_bytes. Nothing in the container runs while this reads (the container is paused).
    """
    import stat as _stat

    fds = []
    try:
        current = root_fd
        for name in parts[:-1]:
            try:
                current = _open_dir_at(current, name)
            except FileNotFoundError:
                return None
            except OSError as error:
                raise ExportRejected("symlink" if error.errno in (40, 20) else "not_regular", name) from None
            fds.append(current)
        try:
            info = _stat_at(current, parts[-1])
        except FileNotFoundError:
            return None
        if _stat.S_ISLNK(info.st_mode):
            raise ExportRejected("symlink", parts[-1])
        if not _stat.S_ISREG(info.st_mode):
            raise ExportRejected("not_regular", parts[-1])
        if info.st_size > max_bytes:
            raise ExportRejected("export_too_large", parts[-1])
        fd = _open_file_at(current, parts[-1])
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ExportRejected("export_too_large", parts[-1])
        return data
    finally:
        for fd in reversed(fds):
            os.close(fd)


def snapshot_submission(
    root_fd, parts=("work", "submission"), *, max_files=MAX_FILES, max_total=MAX_TOTAL_BYTES, max_entries=None
):
    """Return (sorted [(path, bytes)], listing) from a paused container, regular files only.

    Walks with directory fds and O_NOFOLLOW (never resolving a symlink), rejects every
    non-regular entry except `__pycache__` directories and `.pyc` files (dropped), and bounds
    entry count, file count and bytes. `listing` is the raw sorted (path, kind, size) view
    before filtering, for the receipt. Returns None when the submission directory is absent.
    """
    import stat as _stat

    max_entries = max_entries or max_files * 2 + 64
    current = root_fd
    opened = []
    try:
        for name in parts:
            try:
                current = _open_dir_at(current, name)
            except FileNotFoundError:
                return None
            except OSError as error:
                raise ExportRejected("symlink" if error.errno in (40, 20) else "not_regular", name) from None
            opened.append(current)
        files, listing, total, entries = {}, [], 0, 0
        stack = [("", current)]
        while stack:
            prefix, dir_fd = stack.pop()
            # Bounded enumeration: never materialise a hostile directory beyond the entry budget.
            names = []
            try:
                with os.scandir(dir_fd) as listing_iter:
                    for dir_entry in listing_iter:
                        names.append(dir_entry.name)
                        if entries + len(names) > max_entries:
                            raise ExportRejected("too_many_files", "too many directory entries")
            except PermissionError:
                raise ExportRejected("unreadable", prefix or "submission") from None
            names.sort()
            for name in names:
                entries += 1
                relative = f"{prefix}/{name}" if prefix else name
                info = _stat_at(dir_fd, name)
                mode = info.st_mode
                if _stat.S_ISDIR(mode):
                    listing.append((relative, "dir", 0))
                    if name == "__pycache__":
                        continue
                    check_name(relative + "/x")  # depth and name rules apply to directories too
                    child = _open_dir_at(dir_fd, name)
                    opened.append(child)
                    stack.append((relative, child))
                    continue
                if _stat.S_ISLNK(mode):
                    listing.append((relative, "symlink", info.st_size))
                    raise ExportRejected("symlink", relative)
                if not _stat.S_ISREG(mode):
                    listing.append((relative, "other", 0))
                    raise ExportRejected("not_regular", relative)
                listing.append((relative, "file", info.st_size))
                path = check_name(relative)
                if path.endswith(".pyc"):
                    continue
                if PurePosixPath(path).suffix not in ALLOWED_EXTENSIONS:
                    raise ExportRejected("extension", path)
                if len(files) >= max_files:
                    raise ExportRejected("too_many_files", f"more than {max_files} files")
                if info.st_size > max_total or total + info.st_size > max_total:
                    raise ExportRejected("total_size", f"more than {max_total} bytes")
                fd = _open_file_at(dir_fd, name)
                with os.fdopen(fd, "rb") as handle:
                    content = handle.read(info.st_size + 1)
                if len(content) != info.st_size:
                    raise ExportRejected("bad_archive", "file changed size during a frozen read")
                total += len(content)
                files[path] = content
        if MANIFEST not in files:
            raise ExportRejected("missing_manifest", MANIFEST)
        return sorted(files.items()), sorted(listing)
    finally:
        for fd in reversed(opened):
            os.close(fd)
