"""Hostile replay inputs must be bounded, verified and terminal safe."""

import gzip
import json

import pytest
from conveyorbench.canon import canonical_hash, chain_hash, footer_seal
from conveyorbench.cli.main import main
from test_cli_replay import golden_replay


def write_records(path, records, rechain=False):
    if rechain:
        prev = canonical_hash(records[0])
        for record in records[1:]:
            if record["type"] in ("tick", "keyframe"):
                record["h"] = prev = chain_hash(prev, {k: v for k, v in record.items() if k != "h"})
            else:
                record["fingerprint"] = prev
                record["seal"] = footer_seal(record)  # cbr/0.2: a recomputed chain includes the footer seal
    path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in records))


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("array", "not an object"),
        ("giant", "cap"),
        ("bomb", "cap"),
        ("truncated", "gzip"),
        ("unknown-segment", "unknown segment"),
        ("shape", "shape"),
    ],
)
@pytest.mark.parametrize("command,selection", [("render", ["--tick", "0"]), ("explain", ["--tick", "0"])])
def test_bad_replay_is_clean(kind, reason, command, selection, tmp_path, capsys):
    original, records = golden_replay(15, tmp_path)
    path = tmp_path / "hostile.cbr.jsonl"
    if kind == "array":
        path.write_text("[]\n")
    elif kind in ("giant", "bomb"):
        payload = b"x" * (4 * 1024 * 1024 + 1)
        path.write_bytes(gzip.compress(payload) if kind == "bomb" else payload)
    elif kind == "truncated":
        path.write_bytes(original.read_bytes()[:-8])
    else:
        record = next(r for r in records if r["type"] == "tick" and r["vio"])
        if kind == "shape":
            record["tx"] = [42]
        else:
            record["vio"][0][2] = "no-such-segment"
        write_records(path, records, rechain=True)
    assert main([command, str(path), *selection]) == 2
    output = capsys.readouterr()
    assert reason in output.err
    assert len(output.err.splitlines()) == 1
    assert "Traceback" not in output.err


@pytest.mark.parametrize("kind", ["tick", "footer", "state_hash"])
def test_integrity_refused_or_prominently_unverified(kind, tmp_path, capsys):
    _, records = golden_replay(3, tmp_path)
    path = tmp_path / "tampered.jsonl"
    if kind == "tick":
        records[1]["note"] = [["tampered note", None]]
    elif kind == "footer":
        records[-1]["fingerprint"] = "0" * 64
    else:
        next(r for r in records if r["type"] == "keyframe")["state_hash"] = "0" * 64
    write_records(path, records)
    assert main(["explain", str(path), "--tick", "0"]) == 2
    assert "UNVERIFIED" in capsys.readouterr().err
    assert main(["explain", str(path), "--tick", "0", "--unverified"]) == 0
    assert capsys.readouterr().out.startswith("UNVERIFIED")


def test_nonprintable_notes_escaped(tmp_path, capsys):
    _, records = golden_replay(3, tmp_path)
    records[1]["note"] = [["danger\x1b[2J\r\t\n\x00\u202e", None]]
    path = tmp_path / "notes.jsonl"
    write_records(path, records, rechain=True)
    assert main(["explain", str(path), "--tick", "0", "--unverified"]) == 0
    output = capsys.readouterr().out
    assert "\\x1b[2J\\r\\t\\n\\x00\\u202e" in output
    assert not any(c in output for c in "\x1b\r\t\x00\u202e")


def test_manual_narrative(tmp_path, capsys):
    _, records = golden_replay(3, tmp_path)
    for record in records:
        if record["type"] == "tick":
            for _, _, items in record["dep"]:
                for item in items:
                    if item[0] == 1:
                        item[1] = "MANUAL"
    path = tmp_path / "manual.jsonl"
    write_records(path, records, rechain=True)
    assert main(["explain", str(path), "--item", "1"]) == 0
    output = capsys.readouterr().out
    assert "MANUAL; removed to manual handling" in output
    assert "MANUAL; departed" not in output


def test_packaged_replay_schema_matches_authoritative_contract():
    from conveyorbench.cli.reading import _DEFS
    from test_cli_replay import ROOT

    contract = json.loads((ROOT / "schemas/conveyorbench-0.1.schema.json").read_text())["$defs"]
    assert "ReplayRecord" in _DEFS
    for name, definition in _DEFS.items():
        assert definition == contract[name]


def test_gzip_ratio_bomb(tmp_path, capsys):
    """Blank lines of 4,096 spaces: far under the physical-line cap (1,000,000 lines) and with no records, and
    they compress about 760:1, so the expansion-ratio tripwire (past 32 MiB at more than 500:1) refuses it."""
    path = tmp_path / "bomb.gz"
    with gzip.open(path, "wb") as stream:
        for _ in range(36):
            stream.write((b" " * 4095 + b"\n") * 256)
    assert main(["explain", str(path), "--tick", "0"]) == 2
    error = capsys.readouterr().err
    assert "decompression bomb" in error and len(error.splitlines()) == 1


@pytest.mark.parametrize(
    "cap,reason",
    [("max_decompressed", "cap"), ("max_records", "records"), ("max_record_cost", "decoded budget")],
)
def test_validator_caps_used(cap, reason, tmp_path, monkeypatch, capsys):
    from functools import partial

    from conveyorbench.cli import reading

    path, _ = golden_replay(3, tmp_path)
    monkeypatch.setattr(reading, "iter_replay", partial(reading.iter_replay, **{cap: 1}))
    assert main(["render", str(path), "--tick", "0"]) == 2
    assert reason in capsys.readouterr().err


def test_disk_backed_reader_does_not_materialize_slices(tmp_path):
    from conveyorbench.cli.reading import verified_replay

    path, _ = golden_replay(3, tmp_path)
    with verified_replay(path) as (records, warning):
        assert warning is None
        assert not isinstance(records[1:], list)
        assert records[1:][0] == records[1]
