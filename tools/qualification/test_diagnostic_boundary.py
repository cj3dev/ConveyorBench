"""Subprocess regressions for R2's failed diagnostic sink; synthetic faults only."""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


@pytest.mark.parametrize("point,failure", [
    ("diagnostic", "none"), ("diagnostic", "enospc"), ("diagnostic", "interrupt"),
    ("setup", "enospc"), ("setup", "interrupt"),
])
def test_failed_private_diagnostic_never_reaches_public_stderr(tmp_path, point, failure):
    script = f'''import sys, os, errno
sys.path.insert(0, {str(HERE)!r})
import test_batch as t
from pathlib import Path
w = t.World(Path(sys.argv[1]))
private = w.tmp / "SENSITIVE-OPERATOR-ID"
original_open, original_mkdir = os.open, Path.mkdir
def fault():
    if {failure!r} == "enospc":
        raise OSError(errno.ENOSPC, "No space", str(private / "PRIVATE-ERROR.txt"))
    if {failure!r} == "interrupt":
        raise KeyboardInterrupt("SYNTHETIC-PRIVATE-ERROR-DETAIL")
def injected_open(path, *args, **kwargs):
    if {point!r} == "diagnostic" and str(path) == str(private / "PRIVATE-ERROR.txt"):
        fault()
    return original_open(path, *args, **kwargs)
def injected_mkdir(path, *args, **kwargs):
    if {point!r} == "setup" and path == private:
        fault()
    return original_mkdir(path, *args, **kwargs)
os.open, Path.mkdir = injected_open, injected_mkdir
def loader(repo):
    raise ValueError("SYNTHETIC-PREFLIGHT-PRIVATE-DETAIL")
raise SystemExit(t.rb.main(w.argv(private_dir=private), runtime_loader=loader))
'''
    done = subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == (130 if failure == "interrupt" else 2)
    assert not done.stderr
    assert "Traceback" not in done.stdout and "SYNTHETIC-" not in done.stdout
    assert "SENSITIVE-OPERATOR-ID" not in done.stdout
    assert not (tmp_path / "out/runs.json").exists()
    diagnostic = tmp_path / "SENSITIVE-OPERATOR-ID/PRIVATE-ERROR.txt"
    if failure == "none":
        assert "Details are private." in done.stdout
        assert "SYNTHETIC-PREFLIGHT-PRIVATE-DETAIL" in diagnostic.read_text()
    else:
        assert "Diagnostic unavailable." in done.stdout
        assert not diagnostic.exists()
