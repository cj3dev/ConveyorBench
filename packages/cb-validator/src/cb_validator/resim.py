"""Independent re-simulation of an cbr/0.2 replay against its scenario (spec 03 section 7, spec 07 section 5).

The submitted action list of every tick is reconstructed from act.ok and act.rej, every action is re-validated,
the validator's own simulator runs the accepted actions, and every recorded field (ev, act, rf, mv, tx, dl, dep,
st, vio, note, keyframes, the hash chain, header and footer) is compared. Each mismatch becomes an error string
naming the tick (or record) and the field. Nothing here raises on malformed input.
"""

from __future__ import annotations

import contextlib
import json
import zlib
from dataclasses import dataclass, field

from .canon import (
    OLDER_REPLAY_FORMATS,
    REPLAY_FORMAT,
    CanonicalError,
    chain_step,
    footer_seal,
    header_chain,
    sha256_hex,
)
from .rules import (
    ACTION_ERROR_CODES,
    MAX_ACTIONS_PER_EPISODE,
    MAX_ACTIONS_PER_TICK,
    Model,
    ScenarioError,
    is_anchor,
    is_int,
    is_nonneg_int,
    is_printable,
    load_scenario,
)
from .sim import OPAQUE, OPAQUE_NOTE, Simulator, keyframe_due, make_header

EPISODE_STATUSES = ("OK", "CONTROLLER_CRASH", "CONTROLLER_TIMEOUT", "PROTOCOL_ERROR", "RESOURCE_LIMIT",
                    "EVAL_INFRA_ERROR")
TICK_KEYS = frozenset(("type", "t", "ev", "act", "rf", "mv", "tx", "dl", "dep", "st", "vio", "note", "h"))
KEYFRAME_KEYS = frozenset(("type", "t", "state", "state_hash", "h"))
FOOTER_KEYS = frozenset(("type", "ticks", "status", "fingerprint", "engine_metrics", "seal"))
HEADER_KEYS = frozenset(("type", "format", "engine_version", "rules_version", "scenario_id", "scenario_sha256",
                         "controller", "controller_seed", "horizon", "keyframe_every", "layout", "destinations",
                         "trucks", "objectives"))
COMPARED_TICK_FIELDS = ("ev", "act", "rf", "mv", "tx", "dl", "dep", "st", "vio")
MAX_ERRORS = 1000
MAX_MESSAGE_BYTES = 512                 # one diagnostic message (UTF-8), truncated with "..."
MAX_DIAGNOSTIC_BYTES = 2 ** 20          # all retained errors (and, separately, all infos) of one run
# Per-file caps admit 2x the largest replay a legitimate in-budget episode can produce (spec 04 sections 7-8:
# ~100 MB uncompressed, ~5M JSON values). Memory does not depend on them: re-simulation streams record by record.
MAX_COMPRESSED_BYTES = 64 * 2 ** 20
MAX_DECOMPRESSED_BYTES = 256 * 2 ** 20
MAX_LINE_BYTES = 4 * 2 ** 20            # keyframes are tens of KiB
MAX_RECORDS = 50_000
MAX_PHYSICAL_LINES = 1_000_000          # every line incl. blank ones (20x MAX_RECORDS): bounds per-line work
READ_CHUNK = 2 ** 20
BOMB_CHECK_AFTER = 32 * 2 ** 20   # past this much decompressed output a gzip replay must stay under BOMB_RATIO
BOMB_RATIO = 500                  # legit replays carry a random 64-hex hash per record, far below this ratio
MAX_ACTION_INDEX = 10 ** 9
# Decoded-value budgets. Byte caps alone let a line decode into ~30x its size in Python objects (e.g. arrays of
# {"x":[]}), so every line is costed before json.loads from its raw structural bytes: CONTAINER_COST per '[' or
# '{', VALUE_COST per ',' or ':' (one more value or key), plus the line length (string payload). Punctuation inside
# strings is counted too, so the estimate only over-states. Measured CPython costs: 64-192 B per container,
# 8-52 B per scalar. Legitimate replays estimate at ~15 bytes per input byte.
CONTAINER_COST = 128
VALUE_COST = 48
MAX_RECORD_DECODED = 96 * 2 ** 20    # one record; a MAX_LINE_BYTES line at legitimate density fits
_SKIP = object()   # reader: skip this line (a parsed JSON null is a value, passed on like any other)


@dataclass
class ResimReport:
    errors: list[str]
    per_tick_mismatches: int
    final_state: dict
    infos: list[str] = field(default_factory=list)
    status: str | None = None          # footer status if present and valid
    ticks: int = 0                     # tick records re-simulated
    unverifiable: int = 0              # rejections recorded with a null body (code taken as given)
    errors_dropped: int = 0            # errors omitted by the diagnostic caps (errors[-1] is then the summary)
    controller_name: str | None = None  # header controller.name as recorded
    footer_fingerprint: str | None = None  # the footer's recorded fingerprint field
    fingerprint: str | None = None     # recomputed chain value of the last tick/keyframe record
    model: Model | None = None
    sim: Simulator | None = None


def _strict_eq(a, b) -> bool:
    """Equality that distinguishes 1 / 1.0 / true and list order (Python == does not)."""
    try:
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        return False


