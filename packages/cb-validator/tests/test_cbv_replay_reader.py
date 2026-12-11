"""Hostile replay files: the reader streams under hard caps and reports errors instead of exhausting memory."""

import gzip
import json
import re
import subprocess
import sys
import time
import tracemalloc
import zlib

import pytest
from cb_validator.resim import (
    MAX_DECOMPRESSED_BYTES,
    MAX_LINE_BYTES,
    ReplayReadError,
    load_replay,
    read_replay,
    resimulate,
)
from cb_validator.sim import simulate
from cbv_helpers import ROOT, worked_example


def _gzip_member(data: bytes) -> bytes:
    co = zlib.compressobj(9, zlib.DEFLATED, 31)
    return co.compress(data) + co.flush()


def _timed(path, **kw):
    t0 = time.perf_counter()
    recs, errs = load_replay(path, **kw)
    return recs, errs, time.perf_counter() - t0


def test_gzip_bomb_past_decompressed_cap(tmp_path):
    # 8 MiB of whitespace lines per gzip member, 70 members: ~560 MiB decompressed from well under 1 MiB on disk
    block = (b" " * (2 ** 20 - 1) + b"\n") * 8
    member = _gzip_member(block)
    p = tmp_path / "bomb.cbr.jsonl.gz"
    p.write_bytes(member * 70)
    assert p.stat().st_size < 2 ** 20 and len(block) * 70 > MAX_DECOMPRESSED_BYTES
    recs, errs, dt = _timed(p)
    assert recs == []
    assert len(errs) == 1 and "decompression bomb" in errs[0]
    # Deterministic early-stop property (wall-clock bounds are flaky on a loaded shared host):
    # the 560-line (~560 MiB) bomb must be abandoned within the 128 MiB decompressed cap (<= 128 lines).
    assert int(re.search(r"stopped after line (\d+)", errs[0]).group(1)) <= 128, errs[0]
    assert dt < 10.0, dt
    # the absolute decompressed-size cap still applies on its own
    recs, errs, dt = _timed(p, max_decompressed=16 * 2 ** 20)
    assert recs == [] and len(errs) == 1 and "16777216-byte cap" in errs[0]
    assert int(re.search(r"stopped after line (\d+)", errs[0]).group(1)) <= 17, errs[0]
    assert dt < 10.0, dt


def test_legit_replay_compression_ratio_is_far_below_bomb_ratio():
    from cb_validator.resim import BOMB_RATIO
    from cbv_helpers import RICH_ACTIONS, rich_scenario
    recs = simulate(rich_scenario(), RICH_ACTIONS)
    raw = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in recs).encode()
    assert len(raw) / len(gzip.compress(raw, 9)) < BOMB_RATIO / 10


def test_gzip_bomb_single_endless_line(tmp_path):
    p = tmp_path / "zeros.cbr.jsonl.gz"
    p.write_bytes(_gzip_member(b"0" * (64 * 2 ** 20)))
    recs, errs, dt = _timed(p)
    assert recs == [] and len(errs) == 1 and "line 1" in errs[0] and "cap" in errs[0]
    assert dt < 1.0, dt


def test_overlong_plain_line(tmp_path):
    p = tmp_path / "long.cbr.jsonl"
    p.write_bytes(b'{"type":"header"}\n' + b'"' + b"x" * (MAX_LINE_BYTES + 10) + b'"\n')
    recs, errs, dt = _timed(p)
    assert recs == [{"type": "header"}]
    assert len(errs) == 1 and "line 2" in errs[0] and "cap" in errs[0]
    assert dt < 1.0, dt


@pytest.mark.parametrize("bad,why", [
    (b"{not json", "JSONDecodeError"),
    (b"[" * 200000 + b"]" * 200000, "RecursionError"),
    (b'{"x": NaN}', "non-finite"),
    (b"\xff\xfe\x00", "UnicodeDecodeError"),
])
def test_bad_lines_are_reported_by_line_number(tmp_path, bad, why):
    p = tmp_path / "bad.cbr.jsonl"
    p.write_bytes(b'{"type":"tick","t":0}\n' + bad + b'\n{"type":"tick","t":1}')
    recs, errs, dt = _timed(p)
    assert recs == [{"type": "tick", "t": 0}, {"type": "tick", "t": 1}]
    assert len(errs) == 1 and errs[0].startswith("replay line 2:") and why in errs[0], errs
    assert dt < 1.0, dt
    with pytest.raises(ReplayReadError):
        read_replay(p)


