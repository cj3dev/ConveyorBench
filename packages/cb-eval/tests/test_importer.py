"""Malicious-archive corpus for the safe importer (spec 07 section 6.1)."""

from __future__ import annotations

import hashlib
import io
import os
import socket
import tarfile
from pathlib import Path

import pytest
from cb_eval.importer import (
    MAX_FILES,
    MAX_TOTAL_BYTES,
    SubmissionRejected,
    import_submission,
)

MANIFEST = (
    'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\nentry = "controller:C"\nname = "corpus"\n'
)
CONTROLLER = "from conveyorbench.sdk import Controller\n\nclass C(Controller):\n    pass\n"


def _add(archive: tarfile.TarFile, name: str, data: bytes = b"", **fields) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    for key, value in fields.items():
        setattr(info, key, value)
    archive.addfile(info, io.BytesIO(data) if data else None)


def make_tar(path: Path, members: list[tuple], *, gz: bool = False, manifest: bool = True) -> Path:
    """members: (name, data) or (name, data, {tarinfo fields})."""
    with tarfile.open(path, "w:gz" if gz else "w") as archive:
        if manifest:
            _add(archive, "SUBMISSION.toml", MANIFEST.encode())
        for member in members:
            name, data = member[0], member[1]
            fields = member[2] if len(member) > 2 else {}
            _add(archive, name, data, **fields)
    return path


def make_dir(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        full = root / name
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(body)
    return root


def canonical_sha(files: dict[str, bytes]) -> str:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(files[name]))
    return hashlib.sha256(buffer.getvalue()).hexdigest()


# --- rejected corpus --------------------------------------------------------