def _short(v, n: int = 160) -> str:
    try:
        s = json.dumps(v, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        s = repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def clip_message(msg: str, limit: int = MAX_MESSAGE_BYTES) -> str:
    """`msg` cut to at most `limit` UTF-8 bytes (ending in "..." when cut)."""
    if len(msg) * 4 <= limit:
        return msg
    b = msg.encode("utf-8", "backslashreplace")
    if len(b) <= limit:
        return msg
    return b[: limit - 3].decode("utf-8", "ignore") + "..."


def _names(keys) -> str:
    """A bounded rendering of field names from untrusted data: at most 5, each cut to 40 characters."""
    keys = sorted(keys, key=lambda k: (len(k), k))[:6] if len(keys) > 5 else sorted(keys)
    shown = [repr(k if len(k) <= 40 else k[:40] + "...") for k in keys[:5]]
    more = f", +{len(keys) - 5} more" if len(keys) > 5 else ""
    return "[" + ", ".join(shown) + more + "]"


class _Capped:
    """Diagnostics whose memory is independent of replay length: at most MAX_ERRORS messages, each at most
    MAX_MESSAGE_BYTES, together at most MAX_DIAGNOSTIC_BYTES; the rest are counted for a final summary line."""

    def __init__(self, noun: str, *, max_items: int = MAX_ERRORS, max_bytes: int = MAX_DIAGNOSTIC_BYTES,
                 max_message: int = MAX_MESSAGE_BYTES):
        self.items: list[str] = []
        self.bytes = 0
        self.dropped = 0       # messages not kept; rendered once, as the true total, by final()
        self.noun = noun
        self.max_items, self.max_bytes, self.max_message = max_items, max_bytes, max_message

    def add(self, msg: str) -> None:
        if len(self.items) >= self.max_items or self.bytes >= self.max_bytes:
            self.dropped += 1
            return
        msg = clip_message(str(msg), self.max_message)
        n = len(msg.encode("utf-8", "backslashreplace"))
        if self.bytes + n > self.max_bytes:
            self.dropped += 1
            self.bytes = self.max_bytes
            return
        self.items.append(msg)
        self.bytes += n

    def final(self) -> list[str]:
        return self.items + ([f"... and {self.dropped} more {self.noun}"] if self.dropped else [])


def cap_messages(msgs, noun: str = "errors", *, already_dropped: int = 0) -> list[str]:
    """Cap `msgs` (which must not contain a summary line) and render one summary with the true omitted total,
    including `already_dropped` messages that an earlier cap omitted."""
    c = _Capped(noun)
    for m in msgs:
        c.add(m)
    c.dropped += already_dropped
    return c.final()


class _Log:
    def __init__(self):
        self._c = _Capped("errors")
        self.bad_ticks: set = set()

    @property
    def errors(self) -> list[str]:
        return self._c.items

    def err(self, msg: str, tick: int | None = None) -> None:
        if tick is not None:
            self.bad_ticks.add(tick)
        self._c.add(msg)

    def final(self) -> list[str]:
        return self._c.final()


class ReplayReadError(ValueError):
    """The replay file could not be read within the safety caps or contains unparseable lines."""


def _outside_strings(line: bytes) -> bytes:
    """The bytes of `line` that lie outside JSON string literals, by one linear pass (no regex backtracking).

    Splitting on '"' gives alternating outside/inside runs; a quote is escaped (does not end the string) iff the
    run before it ends in an odd number of backslashes. Without any backslash every quote is structural, so the
    common case is pure C-speed slicing. Malformed input (an unterminated string) only makes the estimate
    smaller for the remainder, and json.loads rejects such a line anyway.
    """
    if b'"' not in line:
        return line
    parts = line.split(b'"')
    if b"\\" not in line:
        return b"".join(parts[0::2])
    out = [parts[0]]
    inside = False
    prev = parts[0]
    for p in parts[1:]:
        if not inside:
            inside = True                      # an opening quote: p is string content
        elif (len(prev) - len(prev.rstrip(b"\\"))) % 2 == 0:
            inside = False                     # an unescaped closing quote: p is outside text
            out.append(p)
        prev = p
    return b"".join(out)


def decoded_cost(line: bytes) -> int:
    """Upper-bound estimate (bytes) of the Python objects json.loads(line) would build, from the structural
    characters outside string literals (string payload is covered by the line length); linear."""
    bare = _outside_strings(line)
    containers = bare.count(b"[") + bare.count(b"{")
    values = bare.count(b",") + bare.count(b":") + 1
    return CONTAINER_COST * containers + VALUE_COST * values + len(line)


def _bad_const(c):
    raise ValueError(f"non-finite number {c}")


BLANK_WS = b" \t\r"                    # JSON whitespace other than the line terminator (VT and FF are not)
GZIP_IN_CHUNK = 64 * 2 ** 10            # source read size
GZIP_SLICE = 4 * 2 ** 10                # zlib is always fed fixed slices of this many input bytes (see _gunzip)
MAX_GZIP_MEMBERS = 10_000               # legitimate replays are one member (or a few concatenated)
MAX_GZIP_BYTES_WITHOUT_OUTPUT = 4 * 2 ** 20  # output-free input: padding and output-free decompress calls


class _ReadProblem(Exception):
    """Any failure of the byte-to-record layer; becomes exactly one reader diagnostic. Only instances of exactly
    this class, raised here, are trusted (a caller may raise a subclass from its own objects)."""


# Process-control exceptions pass through every boundary: interrupting or exiting the process, or closing a
# generator, is never turned into a diagnostic. Every other exception from caller-supplied objects is contained.
_PROPAGATE = (KeyboardInterrupt, SystemExit, GeneratorExit)


def _message(exc: _ReadProblem) -> str:
    """The diagnostic of a _ReadProblem raised by this module (its first argument is a str we built). A caller can
    raise an exact _ReadProblem from its own objects; a malformed one becomes a generic reader diagnostic."""
    args = exc.args
    if len(args) == 1 and type(args[0]) is str and args[0].startswith("replay"):   # "replay:" or "replay line N:"
        return args[0]
    return "replay: read failed (malformed reader error)"


def _type_name(obj) -> str:
    """The name of obj's type for a diagnostic; a hostile metaclass must not escape while being named."""
    try:
        name = type(obj).__name__
        return name if type(name) is str else "object"
    except BaseException as exc:  # untrusted objects from a caller's stream
        if issubclass(type(exc), _PROPAGATE):   # type() cannot be spoofed
            raise
        return "object"


def _describe(exc: BaseException) -> str:
    """'Type: message' for a diagnostic, even when the exception's own __str__ or class name misbehaves."""
    try:
        text = str(exc)
        return f"{_type_name(exc)}: {text[:120] if type(text) is str else 'unprintable exception'}"
    except BaseException as err:  # a hostile exception must not escape while being described
        if issubclass(type(err), _PROPAGATE):   # type() cannot be spoofed
            raise
        return f"{_type_name(exc)}: unprintable exception"


def _read(f, n: int) -> bytes:
    """At most n bytes; b"" only at EOF. Whatever a caller's stream does (raise anything, return None from a
    non-blocking read, text, an unconvertible buffer or too many bytes) is one read failure, never an early EOF
    or an escaping exception: a partial replay must not be scored."""
    try:
        data = f.read(n)
        if data is not None and type(data) is not bytes and not isinstance(data, str):
            # Buffer protocol only (bytearray, memoryview, subclasses): never bytes(int), never __bytes__.
            data = memoryview(data).tobytes()
    except BaseException as exc:  # the caller's stream is untrusted code at a trust boundary
        if issubclass(type(exc), _PROPAGATE):   # type() cannot be spoofed
            raise
        raise _ReadProblem(f"replay: read failed ({_describe(exc)})") from None
    if data is None:
        raise _ReadProblem("replay: read failed (no data before EOF from a non-blocking stream; a blocking binary "
                           "stream is required)")
    if type(data) is not bytes:
        raise _ReadProblem(f"replay: read failed (read returned {_type_name(data)}; a binary stream is required)")
    if len(data) > n:
        raise _ReadProblem(f"replay: read failed (read returned {len(data)} bytes, more than the {n} requested)")
    return data


def _gunzip(f, first: bytes, cap: dict):
    """Decompressed output of a (multi-member) gzip stream, each chunk <= READ_CHUNK.

    zlib.decompressobj(wbits=31) per member with decompress(data, max_length) so output per call is bounded;
    zlib checks headers, CRC32, ISIZE and garbage. Zero padding after a member is tolerated, as by the gzip module.

    Determinism: source reads are buffered and zlib is fed fixed GZIP_SLICE-byte slices at fixed stream offsets,
    so the sequence of decompress calls, and therefore every cap decision below, depends only on the bytes, never
    on how the caller's stream splits its reads.

    Caps, all at byte positions: compressed input fed to zlib (the stream is processed up to the cap; input that
    continues past it is the cap error; read-ahead is at most one slice plus one read); gzip members; output-free
    input, i.e. zero padding between members plus the input consumed by every decompress call that produced no
    output, reset by any output. A call that produces output can absorb at most one slice (4 KiB) of output-free
    input after that output, so the output-free cap holds up to that slack. It is defence in depth: replays
    written by the engine are one member without padding or empty blocks, and the 64 MiB compressed cap bounds
    total decoding work. Measured worst case for crafted input: about 6.6 s CPU for a single member that mixes
    sparse output with empty dynamic-Huffman blocks (Codex re-check of round 12); 60 MiB of empty fixed-Huffman
    blocks about 1.8 s; 64 MiB of empty stored blocks 0.2 s, of zero padding 0.45 s, of FNAME 0.1 s.
    """
    d = zlib.decompressobj(31)
    members, idle, started, drain = 1, 0, False, False
    buf, fed, eof = bytearray(first), 0, False
    data = b""
    while True:
        if not data and not drain:
            while len(buf) < GZIP_SLICE and not eof:   # read-ahead never exceeds one slice plus one read
                chunk = _read(f, GZIP_IN_CHUNK)
                if not chunk:
                    eof = True
                    break
                buf += chunk
            if not buf:
                if started and not d.eof:
                    raise _ReadProblem("replay: corrupt gzip stream (truncated member)")
                return
            if fed >= cap["compressed"]:   # input continues past the cap: a byte position, not a read boundary
                raise _ReadProblem(f"replay: compressed input exceeds the {cap['compressed']}-byte cap")
            take = min(GZIP_SLICE, cap["compressed"] - fed)
            data = bytes(buf[:take])
            del buf[:take]
            fed += len(data)
        if d.eof:
            rest = data.lstrip(b"\x00")
            idle += len(data) - len(rest)
            data = rest
            if idle > MAX_GZIP_BYTES_WITHOUT_OUTPUT:
                raise _ReadProblem(f"replay: gzip stream consumed more than {MAX_GZIP_BYTES_WITHOUT_OUTPUT} compressed "
                                   f"bytes without output")
            if not data:
                continue
            members += 1
            if members > MAX_GZIP_MEMBERS:
                raise _ReadProblem(f"replay: more than {MAX_GZIP_MEMBERS} gzip members")
            d = zlib.decompressobj(31)
            started = False
        try:
            out = d.decompress(data, READ_CHUNK)
        except zlib.error as exc:
            raise _ReadProblem(f"replay: corrupt gzip stream ({str(exc)[:120]})") from None
        rest = d.unused_data if d.eof else d.unconsumed_tail
        used = len(data) - len(rest)
        started = started or used > 0
        data = rest
        drain = len(out) == READ_CHUNK and not d.eof   # output may still be pending inside zlib
        cap["ratio_in"] = fed - len(data)                # compressed bytes consumed so far: also byte-determined
        if out:
            idle = 0
            yield out
        else:
            idle += used
            if idle > MAX_GZIP_BYTES_WITHOUT_OUTPUT:
                raise _ReadProblem(f"replay: gzip stream consumed more than {MAX_GZIP_BYTES_WITHOUT_OUTPUT} compressed "
                                   f"bytes without output")


def _plain(f, first: bytes):
    if first:
        yield first
    while True:
        chunk = _read(f, READ_CHUNK)
        if not chunk:
            return
        yield chunk


def _open_source(src, owned: bool, cap: dict):
    """(file object, is_gzip, chunk generator) for a path (owned: opened and later closed here) or a binary file
    object (gzip by magic bytes)."""
    f = open(src, "rb") if owned else src  # noqa: SIM115 - closed by iter_replay
    first = b""
    try:
        while len(first) < 2:   # a short read must not hide the gzip magic
            more = _read(f, 2 - len(first))
            if not more:
                break
            first += more
    except BaseException:
        if owned:
            f.close()
        raise
    if first == b"\x1f\x8b":
        return f, True, _gunzip(f, first, cap)
    return f, False, _plain(f, first)


def iter_replay(path, errors: list, *, max_compressed: int = MAX_COMPRESSED_BYTES,
                max_decompressed: int = MAX_DECOMPRESSED_BYTES, max_line: int = MAX_LINE_BYTES,
                max_records: int = MAX_RECORDS, max_record_cost: int = MAX_RECORD_DECODED,
                max_lines: int = MAX_PHYSICAL_LINES):
    """Yield the JSON values of a .cbr.jsonl or .cbr.jsonl.gz replay (a path or a binary file object) one at a
    time, appending every read problem to `errors`. Nothing is retained between records.

    Two small layers. Bytes: plaintext reads or the _gunzip member loop, under caps on compressed bytes,
    decompressed bytes, gzip members, compressed bytes without output and the expansion ratio (BOMB_RATIO past
    BOMB_CHECK_AFTER). Lines: one state machine over each new chunk that looks at every byte O(1) times
    (bytes.find for b"\n" from the current offset; retained bytes are never rescanned). It tracks the current
    physical line's length across chunks and refuses it the moment it exceeds max_line (whitespace or not),
    counts physical lines toward max_lines including a final unterminated line, and treats a line as blank only
    if it consists solely of JSON whitespace. Each non-blank line is costed with decoded_cost() before
    json.loads (over max_record_cost: error, line skipped); an unparseable line is an error naming its line
    number, and reading continues until MAX_ERRORS bad lines. Every read failure of any kind (open, read, gzip,
    any cap) becomes exactly one "replay: ..." diagnostic and ends reading. Record-shape checks live in
    Resimulator, so score() and score_file() treat every record identically.
    """
    cap = {"compressed": max_compressed, "ratio_in": 0}
    try:
        owned = getattr(path, "read", None) is None   # decided once; a hostile attribute may raise anything
    except BaseException as exc:  # untrusted caller object
        if issubclass(type(exc), _PROPAGATE):   # type() cannot be spoofed
            raise
        errors.append(f"replay: read failed ({_describe(exc)})")
        return
    try:
        f, is_gz, source = _open_source(path, owned, cap)
    except BaseException as exc:  # open() on a caller's path, or the first read
        if issubclass(type(exc), _PROPAGATE):   # type() cannot be spoofed
            raise
        # Only a _ReadProblem raised by this module is trusted; a caller can raise a subclass from __fspath__.
        errors.append(_message(exc) if type(exc) is _ReadProblem else f"replay: cannot open ({_describe(exc)})")
        return
    st = {"lineno": 0, "records": 0, "bad": 0}

    def parse(line: bytes):
        """The value on a completed line, or _SKIP for a blank or bad line; raises _ReadProblem to stop."""
        st["lineno"] += 1
        lineno = st["lineno"]
        if lineno > max_lines:
            raise _ReadProblem(f"replay: more than {max_lines} physical lines (blank lines included; stopped at line "
                               f"{lineno})")
        if not line.translate(None, BLANK_WS):
            return _SKIP

        def bad(msg: str):
            st["bad"] += 1
            if st["bad"] > MAX_ERRORS:
                raise _ReadProblem(f"replay: more than {MAX_ERRORS} bad lines (unparseable lines or lines over the "
                                   f"decoded budget; stopped at line {lineno})")
            errors.append(f"replay line {lineno}: {msg}")
            return _SKIP

        cost = decoded_cost(line)
        if cost > max_record_cost:
            return bad(f"decodes to an estimated {cost} bytes, over the {max_record_cost}-byte per-record decoded "
                       f"budget (skipped)")
        try:
            obj = json.loads(line.decode("utf-8"), parse_constant=_bad_const)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError) as exc:
            return bad(f"unparseable ({type(exc).__name__}: {str(exc)[:120]})")
        if st["records"] >= max_records:  # every record, including a final line without a newline
            raise _ReadProblem(f"replay: more than {max_records} records (stopped at line {lineno})")
        st["records"] += 1
        return obj

    parts: list = []          # pieces of the current physical line (it may span chunks)
    line_len = 0
    total = 0
    try:
        with contextlib.ExitStack() as stack:
            if owned:
                stack.enter_context(f)    # close files this function opened; leave callers' objects alone
            for chunk in source:
                # The content cap acts at a byte position: the lines that end within the first max_decompressed
                # bytes are processed, then reading stops, whatever the chunk boundaries.
                over = len(chunk) > max_decompressed - total
                if over:
                    chunk = chunk[:max_decompressed - total]
                total += len(chunk)
                if is_gz and total > BOMB_CHECK_AFTER and total > BOMB_RATIO * max(cap["ratio_in"], 1):
                    raise _ReadProblem(f"replay: gzip expands more than {BOMB_RATIO}:1 (decompression bomb; stopped after "
                                       f"line {st['lineno']})")
                pos, n = 0, len(chunk)
                while pos < n:
                    nl = chunk.find(b"\n", pos)
                    end = n if nl < 0 else nl
                    line_len += end - pos
                    if line_len > max_line:
                        raise _ReadProblem(f"replay line {st['lineno'] + 1}: longer than the {max_line}-byte cap")
                    if nl < 0:
                        if end > pos:
                            parts.append(chunk[pos:end])
                        break
                    if parts:
                        parts.append(chunk[pos:nl])
                        line = b"".join(parts)
                        parts = []
                    else:
                        line = chunk[pos:nl]
                    line_len = 0
                    pos = nl + 1
                    rec = parse(line)
                    if rec is not _SKIP:
                        yield rec
                if over:
                    raise _ReadProblem(f"replay: content exceeds the {max_decompressed}-byte cap (stopped after line "
                                       f"{st['lineno']})")
            if parts:   # a final line without a trailing newline: the same line, record and parse checks
                line = b"".join(parts)
                parts = []
                rec = parse(line)
                if rec is not _SKIP:
                    yield rec
    except _ReadProblem as exc:   # raised by this module: _read converts every caller exception into its own
        errors.append(_message(exc))
    except OSError as exc:   # e.g. closing a file this function opened
        errors.append(f"replay: read failed ({_describe(exc)})")


