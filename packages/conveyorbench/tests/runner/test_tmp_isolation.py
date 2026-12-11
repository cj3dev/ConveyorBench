"""Private /tmp fidelity and the explicitly weaker local fallback."""

import pytest
from conveyorbench.runner import local

from .test_runner_failure_modes import run, submission


def test_fallback_caps_file_size_and_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(local, "_tmpfs_namespace", list, raising=False)
    sub = submission(
        tmp_path,
        """
        import os, resource
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info):
                assert resource.getrlimit(resource.RLIMIT_FSIZE) == (67108864, 67108864)
                with open('too-large', 'wb', buffering=0) as stream:
                    stream.seek(67108864)
                    try:
                        stream.write(b'x')
                        stream.flush()
                    except OSError:
                        pass
                    else:
                        raise AssertionError('file-size cap was not enforced')
            def step(self, obs): return []
    """,
    )
    result = run(sub)
    assert result.status == "OK", result.log_tail
    assert result.tmp_isolation is False
    assert "/tmp isolation is not emulated" in capsys.readouterr().err


def test_real_private_tmp_is_fresh_bounded_and_noexec(tmp_path):
    if not getattr(local, "_tmpfs_namespace", list)():
        pytest.skip("unprivileged user/mount/network namespace with tmpfs mount unavailable")
    sub = submission(
        tmp_path,
        """
        import errno, os, pathlib, subprocess
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def reset(self, info):
                assert os.getcwd() == os.environ['HOME'] == os.environ['TMPDIR'] == '/tmp'
                stat = os.statvfs('/tmp')
                assert stat.f_blocks * stat.f_frsize == 67108864
                counter = pathlib.Path('/tmp/launch-counter')
                assert not counter.exists(), 'state leaked across episodes'
                counter.write_text('once')
                script = pathlib.Path('/tmp/executable')
                script.write_text('#!/bin/sh\\nexit 0\\n')
                script.chmod(0o755)
                try:
                    subprocess.run([str(script)], check=True)
                except PermissionError:
                    pass
                else:
                    raise AssertionError('tmpfs permits execution')
                try:
                    with open('/tmp/too-large', 'wb') as stream:
                        for _ in range(70): stream.write(b'x' * 1048576)
                except OSError as error:
                    assert error.errno == errno.ENOSPC
                else:
                    raise AssertionError('tmpfs size was not enforced')
            def step(self, obs): return []
    """,
    )
    for _ in range(2):
        result = run(sub)
        assert result.status == "OK", result.log_tail
        assert result.tmp_isolation and result.network_namespace


def test_runner_admits_namespace_helpers(tmp_path):
    sub = submission(
        tmp_path,
        """
        from helpers.routing import plan
        from conveyorbench.sdk import Controller
        class TestController(Controller):
            def step(self, obs): return plan()
    """,
    )
    helpers = sub / "helpers"
    helpers.mkdir()
    (helpers / "routing.py").write_text("def plan(): return []")
    result = run(sub)
    assert result.status == "OK", result.log_tail