def test_compressed_size_and_record_caps(tmp_path):
    p = tmp_path / "r.cbr.jsonl.gz"
    p.write_bytes(gzip.compress(b'{"type":"tick"}\n' * 10))
    recs, errs = load_replay(p, max_compressed=5)
    assert recs == [] and "compressed" in errs[0]
    recs, errs = load_replay(p, max_records=3)
    assert len(recs) == 3 and "more than 3 records" in errs[0]
    assert load_replay(p) == ([{"type": "tick"}] * 10, [])


def test_truncated_gzip_and_missing_file(tmp_path):
    p = tmp_path / "t.cbr.jsonl.gz"
    p.write_bytes(gzip.compress(b'{"type":"tick"}\n' * 1000)[:-20])
    _recs, errs = load_replay(p)
    assert errs and "gzip" in errs[-1]
    recs, errs = load_replay(tmp_path / "nope.gz")
    assert recs == [] and "cannot open" in errs[0]


def test_valid_replay_round_trips(tmp_path):
    scn = worked_example()
    recs = simulate(scn, {})
    p = tmp_path / "ok.cbr.jsonl.gz"
    p.write_bytes(gzip.compress("".join(json.dumps(r) + "\n" for r in recs).encode()))
    got, errs = load_replay(p)
    assert errs == [] and got == recs
    assert resimulate(scn, got).errors == []


def test_cli_reports_bad_line_as_validator_error(tmp_path):
    scn = worked_example()
    recs = simulate(scn, {})
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(scn), encoding="utf-8")
    rp = tmp_path / "r.cbr.jsonl"
    lines = [json.dumps(r) for r in recs]
    lines.insert(3, "{broken")
    rp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "cb_validator", str(sp), str(rp)], capture_output=True, text=True,
                       check=False, cwd=ROOT, timeout=120)
    assert p.returncode == 2
    res = json.loads(p.stdout)
    assert res["validator_errors"][0].startswith("replay line 4:")
    assert res["success"] is False


def test_unparseable_lines_are_capped_and_stop_reading(tmp_path):
    from cb_validator.resim import MAX_ERRORS, load_replay

    path = tmp_path / "junk.jsonl"
    path.write_bytes(b"{not json\n" * (MAX_ERRORS + 500))
    records, errors = load_replay(path)
    assert records == []
    assert len(errors) == MAX_ERRORS + 1
    assert "unparseable lines" in errors[-1]


def test_caps_are_sized_to_legitimate_replays():
    """Spec 04 sections 7-8 bound a legitimate episode's replay at ~100 MB; the file caps admit 2x that, and
    the per-file cost cap is gone (re-simulation streams)."""
    from cb_validator import resim

    assert resim.MAX_DECOMPRESSED_BYTES == 256 * 2**20
    assert resim.MAX_COMPRESSED_BYTES >= 64 * 2**20
    assert resim.MAX_LINE_BYTES <= 4 * 2**20
    assert resim.MAX_RECORDS == 50_000
    assert not hasattr(resim, "MAX_FILE_DECODED")


# ------------------------------------------------------------------ P3-10: the record cap applies to every append


@pytest.mark.parametrize("gz", [False, True])
def test_record_cap_applies_to_final_line_without_newline(tmp_path, gz):
    data = b'{"type":"tick"}\n' * 3 + b'{"type":"tick"}'
    p = tmp_path / ("r.cbr.jsonl.gz" if gz else "r.cbr.jsonl")
    p.write_bytes(gzip.compress(data) if gz else data)
    recs, errs = load_replay(p, max_records=3)
    assert len(recs) == 3 and len(errs) == 1 and "more than 3 records" in errs[0], (len(recs), errs)
    recs, errs = load_replay(p, max_records=4)
    assert len(recs) == 4 and errs == []


# ------------------------------------------------------------------ P1-2: decoded-value budgets and record shapes

X_OBJS = b"[" + b",".join([b'{"x":[]}'] * 20000) + b"]"     # 180 KB of text, ~5 MB of Python objects