def load_replay(path, **caps) -> tuple[list, list[str]]:
    """Read a whole replay into memory (tests and small tools; scoring streams via iter_replay).
    Returns (records, errors); the caps are those of iter_replay."""
    errors: list[str] = []
    records = list(iter_replay(path, errors, **caps))
    return records, errors


def read_replay(path) -> list[dict]:
    """Like load_replay but raises ReplayReadError on any read error."""
    records, errors = load_replay(path)
    if errors:
        raise ReplayReadError("; ".join(errors[:5]))
    return records


# ------------------------------------------------------------------ helpers


def is_sha256(v) -> bool:
    """Schema Sha256: 64 lowercase hex digits."""
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _chain(prev: str | None, rec: dict, where: str, log: _Log, tick: int | None) -> str | None:
    try:
        expect = chain_step(prev, rec) if prev is not None else None
    except (CanonicalError, ValueError, TypeError) as exc:
        log.err(f"{where}: hash chain: record is not canonicalizable ({exc})", tick)
        return rec.get("h") if isinstance(rec.get("h"), str) else None
    if expect is not None and rec.get("h") != expect:
        log.err(f"{where}: hash chain broken: h is {_short(rec.get('h'), 20)}, expected {expect[:16]}...", tick)
    return expect


def _reconstruct(t: int, act, log: _Log, infos: list, max_actions: int = MAX_ACTIONS_PER_TICK):
    """Rebuild the submitted action list of tick t from act.ok / act.rej. Returns ([(index, body)], opaque)."""
    entries: dict = {}
    if not isinstance(act, dict) or not isinstance(act.get("ok"), list) or not isinstance(act.get("rej"), list):
        log.err(f"tick {t}: act is malformed", t)
        return [], {}
    for e in act["ok"]:
        if not (isinstance(e, list) and len(e) == 2 and is_int(e[0]) and 0 <= e[0] < MAX_ACTION_INDEX):
            log.err(f"tick {t}: act.ok entry malformed: {_short(e, 60)}", t)
            continue
        if e[0] in entries:
            log.err(f"tick {t}: act index {e[0]} recorded twice", t)
            continue
        entries[e[0]] = ("ok", e[1], None)
    for e in act["rej"]:
        if not (isinstance(e, list) and len(e) == 3 and is_int(e[0]) and 0 <= e[0] < MAX_ACTION_INDEX
                and e[1] in ACTION_ERROR_CODES):
            log.err(f"tick {t}: act.rej entry malformed: {_short(e, 60)}", t)
            continue
        if e[0] in entries:
            log.err(f"tick {t}: act index {e[0]} recorded twice", t)
            continue
        if e[1] == "E_TOO_MANY_ACTIONS" and e[0] != max_actions:
            # verifiable even without a body: the one excess marker sits at index max_actions_per_tick
            log.err(f"tick {t}: E_TOO_MANY_ACTIONS at index {e[0]} (legal only at index {max_actions})", t)
        entries[e[0]] = ("rej", e[2], e[1])
    if entries and max(entries) + 1 != len(entries):
        log.err(f"tick {t}: act indices are not contiguous from 0 ({len(entries)} entries, max {max(entries)})", t)
    pairs, opaque = [], {}
    for i in sorted(entries):
        kind, body, code = entries[i]
        if kind == "rej" and body is None:
            pairs.append((i, OPAQUE))
            opaque[i] = code
            infos.append(f"tick {t}: action {i} rejected as {code} without a recorded body (unverifiable)")
        else:
            pairs.append((i, body))
    return pairs, opaque


