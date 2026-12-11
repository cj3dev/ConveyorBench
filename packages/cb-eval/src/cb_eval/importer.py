"""Safe submission import (spec 07 section 6.1, spec 04 section 2).

The submission archive is attacker-controlled. Everything is enumerated and
checked BEFORE a single byte is written; the whole submission is rejected on
the first problem. Regular files are then extracted with no-follow semantics
into a freshly created empty directory, repacked canonically, and identified
by the SHA-256 of the canonical tar. Every extracted file and directory gets
mtime and atime 0, so the tree carries no import or evaluation clock.

The archive is parsed in a resource-limited child process on this host, as
the evaluator user. That is not a container or an OS sandbox.
"""

from __future__ import annotations

import datetime
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from conveyorbench.sdk.submission import (
    ALLOWED_EXTENSIONS as ALLOWED_EXTENSIONS,  # noqa: PLC0414 - public policy re-export
)
from conveyorbench.sdk.submission import (
    MANIFEST,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    SubmissionRejected,
    _check_collisions,
    _check_extension,
    _check_name,
    _copy_bounded,
    _Entry,
    _enumerate_dir,
    _finish_enumeration,
    _parse_manifest,
    open_source,
)
from conveyorbench.sdk.submission import (
    MAX_DEPTH as MAX_DEPTH,  # noqa: PLC0414 - public policy re-export
)
from conveyorbench.sdk.submission import (
    PROTOCOL as PROTOCOL,  # noqa: PLC0414 - public policy re-export
)

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024  # compressed/raw bytes on disk
# Decompressed stream cap: every file plus a generous header allowance (ustar + longname + data blocks).
MAX_STREAM_BYTES = 2 * MAX_TOTAL_BYTES + (MAX_FILES + 1) * 4 * 512
MAX_EXTENSION_BYTES = 4096
MAX_TOTAL_EXTENSION_BYTES = 256 * 1024
IMPORT_MEMORY_BYTES = 256 * 1024 * 1024
IMPORT_TIMEOUT_SECONDS = 15
IMPORT_RESULT_BYTES = 16 * 1024 * 1024
_CHUNK = 65536


@dataclass(frozen=True, slots=True)
class ImportedSubmission:
    path: Path
    sha256: str
    files: tuple[str, ...]
    manifest: dict
    canonical_tar: Path


# --- enumeration -----------------------------------------------------------


def _read_stream_bounded(src: Path) -> io.BytesIO:
    """Read the (optionally gzip-compressed) archive into memory under a hard byte cap.

    The cap bounds memory and time regardless of the compression ratio: a gzip
    bomb is rejected as soon as the decompressed stream passes MAX_STREAM_BYTES,
    long before any header is parsed.
    """
    size = src.stat().st_size
    if size > MAX_ARCHIVE_BYTES:
        raise SubmissionRejected("archive_too_large", f"{size} bytes on disk (max {MAX_ARCHIVE_BYTES})")
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    raw = os.fdopen(fd, "rb")
    try:
        magic = raw.read(2)
        raw.seek(0)
        stream = gzip.GzipFile(fileobj=raw, mode="rb") if magic == b"\x1f\x8b" else raw
        buffer = io.BytesIO()
        total = 0
        try:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_STREAM_BYTES:
                    raise SubmissionRejected(
                        "archive_too_large", f"archive stream exceeds {MAX_STREAM_BYTES} bytes"
                    )
                buffer.write(chunk)
        except SubmissionRejected:
            raise
        except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as error:
            raise SubmissionRejected("archive_format", f"cannot read archive stream: {error}") from error
    finally:
        raw.close()
    buffer.seek(0)
    return buffer