def test_non_record_values_reach_the_shared_resimulator(tmp_path):
    """Round 5: the reader does not filter record shapes (that would make score_file() differ from score());
    the shared re-simulator reports them by record position, identically for both entry points."""
    from cb_validator.score import score_file
    from cbv_helpers import score_checked as score
    p = tmp_path / "arr.cbr.jsonl"
    p.write_bytes(X_OBJS + b"\n" + b'{"type":"tick"}\n' + b'{"type":"nope"}\n' + b'{"type":"footer","x":1}\n'
                  + b'"str"\n')
    recs, errs = load_replay(p)
    assert errs == [] and len(recs) == 5 and recs[1] == {"type": "tick"} and recs[4] == "str"
    scn = worked_example()
    filed, mem = score_file(scn, p, controller="c"), score(scn, recs, controller="c")
    assert filed == mem
    errs = filed["validator_errors"]
    assert "record 0: expected the header" in errs
    assert "record 2: unknown record type \"nope\"" in errs and "record 4: record after the footer" in errs
    assert any(e.startswith("footer: fields wrong") for e in errs)


def test_record_over_the_decoded_budget_is_rejected_before_parsing(tmp_path):
    # one 4 MiB line of empty arrays: within the line cap, but ~90 MB of Python objects if decoded
    n = (MAX_LINE_BYTES - 64) // 3
    line = b'{"type":"tick","ev":[' + b",".join([b"[]"] * n) + b"]}"
    assert len(line) <= MAX_LINE_BYTES
    p = tmp_path / "fat.cbr.jsonl"
    p.write_bytes(b'{"type":"header"}\n' + line + b'\n{"type":"footer"}\n')
    tracemalloc.start()
    recs, errs = load_replay(p)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert recs == [{"type": "header"}, {"type": "footer"}]
    assert len(errs) == 1 and errs[0].startswith("replay line 2:") and "decoded budget" in errs[0], errs
    assert peak < 48 * 2 ** 20, peak


def test_hostile_value_stream_is_scored_with_bounded_memory(tmp_path):
    """Round 3: no per-file cost cap; streaming keeps memory at one record however many such lines follow."""
    from cb_validator.score import score_file
    line = b'{"type":"tick","ev":' + X_OBJS + b"}"
    p = tmp_path / "many.cbr.jsonl.gz"
    p.write_bytes(gzip.compress((line + b"\n") * 30))
    scn = worked_example()
    tracemalloc.start()
    res = score_file(scn, p)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert res["success"] is False and res["validator_errors"]
    assert peak < 48 * 2 ** 20, peak          # ~5 MB of objects per line; retained, 30 lines would be ~150 MB


def test_decoded_budget_admits_legitimate_replays():
    from cb_validator.resim import MAX_RECORD_DECODED, decoded_cost
    from cbv_helpers import RICH_ACTIONS, rich_scenario
    recs = simulate(rich_scenario(), RICH_ACTIONS)
    lines = [json.dumps(r, separators=(",", ":")).encode() for r in recs]
    per_byte = sum(map(decoded_cost, lines)) / sum(map(len, lines))
    assert per_byte < 20
    # a maximal legitimate-density line (MAX_LINE_BYTES) fits the per-record budget
    assert MAX_RECORD_DECODED >= per_byte * MAX_LINE_BYTES
    # punctuation inside strings is payload, not structure (round 5, finding 1): a legitimate tick whose rejected
    # bodies are strings of brackets costs ~its length, far below the per-record budget
    pad = json.dumps([{"op": "teleport", "pad": "[" * 980}] * 900, separators=(",", ":")).encode()
    assert decoded_cost(pad) < 2 * len(pad) < MAX_RECORD_DECODED
    esc = json.dumps(['\\"[{,:' * 100], separators=(",", ":")).encode()      # escaped quotes inside a string
    assert decoded_cost(esc) == decoded_cost(b'[""]') - 4 + len(esc)


# ------------------------------------------------------------------ round 6, finding 1: a JSON null line