def _notes_match(mine: list, rec) -> bool:
    if not isinstance(rec, list) or len(rec) != len(mine):
        return False
    for m, r in zip(mine, rec):
        if m[0] == OPAQUE_NOTE:
            # displayed truncated note whose body was not recorded: only its shape can be checked, with the same
            # anchor rule a note action passes (schema Anchor, ItemId range) or no anchor at all
            if not (isinstance(r, list) and len(r) == 2 and is_printable(r[0]) and len(r[0]) == 200
                    and (r[1] is None or is_anchor(r[1]))):
                return False
            continue
        if not _strict_eq(m, r):
            return False
    return True


def _compare_tick(t: int, rec: dict, mine: dict, log: _Log) -> None:
    keys = set(rec)
    if keys != TICK_KEYS:
        log.err(f"tick {t}: record fields wrong (missing {_names(TICK_KEYS - keys)}, extra {_names(keys - TICK_KEYS)})",
                t)
    for f in COMPARED_TICK_FIELDS:
        if not _strict_eq(rec.get(f), mine[f]):
            log.err(f"tick {t}: {f} mismatch: validator {_short(mine[f])} vs replay {_short(rec.get(f))}", t)
    if not _notes_match(mine["note"], rec.get("note")):
        shown = [n if n[0] != OPAQUE_NOTE else ["<unrecorded note, 200 chars>", "?"] for n in mine["note"]]
        log.err(f"tick {t}: note mismatch: validator {_short(shown)} vs replay {_short(rec.get('note'))}", t)