def _scan_tar_headers(buffer: io.BytesIO) -> int:
    """Bound extension metadata before tarfile can allocate/copy it or recurse.

    No global metadata, sparse encoding, longlinks or chained extensions. Only
    per-file PAX path/mtime (two keys) and bounded GNU longnames are admitted.
    Size overrides are rejected so this scan and tarfile have identical offsets.
    Returns the number of member headers; tarfile must later yield exactly as
    many, so a header it refuses can never silently end the archive early.
    """
    total_extensions = 0
    pending = False
    count = 0
    declared = 0
    try:
        while True:
            block = buffer.read(512)
            if not block or block == bytes(512):
                if pending:
                    raise SubmissionRejected("extension_metadata", "orphan extension")
                break
            if len(block) != 512:
                raise SubmissionRejected("archive_format", "truncated header")
            field = block[124:136]
            try:
                if field[0] == 0x80:
                    size = int.from_bytes(field[1:], "big")
                else:
                    size = int(field.rstrip(b"\0 ").lstrip(b" ") or b"0", 8)
                if size < 0:
                    raise ValueError("negative size")
            except ValueError as error:
                raise SubmissionRejected("archive_format", "invalid tar size") from error
            kind = block[156:157]
            # tarfile recognizes legacy V7 slash-terminated null-type names
            # as directories and ignores their size. Mirror that normalization.
            if kind == b"\0" and block[:100].split(b"\0", 1)[0].endswith(b"/"):
                kind = b"5"
            if kind in (b"g", b"K", b"S", b"X"):
                reason = "not_regular" if kind == b"S" else "extension_metadata"
                raise SubmissionRejected(reason, "unsupported tar metadata type")
            if kind in (b"x", b"L"):
                total_extensions += size
                if pending or size > MAX_EXTENSION_BYTES or total_extensions > MAX_TOTAL_EXTENSION_BYTES:
                    raise SubmissionRejected(
                        "extension_metadata", "extension budget exceeded or chained extension"
                    )
                data = buffer.read(size)
                if len(data) != size:
                    raise SubmissionRejected("archive_format", "truncated extension")
                if kind == b"x":
                    keys = set()
                    offset = 0
                    while offset < size:
                        space = data.find(b" ", offset, offset + 8)
                        try:
                            if space < 0:
                                raise ValueError("missing PAX length")
                            digits = data[offset:space]
                            # tarfile accepts ASCII digits only; int() would also take "+29" or "2_9".
                            if not digits.isdigit():
                                raise ValueError("invalid PAX length")
                            length = int(digits)
                            end = offset + length
                            if length <= space - offset + 1 or end > size or data[end - 1 : end] != b"\n":
                                raise ValueError("invalid PAX length")
                            key, sep, _ = data[space + 1 : end - 1].partition(b"=")
                            if not sep or key not in {b"path", b"mtime"} or key in keys:
                                raise ValueError("unsupported or duplicate PAX key")
                            keys.add(key)
                            offset = end
                        except ValueError as error:
                            raise SubmissionRejected("extension_metadata", str(error)) from error
                padding_size = (-size) % 512
                padding = buffer.read(padding_size)
                if len(padding) != padding_size or any(padding):
                    raise SubmissionRejected("extension_metadata", "non-NUL or truncated extension padding")
                pending = True
            else:
                count += 1
                if count > MAX_FILES:
                    raise SubmissionRejected("too_many_files", "archive header count exceeded")
                rejected_types = {
                    b"1": "hardlink",
                    b"2": "symlink",
                    b"3": "device",
                    b"4": "device",
                    b"6": "fifo",
                }
                if kind in rejected_types:
                    raise SubmissionRejected(rejected_types[kind], "unsupported tar entry")
                if kind == b"5" and size != 0:
                    raise SubmissionRejected("archive_format", "directory size must be zero")
                if kind not in (b"0", b"\0", b"7", b"5"):
                    raise SubmissionRejected("not_regular", "unsupported tar entry")
                if kind in (b"0", b"\0", b"7"):
                    declared += size
                    if declared > MAX_TOTAL_BYTES:
                        raise SubmissionRejected("total_size", "declared file-size budget exceeded")
                buffer.seek(((size + 511) // 512) * 512, io.SEEK_CUR)
                pending = False
    finally:
        buffer.seek(0)
    return count


def _enumerate_tar(src: Path) -> tuple[list[_Entry], bytes, tarfile.TarFile]:
    buffer = _read_stream_bounded(src)
    expected_headers = _scan_tar_headers(buffer)
    try:
        archive = tarfile.open(fileobj=buffer, mode="r:")  # noqa: SIM115 - closed by the caller
    except (tarfile.TarError, OSError, EOFError, ValueError) as error:
        raise SubmissionRejected("archive_format", f"not a tar archive: {error}") from error
    try:
        entries: list[_Entry] = []
        headers = 0
        declared = 0
        directories = []
        # Lazy iteration: abort on the first header past the limits instead of
        # materialising the whole index first.
        try:
            for member in archive:
                headers += 1
                if headers > MAX_FILES:
                    raise SubmissionRejected("too_many_files", f"more than {MAX_FILES} archive entries")
                if member.issym():
                    raise SubmissionRejected("symlink", member.name)
                if member.islnk():
                    raise SubmissionRejected("hardlink", member.name)
                if member.ischr() or member.isblk():
                    raise SubmissionRejected("device", member.name)
                if member.isfifo():
                    raise SubmissionRejected("fifo", member.name)
                if member.isdir():
                    directories.append(_check_name(member.name))
                    continue
                if not member.isreg():
                    raise SubmissionRejected("not_regular", f"{member.name!r} type {member.type!r}")
                if member.sparse is not None:
                    raise SubmissionRejected("not_regular", f"{member.name!r} is a sparse file")
                path = _check_name(member.name)
                _check_extension(path)
                if member.size < 0:
                    raise SubmissionRejected("archive_format", f"negative size for {member.name!r}")
                declared += member.size
                if declared > MAX_TOTAL_BYTES:
                    raise SubmissionRejected(
                        "total_size", f"declared sizes exceed {MAX_TOTAL_BYTES} bytes at {member.name!r}"
                    )
                entries.append(_Entry(path, member.size, member))
        except SubmissionRejected:
            raise
        except (tarfile.TarError, EOFError, ValueError) as error:
            raise SubmissionRejected("archive_format", f"corrupt archive: {error}") from error
        if headers != expected_headers:
            # tarfile ends quietly at a header it cannot parse; the rest would be ignored.
            raise SubmissionRejected(
                "archive_format",
                f"the tar reader stopped after {headers} of {expected_headers} entries",
            )
        _check_collisions([e.path for e in entries], directories)
        manifest = _finish_enumeration(entries)
        stream = archive.extractfile(manifest.source)
        if stream is None:
            raise SubmissionRejected("missing_manifest", MANIFEST)
        with stream:
            data = stream.read(manifest.size + 1)
        if len(data) != manifest.size:
            raise SubmissionRejected("archive_format", f"{MANIFEST} size does not match its header")
        return entries, data, archive
    except BaseException:
        archive.close()
        raise


# --- extraction and repack --------------------------------------------------


def _open_new(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)


def _extract(entries: list[_Entry], dest: Path, archive: tarfile.TarFile | None) -> None:
    budget = [MAX_TOTAL_BYTES]
    made: set[Path] = set()
    for entry in sorted(entries, key=lambda e: e.path):
        target = dest / entry.path
        parent = target.parent
        if parent not in made and parent != dest:
            for ancestor in reversed(parent.relative_to(dest).parents):
                full = dest / ancestor
                if full != dest and full not in made:
                    os.mkdir(full, 0o755)
                    made.add(full)
            os.mkdir(parent, 0o755)
            made.add(parent)
        fd = _open_new(target)
        try:
            if archive is not None:
                stream = archive.extractfile(entry.source)
                if stream is None:
                    raise SubmissionRejected("not_regular", entry.path)
                with stream:
                    _copy_bounded(stream, fd, entry.size, budget)
            else:
                source_root = Path(entry.source).parents[len(entry.path.split("/")) - 1]
                with open_source(source_root, entry) as reader:
                    _copy_bounded(reader, fd, entry.size, budget)
        finally:
            os.close(fd)
        os.chmod(target, 0o644)
    _zero_times(dest)


def _zero_times(root: Path) -> None:
    """Set mtime and atime to 0 on ``root`` and everything below it (ctime cannot be set)."""
    for directory, _, names in os.walk(root):
        for name in names:
            os.utime(os.path.join(directory, name), (0, 0), follow_symlinks=False)
        os.utime(directory, (0, 0), follow_symlinks=False)


def copy_imported(source: str | os.PathLike[str], dest: str | os.PathLike[str]) -> None:
    """Copy an imported tree into the new directory ``dest`` for one episode.

    Every file is written to a new inode (nothing is linked), with 0755
    directories, 0644 files and mtime/atime 0. The copy therefore shares no
    per-file kernel state (page-cache residency) with the import or with the
    copy of any other episode. Anything but regular files and directories is
    refused, and the copy is bounded by the submission size limit.
    """
    target_root = Path(dest)
    os.mkdir(target_root, 0o755)
    os.chmod(target_root, 0o755)
    budget = MAX_TOTAL_BYTES
    pending = [(Path(source), target_root)]
    while pending:
        source_dir, target_dir = pending.pop()
        with os.scandir(source_dir) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                target = target_dir / entry.name
                if entry.is_dir(follow_symlinks=False):
                    os.mkdir(target, 0o755)
                    os.chmod(target, 0o755)
                    pending.append((Path(entry.path), target))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise OSError(f"imported submission holds a non-regular entry: {entry.name!r}")
                source_fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    target_fd = _open_new(target)
                    try:
                        while chunk := os.read(source_fd, _CHUNK):
                            budget -= len(chunk)
                            if budget < 0:
                                raise OSError("imported submission exceeds the submission size limit")
                            view = memoryview(chunk)
                            while view:
                                view = view[os.write(target_fd, view) :]
                        os.fchmod(target_fd, 0o644)
                    finally:
                        os.close(target_fd)
                finally:
                    os.close(source_fd)
    _zero_times(target_root)


def _canonical_tar(dest: Path, files: list[str], out: Path) -> str:
    """Repack: sorted paths, mtime 0, uid/gid 0, mode 0644, regular files only, no pax user data."""
    import hashlib

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT, encoding="utf-8") as archive:
        for path in sorted(files):
            info = tarfile.TarInfo(name=path)
            full = dest / path
            info.size = os.lstat(full).st_size
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o644
            info.type = tarfile.REGTYPE
            fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as handle:
                archive.addfile(info, handle)
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    fd = _open_new(out)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return digest


def _import_submission_unlimited(
    src: str | os.PathLike[str], dest_root: str | os.PathLike[str]
) -> ImportedSubmission:
    """Import a submission tar (plain or gzip) or directory into ``dest_root``.

    Raises :class:`SubmissionRejected` before anything is written when any rule
    fails. On success the files live in ``dest_root/<sha256>/`` (0755 dirs,
    0644 files) next to ``dest_root/<sha256>.tar``; an identical earlier
    import is reused.
    """
    source = Path(src)
    root = Path(dest_root)
    if source.is_symlink():
        raise SubmissionRejected("symlink", "the submission path itself is a symlink")
    if not source.exists():
        raise SubmissionRejected("missing_source", str(source))
    root.mkdir(parents=True, exist_ok=True)

    archive: tarfile.TarFile | None = None
    if source.is_dir():
        entries, manifest_bytes = _enumerate_dir(source)
    elif source.is_file():
        entries, manifest_bytes, archive = _enumerate_tar(source)
    else:
        raise SubmissionRejected("not_regular", "submission must be a tar file or a directory")
    try:
        manifest = _parse_manifest(manifest_bytes)
        # Nothing has been written up to this point.
        work = Path(tempfile.mkdtemp(prefix=".import-", dir=root))
        os.chmod(work, 0o755)
        tar_tmp = root / (work.name + ".tar")
        try:
            _extract(entries, work, archive)
            files = sorted(entry.path for entry in entries)
            digest = _canonical_tar(work, files, tar_tmp)
            final_dir = root / digest
            final_tar = root / f"{digest}.tar"
            _publish(work, tar_tmp, final_dir, final_tar)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            tar_tmp.unlink(missing_ok=True)
            raise
    finally:
        if archive is not None:
            archive.close()
    return ImportedSubmission(final_dir, digest, tuple(files), manifest, final_tar)


def import_submission(src: str | os.PathLike[str], dest_root: str | os.PathLike[str]) -> ImportedSubmission:
    """Import in a fresh interpreter with hard address-space/CPU limits and a parent deadline.

    The worker receives only source and disposable staging paths; submission
    code is never imported. Staging is removed even on timeout/OOM. Run the
    evaluator without network and as an unprivileged user (spec 07 §6.1).
    This process boundary limits parser resources; it is not an OS sandbox.
    """
    source = Path(src).absolute()
    root = Path(dest_root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as stage:
        staging = Path(stage)
        result_file = staging / "result.json"
        try:
            with result_file.open("w+b") as output:
                done = subprocess.run(
                    [
                        sys.executable,
                        "-P",
                        "-s",
                        "-m",
                        "cb_eval.import_worker",
                        str(source),
                        str(staging / "files"),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    timeout=IMPORT_TIMEOUT_SECONDS,
                    check=False,
                    close_fds=True,
                )
                output.seek(0)
                data = output.read(IMPORT_RESULT_BYTES + 1)
            if len(data) > IMPORT_RESULT_BYTES or done.returncode not in (0, 2):
                raise SubmissionRejected("import_resource", "worker exceeded resource limits or failed")
            result = json.loads(data)
            if done.returncode == 2:
                raise SubmissionRejected(result["reason"], result["detail"])
        except subprocess.TimeoutExpired as error:
            raise SubmissionRejected("import_resource", "import deadline exceeded") from error
        except (ValueError, KeyError, RecursionError) as error:
            if isinstance(error, SubmissionRejected):
                raise
            raise SubmissionRejected("import_resource", "invalid worker response") from error
        manifest = result["manifest"]
        # Rebuild only temporal values explicitly identified by our worker.
        # Out-of-band paths avoid collisions with arbitrary user TOML tables.
        temporal_types = {"date": datetime.date, "datetime": datetime.datetime, "time": datetime.time}
        for path, kind in result.get("manifest_temporal", []):
            parent = manifest
            for component in path[:-1]:
                parent = parent[component]
            parent[path[-1]] = temporal_types[kind].fromisoformat(parent[path[-1]])
        digest = result["sha256"]
        final_dir, final_tar = root / digest, root / f"{digest}.tar"
        _publish(staging / "files" / digest, staging / "files" / f"{digest}.tar", final_dir, final_tar)
        return ImportedSubmission(final_dir, digest, tuple(result["files"]), manifest, final_tar)


def _publish(work: Path, tar_tmp: Path, final_dir: Path, final_tar: Path) -> None:
    """Competing imports publish identical content addressed artifacts safely."""
    try:
        os.rename(work, final_dir)
    except OSError:
        if not final_dir.is_dir():
            raise
        expected = sorted(p.relative_to(work) for p in work.rglob("*") if p.is_file())
        actual = sorted(p.relative_to(final_dir) for p in final_dir.rglob("*") if p.is_file())
        if expected != actual or any(
            (work / p).read_bytes() != (final_dir / p).read_bytes() for p in expected
        ):
            raise SubmissionRejected("digest_collision", "existing directory differs") from None
        shutil.rmtree(work)
    # link is an atomic no-replace operation for the tar, on the same filesystem.
    try:
        os.link(tar_tmp, final_tar)
    except FileExistsError:
        if tar_tmp.read_bytes() != final_tar.read_bytes():
            raise SubmissionRejected("digest_collision", "existing tar differs") from None
    tar_tmp.unlink()
    # The rename above (or an import made before timestamps were cleared) may have left a clock behind.
    _zero_times(final_dir)