CORPUS: list[tuple[str, list[tuple], str, dict]] = [
    ("path-traversal", [("../escape.py", b"x")], "parent_reference", {}),
    ("path-traversal-nested", [("pkg/../../escape.py", b"x")], "parent_reference", {}),
    ("absolute-path", [("/etc/cron.d/evil.py", b"x")], "absolute_path", {}),
    (
        "symlink-escape",
        [("link.py", b"", {"type": tarfile.SYMTYPE, "linkname": "/etc/passwd"})],
        "symlink",
        {},
    ),
    (
        "symlink-dir",
        [("pkg", b"", {"type": tarfile.SYMTYPE, "linkname": "/"}), ("pkg/x.py", b"x")],
        "symlink",
        {},
    ),
    (
        "hardlink",
        [("a.py", b"x"), ("b.py", b"", {"type": tarfile.LNKTYPE, "linkname": "a.py"})],
        "hardlink",
        {},
    ),
    (
        "char-device",
        [("null.py", b"", {"type": tarfile.CHRTYPE, "devmajor": 1, "devminor": 3})],
        "device",
        {},
    ),
    (
        "block-device",
        [("sda.py", b"", {"type": tarfile.BLKTYPE, "devmajor": 8, "devminor": 0})],
        "device",
        {},
    ),
    ("fifo", [("pipe.py", b"", {"type": tarfile.FIFOTYPE})], "fifo", {}),
    ("unicode-collision", [("café.py", b"a"), ("café.py", b"b")], "name_collision", {}),
    ("case-collision", [("Controller.py", b"a"), ("controller.py", b"b")], "name_collision", {}),
    ("case-collision-dir", [("Lib/a.py", b"a"), ("lib/b.py", b"b")], "name_collision", {}),
    ("duplicate-name", [("a.py", b"a"), ("a.py", b"b")], "duplicate_name", {}),
    ("file-and-dir", [("a.py", b"a"), ("a.py/b.py", b"b")], "path_conflict", {}),
    ("oversize-file", [("big.txt", b"x" * (MAX_TOTAL_BYTES + 1))], "total_size", {}),
    (
        "oversize-total",
        [(f"p{i}.txt", b"x" * (MAX_TOTAL_BYTES // 4 + 1)) for i in range(4)],
        "total_size",
        {},
    ),
    ("too-many-files", [(f"m{i}.txt", b"x") for i in range(MAX_FILES)], "too_many_files", {}),
    (
        "zip-bomb-many-small",
        [(f"d{i // 100}/f{i}.txt", b"") for i in range(MAX_FILES + 500)],
        "too_many_files",
        {},
    ),
    ("bad-extension", [("evil.so", b"\x7fELF")], "extension", {}),
    ("no-extension", [("README", b"x")], "extension", {}),
    ("dotfile", [(".env", b"x")], "extension", {}),
    ("too-deep", [("/".join(["d"] * 12) + "/x.py", b"x")], "depth", {}),
    ("control-char", [("bad\nname.py", b"x")], "bad_name", {}),
    ("backslash", [("..\\escape.py", b"x")], "bad_name", {}),
    ("sparse", [("sp.py", b"", {"type": tarfile.GNUTYPE_SPARSE})], "not_regular", {}),
    ("missing-manifest", [("controller.py", b"x")], "missing_manifest", {"manifest": False}),
    (
        "manifest-not-root",
        [("sub/SUBMISSION.toml", MANIFEST.encode())],
        "missing_manifest",
        {"manifest": False},
    ),
    (
        "wrong-api",
        [("SUBMISSION.toml", MANIFEST.replace("cb-ctrl/0.1", "cb-ctrl/9.9").encode())],
        "manifest_api",
        {"manifest": False},
    ),
    ("manifest-not-toml", [("SUBMISSION.toml", b"api = [")], "manifest_invalid", {"manifest": False}),
    (
        "manifest-bad-entry",
        [("SUBMISSION.toml", MANIFEST.replace("controller:C", "controller").encode())],
        "manifest_field",
        {"manifest": False},
    ),
]


@pytest.mark.parametrize(("label", "members", "reason", "options"), CORPUS, ids=[c[0] for c in CORPUS])
def test_malicious_tar_is_rejected_before_writing(
    tmp_path: Path, label: str, members: list[tuple], reason: str, options: dict
) -> None:
    archive = make_tar(tmp_path / f"{label}.tar", members, **options)
    dest = tmp_path / "imports"
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(archive, dest)
    assert excinfo.value.reason == reason, str(excinfo.value)
    assert not dest.exists() or not any(dest.iterdir()), "rejected submissions must write nothing"


def test_gzip_bomb_is_bounded_by_declared_sizes(tmp_path: Path) -> None:
    archive = make_tar(tmp_path / "bomb.tar.gz", [("zeros.txt", b"\0" * (MAX_TOTAL_BYTES + 1))], gz=True)
    assert archive.stat().st_size < 100_000  # highly compressible
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(archive, tmp_path / "imports")
    assert excinfo.value.reason == "total_size"


def test_lying_size_header_is_rejected(tmp_path: Path) -> None:
    # A regular tar whose member header declares a short size: the data stream must match exactly.
    archive = tmp_path / "truncated.tar"
    make_tar(archive, [("controller.py", b"x" * 1000)])
    data = bytearray(archive.read_bytes())
    archive.write_bytes(bytes(data[:2200]))  # cut the archive inside the second member's data
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(archive, tmp_path / "imports")
    assert excinfo.value.reason == "archive_format"


def test_not_a_tar_is_rejected(tmp_path: Path) -> None:
    blob = tmp_path / "blob.tar"
    blob.write_bytes(b"PK\x03\x04 this is a zip, not a tar" + b"\0" * 600)
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(blob, tmp_path / "imports")
    assert excinfo.value.reason == "archive_format"


# --- directory sources ------------------------------------------------------


def test_directory_with_symlink_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    os.symlink("/etc/passwd", src / "passwd.txt")
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(src, tmp_path / "imports")
    assert excinfo.value.reason == "symlink"


def test_directory_with_symlinked_subdir_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    outside = make_dir(tmp_path / "outside", {"secret.txt": "hidden"})
    os.symlink(outside, src / "pkg")
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(src, tmp_path / "imports")
    assert excinfo.value.reason == "symlink"


def test_directory_with_hardlink_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    os.link(src / "controller.py", src / "copy.py")
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(src, tmp_path / "imports")
    assert excinfo.value.reason == "hardlink"


def test_directory_with_fifo_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    os.mkfifo(src / "pipe.txt")
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(src, tmp_path / "imports")
    assert excinfo.value.reason == "fifo"


def test_directory_with_socket_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(str(src / "s.txt"))
    except OSError:
        pytest.skip("cannot bind a unix socket in tmp_path")
    try:
        with pytest.raises(SubmissionRejected) as excinfo:
            import_submission(src, tmp_path / "imports")
    finally:
        sock.close()
    assert excinfo.value.reason == "socket"


def test_source_path_symlink_is_rejected(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    os.symlink(src, tmp_path / "link")
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(tmp_path / "link", tmp_path / "imports")
    assert excinfo.value.reason == "symlink"


# --- valid submissions -------------------------------------------------------

VALID = {
    "SUBMISSION.toml": MANIFEST.encode(),
    "controller.py": CONTROLLER.encode(),
    "pkg/helpers.py": b"X = 1\n",
    "pkg/data/table.json": b"{}\n",
    "notes.md": b"# notes\n",
}


def test_valid_tar_round_trips_to_stable_sha256(tmp_path: Path) -> None:
    expected = canonical_sha(VALID)
    # Two archives: different member order, mtimes, uids, modes and a gzip wrapper.
    order_a = sorted(VALID)
    order_b = list(reversed(order_a))
    tar_a = tmp_path / "a.tar"
    tar_b = tmp_path / "b.tar.gz"
    with tarfile.open(tar_a, "w") as archive:
        _add(archive, "pkg", b"", type=tarfile.DIRTYPE, mode=0o700)
        for name in order_a:
            _add(archive, name, VALID[name], mtime=1_700_000_000, uid=1000, gid=1000, mode=0o600)
    with tarfile.open(tar_b, "w:gz") as archive:
        for name in order_b:
            _add(archive, "./" + name, VALID[name], mtime=12345, uid=0, gid=0, mode=0o755, uname="root")

    first = import_submission(tar_a, tmp_path / "imports-a")
    second = import_submission(tar_b, tmp_path / "imports-b")

    assert first.sha256 == second.sha256 == expected
    assert first.files == second.files == tuple(sorted(VALID))
    assert first.manifest["entry"] == "controller:C"
    assert first.path == tmp_path / "imports-a" / expected
    assert first.canonical_tar == tmp_path / "imports-a" / f"{expected}.tar"
    assert hashlib.sha256(first.canonical_tar.read_bytes()).hexdigest() == expected
    for name, body in VALID.items():
        target = first.path / name
        assert target.read_bytes() == body
        assert oct(target.stat().st_mode & 0o777) == "0o644"
        assert not target.is_symlink()
    for directory in (first.path, first.path / "pkg", first.path / "pkg" / "data"):
        assert oct(directory.stat().st_mode & 0o777) == "0o755"
    assert sorted(p.name for p in (tmp_path / "imports-a").iterdir()) == [expected, f"{expected}.tar"]


def test_valid_directory_matches_tar_identity(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {k: v.decode() for k, v in VALID.items()})
    os.utime(src / "controller.py", (0, 0))
    result = import_submission(src, tmp_path / "imports")
    assert result.sha256 == canonical_sha(VALID)
    assert result.files == tuple(sorted(VALID))


def test_reimport_of_identical_submission_reuses_directory(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {k: v.decode() for k, v in VALID.items()})
    first = import_submission(src, tmp_path / "imports")
    second = import_submission(src, tmp_path / "imports")
    assert first == second
    assert sorted(p.name for p in (tmp_path / "imports").iterdir()) == [first.sha256, f"{first.sha256}.tar"]


def test_canonical_tar_has_fixed_metadata(tmp_path: Path) -> None:
    src = make_dir(tmp_path / "src", {k: v.decode() for k, v in VALID.items()})
    result = import_submission(src, tmp_path / "imports")
    with tarfile.open(result.canonical_tar) as archive:
        members = archive.getmembers()
    assert [m.name for m in members] == sorted(VALID)
    for member in members:
        assert member.isreg()
        assert (member.mtime, member.uid, member.gid, member.mode) == (0, 0, 0, 0o644)
        assert (member.uname, member.gname) == ("", "")
        assert not member.pax_headers


# --- resource exhaustion (coordinator review finding) -----------------------


def _timed(func):
    import time

    started = time.monotonic()
    try:
        return func()
    finally:
        assert time.monotonic() - started < 30, "rejection must be fast"


def test_header_flood_plain_tar_is_rejected_at_max_files(tmp_path: Path) -> None:
    archive = make_tar(
        tmp_path / "flood.tar", [(f"e{i}.txt", b"") for i in range(MAX_FILES + 1)], manifest=False
    )
    with pytest.raises(SubmissionRejected) as excinfo:
        _timed(lambda: import_submission(archive, tmp_path / "imports"))
    assert excinfo.value.reason == "too_many_files"


def test_directory_headers_count_toward_max_files(tmp_path: Path) -> None:
    members = [(f"d{i}", b"", {"type": tarfile.DIRTYPE}) for i in range(MAX_FILES + 1)]
    archive = make_tar(tmp_path / "dirs.tar", members)
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(archive, tmp_path / "imports")
    assert excinfo.value.reason == "too_many_files"


def test_million_header_gzip_tar_is_rejected_small_on_disk(tmp_path: Path) -> None:
    import gzip
    import zlib

    header = tarfile.TarInfo("x.txt").tobuf(tarfile.GNU_FORMAT)
    assert len(header) == 512
    block = header * 2048  # 1 MiB of headers per chunk
    archive = tmp_path / "million.tar.gz"
    with archive.open("wb") as raw:
        compressor = zlib.compressobj(1, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        for _ in range(1_000_000 // 2048 + 1):
            raw.write(compressor.compress(block))
        raw.write(compressor.flush())
    assert archive.stat().st_size < 8 * 1024 * 1024  # ~512 MB of headers once expanded
    with gzip.open(archive) as check:
        assert check.read(512) == header
    with pytest.raises(SubmissionRejected) as excinfo:
        _timed(lambda: import_submission(archive, tmp_path / "imports"))
    assert excinfo.value.reason == "archive_too_large"


def test_declared_size_over_cap_is_rejected_before_extraction(tmp_path: Path) -> None:
    # Header lies: declares a huge member but the archive is tiny. Enumeration must stop at the header.
    archive = tmp_path / "liar.tar"
    with archive.open("wb") as raw:
        info = tarfile.TarInfo("SUBMISSION.toml")
        info.size = len(MANIFEST)
        raw.write(info.tobuf(tarfile.GNU_FORMAT))
        raw.write(MANIFEST.encode().ljust(512, b"\0"))
        info = tarfile.TarInfo("huge.txt")
        info.size = 50 * 1024 * 1024 * 1024
        raw.write(info.tobuf(tarfile.GNU_FORMAT))
        raw.write(b"\0" * 1024)
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(archive, tmp_path / "imports")
    assert excinfo.value.reason == "total_size"
    assert not (tmp_path / "imports").exists() or not any((tmp_path / "imports").iterdir())


def test_non_tar_gzip_bomb_is_rejected(tmp_path: Path) -> None:
    import gzip

    bomb = tmp_path / "bomb.tar.gz"
    with gzip.open(bomb, "wb", compresslevel=6) as handle:
        for _ in range(64):
            handle.write(b"\0" * (1024 * 1024))
    assert bomb.stat().st_size < 200_000
    with pytest.raises(SubmissionRejected) as excinfo:
        _timed(lambda: import_submission(bomb, tmp_path / "imports"))
    assert excinfo.value.reason == "archive_too_large"


def test_oversized_file_on_disk_is_rejected_before_reading(tmp_path: Path) -> None:
    from cb_eval.importer import MAX_ARCHIVE_BYTES

    big = tmp_path / "big.tar"
    with big.open("wb") as handle:
        handle.truncate(MAX_ARCHIVE_BYTES + 1)  # sparse: costs no disk
    with pytest.raises(SubmissionRejected) as excinfo:
        import_submission(big, tmp_path / "imports")
    assert excinfo.value.reason == "archive_too_large"


@pytest.mark.parametrize("kind", ["global", "pax", "longname", "longlink", "chain"])
def test_extension_metadata_is_bounded_before_tarfile(tmp_path, monkeypatch, kind):
    from cb_eval import importer

    src = tmp_path / "metadata.tar"
    with tarfile.open(
        src,
        "w",
        format=tarfile.PAX_FORMAT,
        pax_headers={f"evil{i}": "x" for i in range(3000)} if kind == "global" else None,
    ) as arc:
        _add(arc, "SUBMISSION.toml", MANIFEST.encode())
        if kind == "pax":
            _add(arc, "controller.py", b"", pax_headers={f"evil{i}": "x" for i in range(3000)})
        elif kind in {"longname", "longlink"}:
            _add(
                arc,
                "././@LongLink",
                b"x" * 20000,
                type=tarfile.GNUTYPE_LONGNAME if kind == "longname" else tarfile.GNUTYPE_LONGLINK,
            )
        elif kind == "chain":
            for _ in range(10):
                _add(arc, "././@LongLink", b"x.py\0", type=tarfile.GNUTYPE_LONGNAME)
        _add(arc, "ok.py", b"")

    # Call enumeration directly: the pre-scan must reject before ANY TarInfo parsing.
    def forbidden(*a, **kw):
        pytest.fail("untrusted extension reached tarfile.open")

    monkeypatch.setattr(importer.tarfile, "open", forbidden)
    with pytest.raises(SubmissionRejected, match="extension_metadata"):
        importer._enumerate_tar(src)


def test_import_runs_in_resource_limited_throwaway_process(tmp_path, monkeypatch):
    import json
    import subprocess

    from cb_eval import importer

    original = subprocess.run
    seen = []

    def observed(*args, **kwargs):
        assert "cb_eval.import_worker" in args[0]
        assert kwargs["timeout"] == importer.IMPORT_TIMEOUT_SECONDS
        done = original(*args, **kwargs)
        output = kwargs["stdout"]
        output.seek(0)
        seen.append(json.loads(output.read()))
        return done

    monkeypatch.setattr(subprocess, "run", observed)
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST, "controller.py": CONTROLLER})
    result = importer.import_submission(src, tmp_path / "imports")
    assert result.manifest["name"] == "corpus"
    assert seen[0]["worker_pid"] != os.getpid()
    assert seen[0]["address_space"] == importer.IMPORT_MEMORY_BYTES
    assert not list((tmp_path / "imports").glob(".import-*"))


def test_import_worker_timeout_cleans_staging(tmp_path, monkeypatch):
    import subprocess

    from cb_eval import importer

    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST})

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(SubmissionRejected, match="import_resource"):
        importer.import_submission(src, tmp_path / "imports")
    assert not any((tmp_path / "imports").iterdir())


def test_nonzero_directory_size_cannot_hide_pax_from_prescan(tmp_path, monkeypatch):
    from cb_eval import importer

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as arc:
        _add(arc, "SUBMISSION.toml", MANIFEST.encode())
        directory = tarfile.TarInfo("dir")
        directory.type = tarfile.DIRTYPE
        directory.size = 512
        # tarfile ignores directory sizes while a naive scanner skips 512 bytes.
        arc.fileobj.write(directory.tobuf(tarfile.GNU_FORMAT))
        arc.offset += 512
        _add(arc, "evil.py", b"", pax_headers={"evil": "x"})
    src = tmp_path / "directory-size.tar"
    src.write_bytes(buffer.getvalue())

    def forbidden(*a, **kw):
        pytest.fail("directory size hid PAX metadata from scan")

    monkeypatch.setattr(importer.tarfile, "open", forbidden)
    with pytest.raises(SubmissionRejected):
        importer._enumerate_tar(src)


@pytest.mark.parametrize("format", [tarfile.PAX_FORMAT, tarfile.GNU_FORMAT])
def test_bounded_long_names_round_trip_through_canonical_import(tmp_path, format):
    name = "/".join(["d" * 80] * 3) + "/caf\u00e9.py"
    src = tmp_path / "long.tar"
    with tarfile.open(src, "w", format=format) as arc:
        _add(arc, "SUBMISSION.toml", MANIFEST.encode())
        _add(arc, name, b"X = 1\n", mtime=123)
    first = import_submission(src, tmp_path / "one")
    second = import_submission(first.canonical_tar, tmp_path / "two")
    assert first.sha256 == second.sha256
    assert (second.path / name).read_bytes() == b"X = 1\n"


def test_real_import_timeout_kills_worker_and_removes_staging(tmp_path, monkeypatch):
    import subprocess
    import sys

    from cb_eval import importer

    original = subprocess.run
    src = make_dir(tmp_path / "src", {"SUBMISSION.toml": MANIFEST})

    def slow(*args, **kwargs):
        kwargs["timeout"] = 0.05
        return original([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(SubmissionRejected, match="import_resource"):
        importer.import_submission(src, tmp_path / "imports")
    assert not any((tmp_path / "imports").iterdir())


def test_import_worker_preserves_toml_temporal_metadata(tmp_path):
    from datetime import date, datetime, time

    src = make_dir(
        tmp_path / "src",
        {
            "SUBMISSION.toml": MANIFEST
            + "\ncreated = 2026-10-22\nat = 12:34:56\n[extra]\nstamps = [2026-10-22T12:34:56Z]\n",
            "controller.py": CONTROLLER,
        },
    )
    result = import_submission(src, tmp_path / "imports")
    assert result.manifest["created"] == date(2026, 10, 22)
    assert result.manifest["at"] == time(12, 34, 56)
    assert result.manifest["extra"]["stamps"] == [datetime.fromisoformat("2026-10-22T12:34:56Z")]


def test_legacy_slash_directory_cannot_hide_global_pax(tmp_path, monkeypatch):
    from cb_eval import importer

    directory = tarfile.TarInfo("dir/")
    directory.type = tarfile.AREGTYPE
    directory.size = 512
    # TarInfo.tobuf may normalize type when writing; explicitly retain the legacy type.
    header = directory.tobuf(tarfile.GNU_FORMAT)
    global_pax = tarfile.TarInfo("global")
    global_pax.type = tarfile.XGLTYPE
    src = tmp_path / "legacy.tar"
    src.write_bytes(
        header
        + global_pax.tobuf(tarfile.PAX_FORMAT)
        + tarfile.TarInfo("ok.py").tobuf(tarfile.GNU_FORMAT)
        + bytes(1024)
    )
    assert header[156:157] == b"\0"

    def forbidden(*a, **kw):
        pytest.fail("legacy directory hid global PAX from prescan")

    monkeypatch.setattr(importer.tarfile, "open", forbidden)
    with pytest.raises(SubmissionRejected):
        importer._enumerate_tar(src)
