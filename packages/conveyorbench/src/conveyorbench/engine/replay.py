from __future__ import annotations

import gzip as gzip_module
import hashlib
import json
import os
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path

from conveyorbench.canon import canonical_hash, canonical_json, chain_hash, footer_seal

MAX_REPLAY_LINE_BYTES = 4 * 1024 * 1024


class ReplayWriteError(OSError):
    """Replay storage failed; callers must classify this as infrastructure failure."""


def _engine_json(record: dict) -> bytes:
    """Canonical bytes for engine-built records only; never an input validator.

    Scenario input is canonical-checked at load, accepted actions have typed fields,
    and retained rejected bodies are canonical-checked by actions._body. The engine
    builds the remaining state from integer ticks/ids/counts and str/bool/None/list/
    dict values. Thus these records already meet canonical_json's type constraints;
    this skips only its type walk, using exactly the same JSON encoder/options.
    Public writer methods retain canonical_json validation.
    """
    return json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


class ReplayWriter:
    """Stream canonical records to a partial file, publishing only after fsync.

    retain=False bounds writer memory independently of episode length. With no
    path, records are always retained, preserving the in-memory writer API.
    bytes_written counts uncompressed canonical line bytes submitted to output.
    """

    def __init__(
        self, path: str | os.PathLike[str] | None, *, gzip: bool = True, retain: bool = True
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.partial = self.path.with_name(self.path.name + ".partial") if self.path is not None else None
        self.gzip = gzip
        self.retain = retain or self.path is None
        self.records: list[dict] = []
        self.previous: str | None = None
        self.last_record: dict | None = None
        self.record_count = 0
        self.bytes_written = 0
        self.closed = False
        self._raw = None
        self._stream = None

    def _append(self, record: dict, *, trusted: bool = False) -> None:
        if self.closed:
            raise RuntimeError("replay is closed")
        if self.path is not None:
            data = (_engine_json(record) if trusted else canonical_json(record)) + b"\n"
            try:
                if self._stream is None:
                    self._raw = self.partial.open("wb")
                    self._stream = (
                        gzip_module.GzipFile(filename="", mode="wb", fileobj=self._raw, mtime=0)
                        if self.path.name.endswith(".gz") and self.gzip
                        else self._raw
                    )
                self._stream.write(data)
            except OSError as exc:
                self._fail(exc)
            self.bytes_written += len(data)
        if self.retain:
            self.records.append(record)
        self.last_record = record
        self.record_count += 1

    def write_header(self, header: dict) -> None:
        if self.record_count:
            raise RuntimeError("replay header already written")
        snapshot = deepcopy(header)
        self._append(snapshot)
        self.previous = canonical_hash(snapshot)

    def write_tick(self, body: dict) -> dict:
        return self._write_chained(body)

    def write_keyframe(self, body: dict) -> dict:
        return self._write_chained(body)

    def _write_engine_tick(self, body: dict) -> dict:
        return self._write_chained(body, trusted=True)

    def _write_engine_keyframe(self, tick: int, state: dict) -> dict:
        return self._write_chained(
            {
                "type": "keyframe",
                "t": tick,
                "state": state,
                "state_hash": hashlib.sha256(_engine_json(state)).hexdigest(),
            },
            trusted=True,
        )

    def _write_chained(self, body: dict, *, trusted: bool = False) -> dict:
        if self.previous is None:
            raise RuntimeError("header must be written first")
        clean = dict(body)
        clean.pop("h", None)
        record = dict(clean)
        record["h"] = (
            hashlib.sha256(bytes.fromhex(self.previous) + _engine_json(clean)).hexdigest()
            if trusted
            else chain_hash(self.previous, clean)
        )
        self._append(record, trusted=trusted)
        self.previous = record["h"]
        return record

    def write_footer(self, *, ticks: int, status: str, engine_metrics: dict) -> dict:
        if self.closed:
            raise RuntimeError("replay is closed")
        if self.previous is None:
            raise RuntimeError("header must be written first")
        footer = {
            "type": "footer",
            "ticks": ticks,
            "status": status,
            "fingerprint": self.previous,
            "engine_metrics": engine_metrics,
        }
        # cbr/0.2: seal ticks, status and engine_metrics into the chain. `previous` (the trace
        # fingerprint) is deliberately not advanced.
        footer["seal"] = footer_seal(footer)
        self._append(footer)
        self._flush()
        self.closed = True
        return footer

    def _flush(self) -> None:
        if self.path is None:
            return
        try:
            if self._stream is not self._raw:
                self._stream.close()
            self._raw.flush()
            os.fsync(self._raw.fileno())
            self._raw.close()
            os.replace(self.partial, self.path)
        except OSError as exc:
            self._fail(exc)
        self._stream = self._raw = None

    def _fail(self, exc: OSError) -> None:
        self.closed = True
        for handle in (self._stream, self._raw):
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
        self._stream = self._raw = None
        # A failed replay is never read again; left behind it only fills the disk that failed.
        removed = "removed"
        try:
            os.unlink(self.partial)
        except FileNotFoundError:
            pass
        except OSError:
            removed = "could not be removed"
        raise ReplayWriteError(
            f"replay write failed for {self.path} (partial {self.partial} {removed}): {exc}"
        ) from exc


def iter_replay(path: str | os.PathLike[str]) -> Iterator[dict]:
    """Read lazily; at most 4 MiB per decompressed UTF-8 line, including LF."""
    replay_path = Path(path)
    opener = gzip_module.open if replay_path.name.endswith(".gz") else open
    with opener(replay_path, "rb") as handle:
        line_number = 0
        while line := handle.readline(MAX_REPLAY_LINE_BYTES + 1):
            line_number += 1
            if len(line) > MAX_REPLAY_LINE_BYTES:
                raise ValueError(f"replay {replay_path}: line {line_number} exceeds 4 MiB limit")
            if line.strip():
                try:
                    yield json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                    raise ValueError(
                        f"replay {replay_path}: invalid JSON on line {line_number}: {exc}"
                    ) from exc


def read_replay(path: str | os.PathLike[str]) -> list[dict]:
    return list(iter_replay(path))