def _check_header(hdr: dict, model: Model, log: _Log, infos: list) -> None:
    fmt = hdr.get("format")
    if isinstance(fmt, str) and fmt in OLDER_REPLAY_FORMATS:
        # said first and in words: every later complaint about this file follows from it
        log.err(f"header: this replay is in the older format {fmt}; this validator reads {REPLAY_FORMAT} only "
                "(its footer is sealed into the hash chain). Record the episode again in the current format")
    keys = set(hdr)
    if keys != HEADER_KEYS:
        log.err(f"header: fields wrong (missing {_names(HEADER_KEYS - keys)}, extra {_names(keys - HEADER_KEYS)})")
    seed = hdr.get("controller_seed")
    if not (is_int(seed) and 0 <= seed <= 9007199254740991):
        log.err("header: controller_seed is not an integer in 0..2^53-1")
        seed = 0
    ctrl = hdr.get("controller")
    if not (isinstance(ctrl, dict) and is_printable(ctrl.get("name")) and len(ctrl["name"]) <= 200
            and set(ctrl) <= {"name", "submission_sha256"}):
        log.err("header: controller is malformed")
    elif "submission_sha256" in ctrl and not is_sha256(ctrl["submission_sha256"]):
        log.err(f"header: controller.submission_sha256 {_short(ctrl['submission_sha256'], 80)} is not a Sha256")
    if not isinstance(hdr.get("engine_version"), str):
        log.err("header: engine_version is not a string")
    if not isinstance(hdr.get("rules_version"), str):
        log.err(f"header: rules_version {_short(hdr.get('rules_version'), 40)} is not a string")
    expect = make_header(model, controller_seed=seed, controller_name="")
    if not _strict_eq(fmt, REPLAY_FORMAT) and not (isinstance(fmt, str) and fmt in OLDER_REPLAY_FORMATS):
        log.err(f"header: format {_short(fmt, 40)} is not {REPLAY_FORMAT}")
    for k in ("scenario_id", "scenario_sha256", "horizon", "keyframe_every", "layout", "destinations",
              "trucks", "objectives"):
        if not _strict_eq(hdr.get(k), expect[k]):
            log.err(f"header: {k} does not match the scenario (replay {_short(hdr.get(k), 80)})")
    if isinstance(hdr.get("rules_version"), str) and hdr.get("rules_version") != model.raw.get("rules_version"):
        infos.append(f"header: rules_version {hdr.get('rules_version')!r} differs from the scenario's "
                     f"{model.raw.get('rules_version')!r}")