@pytest.mark.parametrize("where", [0, 3, "end"])
def test_json_null_line_is_an_invalid_record_in_both_apis(tmp_path, where):
    from cb_validator.score import score_file
    from cbv_helpers import score_checked as score
    scn = worked_example()
    recs = simulate(scn, {})
    pos = len(recs) if where == "end" else where
    recs = recs[:pos] + [None] + recs[pos:]
    text = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in recs).encode()
    plain, gz = tmp_path / "r.cbr.jsonl", tmp_path / "r.cbr.jsonl.gz"
    plain.write_bytes(text)
    gz.write_bytes(gzip.compress(text))
    mem = score(scn, recs, controller="c")
    assert mem["success"] is False and mem["validator_errors"]
    for p in (plain, gz):
        assert score_file(scn, p, controller="c") == mem


@pytest.mark.parametrize("value", [
    ["a,b", {"k": "["}], ["\\", "["], ['\\"[', 1], {"a": '\\\\"x', "b": [1, {"c": "]"}]},
    ['\\\\', "{", '"', "x\\\\\\", ":"],
    # controls: no punctuation inside any string, so these also pass with a string-blind scanner; they guard
    # against over-eager stripping, not against the round-5 regression (the five cases above do that)
    {"": ""}, [], "plain",
])
def test_outside_strings_matches_the_real_structure(value):
    """Escape parity in both directions: the structural bytes are exactly those of the value with every string
    emptied (an even run of backslashes before a quote closes the string, an odd run escapes it)."""
    from cb_validator.resim import _outside_strings

    def blank(v):  # the same structure with every string (keys included) free of punctuation
        if isinstance(v, str):
            return ""
        if isinstance(v, list):
            return [blank(x) for x in v]
        if isinstance(v, dict):
            return {f"k{i}": blank(x) for i, x in enumerate(v.values())}
        return v

    def structure(b: bytes) -> bytes:
        return bytes(c for c in b if c in b"[]{},:")
    line = json.dumps(value, separators=(",", ":")).encode()
    want = structure(json.dumps(blank(value), separators=(",", ":")).encode())
    assert structure(_outside_strings(line)) == want


# ------------------------------------------------------------------ round 7, finding 1: blank-line bomb


