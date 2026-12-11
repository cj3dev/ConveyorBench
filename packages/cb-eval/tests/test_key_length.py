"""Evaluator side of audit finding IN-03: no HMAC key over 64 bytes, and one key-file encoding.

Why 64: HMAC-SHA256 replaces a longer key by its SHA-256, and the evaluation manifest publishes exactly
`sha256(controller_seed_secret)`. See packages/conveyorbench/tests/test_key_length.py for the demonstration.
"""

from __future__ import annotations

import pytest
from cb_eval.cli import main
from cb_eval.evaluate import evaluate
from cb_eval.release import keyed_rank

SHA = "cd" * 32


def key_of(length: int) -> bytes:
    return (b"0123456789abcdef" * 8)[:length]


def test_keyed_rank_accepts_a_64_byte_key():
    assert len(keyed_rank(key_of(64), SHA)) == 32


@pytest.mark.parametrize("length", [65, 96])
def test_keyed_rank_refuses_long_keys(length):
    with pytest.raises(ValueError, match="at most 64 bytes"):
        keyed_rank(key_of(length), SHA)


@pytest.mark.parametrize("length", [65, 96])
def test_evaluate_refuses_a_long_secret_before_doing_anything(tmp_path, length):
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="at most 64 bytes"):
        evaluate(tmp_path / "missing-submission", [], out, controller_seed_secret=key_of(length))
    assert not out.exists()


def test_evaluate_keeps_its_minimum(tmp_path):
    with pytest.raises(ValueError, match="at least 16 bytes"):
        evaluate(tmp_path / "missing-submission", [], tmp_path / "out", controller_seed_secret=key_of(15))


def _run(tmp_path, secret_bytes: bytes) -> int:
    secret = tmp_path / "secret.key"
    secret.write_bytes(secret_bytes)
    return main(["run", "--secret-file", str(secret), "--submission", str(tmp_path / "none"),
                 "--scenarios", str(tmp_path / "none"), "--out", str(tmp_path / "out")])


@pytest.mark.parametrize("tail", [b"\n", b"\r\n", b" "])
def test_cli_refuses_a_secret_file_with_a_trailing_newline(tmp_path, capsys, tail):
    assert _run(tmp_path, key_of(64) + tail) == 2
    err = capsys.readouterr().err
    assert "whitespace" in err and key_of(64).decode() not in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("length", [65, 96])
def test_cli_refuses_a_long_secret_file(tmp_path, capsys, length):
    assert _run(tmp_path, key_of(length)) == 2
    assert "at most 64 bytes" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_cli_refuses_a_short_secret_file(tmp_path, capsys):
    assert _run(tmp_path, key_of(15)) == 2
    assert "at least 16 bytes" in capsys.readouterr().err


def test_cli_reads_a_64_byte_secret_file_and_goes_on(tmp_path, capsys):
    # The key is accepted; the run then stops at the next check (there is no submission to import).
    assert _run(tmp_path, key_of(64)) == 2
    err = capsys.readouterr().err
    assert "--secret-file" not in err and "rejected" in err