def _check_footer(footer: dict, n_ticks: int, prev: str | None, sim: Simulator, model: Model, log: _Log,
                  infos: list):
    keys = set(footer)
    if keys != FOOTER_KEYS:
        log.err(f"footer: fields wrong (missing {_names(FOOTER_KEYS - keys)}, extra {_names(keys - FOOTER_KEYS)})")
    status = footer.get("status")
    if status not in EPISODE_STATUSES:
        log.err(f"footer: status {_short(status, 40)} is not an EpisodeStatus")
        status = None
    if not _strict_eq(footer.get("ticks"), n_ticks):
        log.err(f"footer: ticks is {_short(footer.get('ticks'), 20)} but the replay has {n_ticks} tick records")
    if status == "OK" and n_ticks != model.horizon:
        log.err(f"footer: status OK but only {n_ticks} of {model.horizon} ticks were recorded")
    fp = footer.get("fingerprint")
    if not is_sha256(fp):
        log.err(f"footer: fingerprint {_short(fp, 20)} is not a Sha256")
    elif prev is not None and fp != prev:
        log.err(f"footer: fingerprint {_short(fp, 20)} is not the last chain value")
    # The seal binds ticks, status and engine_metrics to the chain (cbr/0.2). A missing or wrong seal is an
    # error like a broken h: without it the footer could be edited without touching any hash.
    seal = footer.get("seal")
    if "seal" not in footer:
        log.err("footer: seal is missing (the footer is not sealed into the hash chain)")
    elif not is_sha256(seal):
        log.err(f"footer: seal {_short(seal, 20)} is not a Sha256")
    elif is_sha256(fp):
        try:
            expect_seal = footer_seal(footer)
        except (CanonicalError, ValueError, TypeError) as exc:
            log.err(f"footer: seal: the footer is not canonicalizable ({exc})")
        else:
            if seal != expect_seal:
                log.err(f"footer: seal does not verify: it is {seal[:16]}..., expected {expect_seal[:16]}... "
                        "(ticks, status, fingerprint or engine_metrics differ from what was sealed)")
    em = footer.get("engine_metrics")
    if not isinstance(em, dict):
        log.err("footer: engine_metrics is not an object")
    else:
        # schema: an object of NonNegInt values (any key); keys naming a validator counter are cross-checked
        for k in sorted(em):
            if not is_nonneg_int(em[k]):
                log.err(f"footer: engine_metrics.{_short(k, 40)} = {_short(em[k], 20)} is not a NonNegInt")
        for k, v in sim.counters.items():
            if k in em and is_nonneg_int(em[k]) and em[k] != v:
                log.err(f"footer: engine_metrics.{k} = {em[k]} but the validator counts {v}")
        unknown = sorted(k for k in em if k not in sim.counters)
        if unknown:
            infos.append(f"footer: engine_metrics keys not cross-checked: {_short(unknown, 120)}")
    return status