def test_blank_line_bomb_is_refused_within_seconds(tmp_path):
    """400 MiB of bare newlines from ~400 KB of gzip: blank lines are neither records nor bad lines, so they
    must be bounded by a physical-line cap (and skipped in bulk), not by the 256 MiB byte cap after a minute."""
    from cb_validator.resim import MAX_PHYSICAL_LINES, MAX_RECORDS
    co = zlib.compressobj(9, zlib.DEFLATED, 31)
    block = b"\n" * 2 ** 20
    p = tmp_path / "blank.cbr.jsonl.gz"
    with open(p, "wb") as f:
        f.writelines(co.compress(block) for _ in range(400))
        f.write(co.flush())
    assert p.stat().st_size < 2 ** 20
    assert MAX_RECORDS * 10 <= MAX_PHYSICAL_LINES <= 4 * 2 ** 20
    t0, c0 = time.perf_counter(), time.process_time()
    recs, errs = load_replay(p)
    wall, cpu = time.perf_counter() - t0, time.process_time() - c0
    assert recs == [] and len(errs) == 1 and "physical lines" in errs[0], errs
    stopped = int(re.search(r"line (\d+)", errs[0]).group(1))
    assert stopped <= MAX_PHYSICAL_LINES + 2 ** 20                # within one read chunk of the cap
    assert stopped == MAX_PHYSICAL_LINES + 1, stopped           # round 9: no bulk path; exact per-line count
    assert cpu < 2.0, (wall, cpu)
    # interleaved blank lines (no whole-chunk bulk skip possible) are bounded by the same cap
    q = tmp_path / "mixed.cbr.jsonl"
    q.write_bytes((b'{"type":"tick"}' + b"\n" * 64) * (MAX_PHYSICAL_LINES // 64 + 10))   # 64 lines per unit
    t0 = time.process_time()
    recs, errs = load_replay(q)
    assert errs and "physical lines" in errs[-1] and time.process_time() - t0 < 10.0


# ------------------------------------------------------------------ round 8 (Codex re-check of round 7)


def _replay_bytes(recs, newline_at_end=True):
    text = "\n".join(json.dumps(r, separators=(",", ":")) for r in recs).encode()
    return text + (b"\n" if newline_at_end else b"")


@pytest.mark.parametrize("junk", [b"\x0b", b"\x0c"])
def test_non_json_whitespace_is_never_skipped(tmp_path, junk):
    """Finding 1: VT/FF are not JSON whitespace; a chunk ending in one must not be dropped as blank."""
    from cb_validator.score import score_file
    scn = worked_example()
    good = _replay_bytes(simulate(scn, {}))
    p = tmp_path / "vt.cbr.jsonl"
    p.write_bytes(b" " * (2 ** 20 - 1) + junk + good)
    res = score_file(scn, p)
    assert res["success"] is False and res["validator_errors"][0].startswith("replay line 1: unparseable")
    q = tmp_path / "vtline.cbr.jsonl"                # a line holding only VT/FF is not a blank line
    q.write_bytes(good.replace(b"\n", b"\n" + junk + b"\n", 1))
    res = score_file(scn, q)
    assert res["success"] is False and res["validator_errors"][0].startswith("replay line 2: unparseable")


def test_line_cap_holds_across_whitespace_chunks(tmp_path):
    """Finding 1: 5 MiB of spaces before the header is one 5 MiB physical line, over the 4 MiB cap."""
    from cb_validator.score import score_file
    scn = worked_example()
    p = tmp_path / "spaces.cbr.jsonl"
    p.write_bytes(b" " * (5 * 2 ** 20) + _replay_bytes(simulate(scn, {})))
    res = score_file(scn, p)
    assert res["success"] is False
    assert res["validator_errors"][0] == f"replay line 1: longer than the {MAX_LINE_BYTES}-byte cap"


def test_empty_gzip_members_are_refused_promptly(tmp_path):
    """Finding 2: 500,000 empty gzip members (10 MB) produce no output, so output-based limits never fire."""
    p = tmp_path / "members.cbr.jsonl.gz"
    p.write_bytes(gzip.compress(b"", mtime=0) * 500_000)
    t0 = time.process_time()
    recs, errs = load_replay(p)
    assert recs == [] and len(errs) == 1 and "gzip members" in errs[0], errs
    assert time.process_time() - t0 < 2.0
    # a legitimate multi-member file (a few members) still reads
    scn = worked_example()
    recs0 = simulate(scn, {})
    lines = _replay_bytes(recs0).split(b"\n")
    q = tmp_path / "multi.cbr.jsonl.gz"
    q.write_bytes(b"".join(gzip.compress(ln + b"\n") for ln in lines if ln) + b"\x00" * 16)
    got, errs = load_replay(q)
    assert errs == [] and got == recs0


def test_gzip_header_bytes_without_output_are_bounded(tmp_path):
    """Finding 2: compressed bytes that never produce output (a huge FNAME header field) are capped too."""
    from cb_validator.resim import GZIP_IN_CHUNK, MAX_GZIP_BYTES_WITHOUT_OUTPUT
    name = b"n" * (MAX_GZIP_BYTES_WITHOUT_OUTPUT + 2 * GZIP_IN_CHUNK)    # the cap is checked per compressed read
    hdr = b"\x1f\x8b\x08\x08" + b"\x00" * 4 + b"\x00\xff" + name + b"\x00"
    p = tmp_path / "hdr.cbr.jsonl.gz"
    p.write_bytes(hdr + zlib.compress(b"{}\n")[2:-4])
    recs, errs = load_replay(p)
    assert recs == [] and errs and "without output" in errs[0], errs


def test_physical_line_cap_applies_to_a_final_unterminated_line(tmp_path):
    """Finding 3: the footer on physical line MAX_PHYSICAL_LINES + 1 without a trailing newline is over the cap,
    exactly as with one."""
    from cb_validator.resim import MAX_PHYSICAL_LINES
    from cb_validator.score import score_file
    scn = worked_example()
    recs = simulate(scn, {})
    body = _replay_bytes(recs[:-1])                      # header..last keyframe, each newline-terminated
    pad = MAX_PHYSICAL_LINES - body.count(b"\n")         # blank lines up to line MAX_PHYSICAL_LINES
    footer = json.dumps(recs[-1], separators=(",", ":")).encode()
    for tail in (b"", b"\n"):
        p = tmp_path / f"long{len(tail)}.cbr.jsonl"
        p.write_bytes(body + b"\n" * pad + footer + tail)
        res = score_file(scn, p)
        assert res["success"] is False and any("physical lines" in e for e in res["validator_errors"]), tail