# ------------------------------------------------------------------ entry point


class _Infos:
    """Info notes, capped like errors so a long replay cannot grow them without bound."""

    def __init__(self):
        self._c = _Capped("infos")

    def append(self, msg) -> None:
        self._c.add(msg)

    def __iter__(self):
        return iter(self._c.items)

    def final(self) -> list[str]:
        return self._c.final()


class Resimulator:
    """Streaming re-simulation: feed() one record at a time, then finish().

    Memory is O(one record + simulation state + capped error/info lists): the hash chain keeps only the last
    chain value, keyframes are compared as they arrive, and nothing retains past records.
    """

    def __init__(self, scenario: dict, *, max_actions_per_tick: int = MAX_ACTIONS_PER_TICK):
        self.log = _Log()
        self.infos = _Infos()
        self.fatal: list[str] | None = None
        self.model: Model | None = None
        self.sim: Simulator | None = None
        try:
            self.model = load_scenario(scenario)
        except ScenarioError as exc:
            self.fatal = [f"scenario: {exc}"]
        except Exception as exc:  # noqa: BLE001 - malformed beyond the structural checks; never raise
            self.fatal = [f"scenario: cannot load ({_describe(exc)})"]
        if self.model is not None:
            self.sim = Simulator(self.model, max_actions=max_actions_per_tick, copy_out=False)
        self.pos = 0
        self.prev: str | None = None
        self.n_ticks = 0
        self.kf_due: int | None = None        # tick whose mandatory keyframe has not been seen yet
        self.pending_kf: tuple | None = None  # (pos, t) of an off-grid keyframe: legal only right before an abort footer
        self.footer = None
        self.footer_pos = -1
        self.sim_dead = False
        self.unverifiable = 0
        self.controller_name = None           # header controller.name, if well-formed
        self.submitted = 0                    # lower bound on actions submitted so far this episode
        self.over_limit_tick: int | None = None  # tick at which the episode action limit was exceeded
        self.last_fingerprint = None          # the footer's recorded fingerprint field

    # ---------------------------------------------------------------- per record

    def feed(self, rec) -> None:
        pos = self.pos
        self.pos += 1
        if isinstance(rec, dict):  # metadata used by scoring even when the scenario cannot be loaded
            if pos == 0 and rec.get("type") == "header" and isinstance(rec.get("controller"), dict):
                name = rec["controller"].get("name")
                self.controller_name = name if isinstance(name, str) else None
            elif rec.get("type") == "footer" and self.footer is None:
                fp = rec.get("fingerprint")
                self.last_fingerprint = fp if isinstance(fp, str) else None
        if self.model is None:
            return
        log = self.log
        if pos == 0:
            if not isinstance(rec, dict) or rec.get("type") != "header":
                log.err("record 0: expected the header")
                return
            _check_header(rec, self.model, log, self.infos)
            try:
                self.prev = header_chain(rec)
            except CanonicalError as exc:
                log.err(f"header: not canonicalizable ({exc})")
            return
        if self.footer is not None:
            log.err(f"record {pos}: record after the footer")
            return
        if not isinstance(rec, dict):
            log.err(f"record {pos}: not an object")
            return
        typ = rec.get("type")
        if self.pending_kf is not None and typ != "footer":
            self._unexpected_kf()
        if typ == "tick":
            self._tick(pos, rec)
        elif typ == "keyframe":
            self._keyframe(pos, rec)
        elif typ == "footer":
            self.footer, self.footer_pos = rec, pos
        elif typ == "header":
            log.err(f"record {pos}: second header")
        else:
            log.err(f"record {pos}: unknown record type {_short(typ, 30)}")

    def _unexpected_kf(self) -> None:
        _, t = self.pending_kf
        self.pending_kf = None
        self.log.err(f"keyframe after tick {t}: unexpected keyframe (only due every 60 ticks, at the last tick, "
                     f"or after the last tick of an aborted episode)", t)

    def _tick(self, pos: int, rec: dict) -> None:
        log, H, t = self.log, self.model.horizon, self.n_ticks
        if self.kf_due is not None:
            log.err(f"keyframe after tick {self.kf_due}: missing", self.kf_due)
            self.kf_due = None
        if t >= H:
            log.err(f"record {pos}: tick record beyond the horizon ({H} ticks)")
            return
        if not _strict_eq(rec.get("t"), t):
            log.err(f"tick {t}: record has t={_short(rec.get('t'), 20)}, expected {t}", t)
        self.prev = _chain(self.prev, rec, f"tick {t}", log, t)
        if self.over_limit_tick is not None:
            log.err(f"tick {t}: recorded after the episode action limit ({MAX_ACTIONS_PER_EPISODE}) was exceeded at "
                    f"tick {self.over_limit_tick}", t)
        if not self.sim_dead:
            pairs, opaque = _reconstruct(t, rec.get("act"), log, self.infos, self.sim.max_actions)
            self.unverifiable += len(opaque)
            # every recorded index is a submitted action; an excess marker at index max_actions means at least
            # max_actions + 1 were submitted, which is exactly the entry count. So this is a lower bound.
            self.submitted += len(pairs)
            if self.over_limit_tick is None and self.submitted > MAX_ACTIONS_PER_EPISODE:
                # the runner ends the episode before this message executes (spec 04 sections 7.2 and 8), so a
                # recorded over-limit tick is impossible whatever the footer says
                self.over_limit_tick = t
                log.err(f"tick {t}: at least {self.submitted} actions submitted by this tick, over the "
                        f"{MAX_ACTIONS_PER_EPISODE}-action episode limit; the episode must end before it executes", t)
            try:
                mine = self.sim.run_tick(pairs, opaque=opaque, indexed=True)
            except Exception as exc:  # noqa: BLE001 - defensive: never raise on hostile input
                log.err(f"tick {t}: validator could not re-simulate ({_describe(exc)})", t)
                self.sim_dead = True
            else:
                _compare_tick(t, rec, mine, log)
            for i, msg in self.sim.budget_errors:
                log.err(f"tick {t}: rejected body at index {i}: {msg}", t)
            self.sim.budget_errors.clear()
        self.n_ticks += 1
        if keyframe_due(t, H):
            self.kf_due = t

    def _keyframe(self, pos: int, rec: dict) -> None:
        log = self.log
        last = self.n_ticks - 1
        self.prev = _chain(self.prev, rec, f"keyframe after tick {last}", log, last if last >= 0 else None)
        if self.kf_due is None:
            if last < 0:
                log.err(f"record {pos}: keyframe before any tick")
                return
            self.pending_kf = (pos, last)
        self.kf_due = None
        if set(rec) != KEYFRAME_KEYS:
            log.err(f"keyframe after tick {last}: fields wrong", last)
        if not _strict_eq(rec.get("t"), last):
            log.err(f"keyframe after tick {last}: t is {_short(rec.get('t'), 20)}", last)
        state = rec.get("state")
        try:
            h = sha256_hex(state)
        except CanonicalError:
            h = None
        if h is None or rec.get("state_hash") != h:
            log.err(f"keyframe after tick {last}: state_hash does not match its state", last)
        if not self.sim_dead:
            mine = self.sim.keyframe_state()
            if not _strict_eq(state, mine):
                if isinstance(state, dict):
                    diff = _names([k for k in set(mine) | set(state) if not _strict_eq(state.get(k), mine.get(k))])
                else:
                    diff = "<not an object>"
                log.err(f"keyframe after tick {last}: state mismatch in {diff}", last)

    # ---------------------------------------------------------------- end of stream

    def finish(self) -> ResimReport:
        if self.model is None:
            return ResimReport(errors=list(self.fatal or []), per_tick_mismatches=0, final_state={},
                               controller_name=self.controller_name, footer_fingerprint=self.last_fingerprint)
        log = self.log
        if self.pos == 0:
            log.err("record 0: missing (the replay has no records)")   # "replay:" is the reader's prefix
        if self.kf_due is not None:
            log.err(f"keyframe after tick {self.kf_due}: missing", self.kf_due)
        status = None
        if self.footer is None:
            log.err("footer: missing (truncated replay)")
        else:
            status = _check_footer(self.footer, self.n_ticks, self.prev, self.sim, self.model, log, self.infos)
        if self.pending_kf is not None:
            pos, t = self.pending_kf
            if not (self.footer is not None and status not in (None, "OK") and pos == self.footer_pos - 1
                    and t == self.n_ticks - 1):
                self._unexpected_kf()
        return ResimReport(errors=log.final(), errors_dropped=log._c.dropped, per_tick_mismatches=len(log.bad_ticks),
                           final_state=self.sim.keyframe_state(), infos=self.infos.final(), status=status,
                           ticks=self.n_ticks, fingerprint=self.prev, model=self.model, sim=self.sim,
                           unverifiable=self.unverifiable, controller_name=self.controller_name,
                           footer_fingerprint=self.last_fingerprint)


def resimulate(scenario: dict, records, *, max_actions_per_tick: int = MAX_ACTIONS_PER_TICK) -> ResimReport:
    """Re-simulate an in-memory (or any iterable) sequence of records; see Resimulator."""
    r = Resimulator(scenario, max_actions_per_tick=max_actions_per_tick)
    if isinstance(records, (list, tuple)) or hasattr(records, "__next__"):
        for rec in records:
            r.feed(rec)
    return r.finish()


def resimulate_file(scenario: dict, path, *, max_actions_per_tick: int = MAX_ACTIONS_PER_TICK,
                    **caps) -> tuple[ResimReport, list[str]]:
    """Stream a replay file through the re-simulation without materializing its records.

    Returns (report, read_errors); read errors (caps, unparseable or non-record lines) come from iter_replay."""
    read_errors: list[str] = []
    r = Resimulator(scenario, max_actions_per_tick=max_actions_per_tick)
    for rec in iter_replay(path, read_errors, **caps):
        r.feed(rec)
    return r.finish(), read_errors
