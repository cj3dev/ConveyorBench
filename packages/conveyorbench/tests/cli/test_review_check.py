"""Cross-vendor review regressions: evaluator fidelity and shared policy."""

import pytest
from conveyorbench.cli.main import main
from conveyorbench.sdk.submission import SubmissionRejected, validate_submission


def controller(submission, reset, step="return []", imports=""):
    (submission / "controller.py").write_text(
        f"{imports}\nclass Sorter:\n    def reset(self, info):\n        {reset}\n"
        f"    def step(self, obs):\n        {step}\n"
    )


@pytest.mark.parametrize(
    "case,reason",
    [
        ("cwd", "FileNotFoundError"),
        ("write", "PermissionError"),
        ("dynamic-import", "not available in the ConveyorBench controller image"),
        ("function", "entry must be a class"),
        ("bad-import", "missing controller dependency"),
    ],
)
def test_check_fidelity(submission, capsys, case, reason):
    if case == "cwd":
        (submission / "tables.json").write_text("{}")
        controller(submission, "open('tables.json').read()")
    elif case == "write":
        controller(submission, "open(__file__ + '.txt', 'w').write('cache')")
    elif case == "dynamic-import":
        controller(submission, "__import__('hypothesis')")
    elif case == "function":
        (submission / "controller.py").write_text(
            "class Real:\n    def reset(self, info): pass\n    def step(self, obs): return []\n"
            "def Sorter(): return Real()\n"
            "Sorter.reset = Real.reset\nSorter.step = Real.step\n"
        )
    else:
        (submission / "controller.py").write_text("raise ImportError('missing controller dependency')\n")
    assert main(["check", str(submission)]) == 1
    output = capsys.readouterr()
    if case == "write" and "WARNING: /tmp isolation is not emulated" not in output.out:
        reason = "OSError: [Errno 30] Read-only file system"
    assert reason in output.err
    assert len(output.err.splitlines()) == 1


def test_check_seed_environment_and_warning(submission, capsys, monkeypatch):
    monkeypatch.setenv("CLI_SECRET", "must not reach controller")
    controller(
        submission,
        "assert os.environ.get('PYTHONHASHSEED') == '0'; assert 'CLI_SECRET' not in os.environ",
        "return [{'op':'note', 'text':','.join({'aa','bb','cc','dd'})}]",
        "import os",
    )
    assert main(["check", str(submission)]) == 0
    output = capsys.readouterr()
    assert "executes the submission's code" in output.out
    # This host forbids user network namespaces; force the API flag for a portable warning test below.
    assert main(["check", "--help"]) == 0
    assert "executes the submission's code" in capsys.readouterr().out


def test_network_warning(submission, capsys, monkeypatch):
    from conveyorbench.cli import checking

    real = checking.run_episode

    def without_network(*a, **kw):
        from dataclasses import replace

        return replace(real(*a, **kw), network_namespace=False)

    monkeypatch.setattr(checking, "run_episode", without_network)
    assert main(["check", str(submission)]) == 0
    assert "WARNING: network namespace unavailable" in capsys.readouterr().out


@pytest.mark.parametrize(
    "case,reason",
    [
        ("collision", "name_collision"),
        ("depth", "depth"),
        ("backslash", "bad_name"),
        ("reserved", "bad_name"),
        ("size", "total_size"),
        ("pyc", "extension"),
    ],
)
def test_shared_policy(submission, case, reason, capsys):
    if case == "collision":
        (submission / "A.txt").touch()
        (submission / "a.txt").touch()
    elif case == "depth":
        path = submission.joinpath(*(["d"] * 12))
        path.mkdir(parents=True)
        (path / "a.txt").touch()
    elif case == "backslash":
        (submission / "a\\b.txt").touch()
    elif case == "reserved":
        (submission / "CON.txt").touch()
    elif case == "size":
        with (submission / "big.txt").open("wb") as stream:
            stream.truncate(5 * 1024 * 1024 + 1)
    else:
        path = submission / "__pycache__"
        path.mkdir()
        (path / "controller.pyc").touch()
    with pytest.raises(SubmissionRejected) as rejected:
        validate_submission(submission)
    assert rejected.value.reason == reason
    assert main(["check", str(submission)]) == 1
    error = capsys.readouterr().err
    assert str(rejected.value) in error
    if case == "pyc":
        assert "__pycache__" in error and ".pyc" in error and "remove" in error


def test_five_mib_not_decimal_mb(submission, capsys):
    with (submission / "big.txt").open("wb") as stream:
        stream.truncate(5_000_001)
    validate_submission(submission)
    assert main(["check", str(submission)]) == 0


@pytest.mark.parametrize("kind", ["toml", "python"])
def test_parser_resource_errors_are_clean(submission, capsys, kind):
    if kind == "toml":
        (submission / "SUBMISSION.toml").write_text("x=" + "[" * 3000 + "0" + "]" * 3000)
    else:
        (submission / "controller.py").write_text("x=" + "+" * 200_000 + "0")
    assert main(["check", str(submission)]) == 2
    error = capsys.readouterr().err
    assert len(error.splitlines()) == 1
    assert ("TOML nesting" if kind == "toml" else "Python expression") in error


@pytest.mark.parametrize("limit", ["bytes", "files"])
def test_valid_submission_at_shared_limit(submission, capsys, limit):
    from conveyorbench.sdk.submission import MAX_FILES, MAX_TOTAL_BYTES

    if limit == "bytes":
        size = sum(p.stat().st_size for p in submission.iterdir())
        with (submission / "padding.txt").open("wb") as stream:
            stream.truncate(MAX_TOTAL_BYTES - size)
    else:
        for n in range(MAX_FILES - 2):
            (submission / f"{n}.txt").touch()
    validate_submission(submission)
    assert main(["check", str(submission)]) == 0


@pytest.mark.parametrize("replacement", ["symlink", "regular"])
def test_safe_copy_rejects_source_swap(submission, tmp_path, monkeypatch, capsys, replacement):
    from conveyorbench.cli import checking

    data = submission / "data.txt"
    data.write_text("original")
    outside = tmp_path / "outside.txt"
    outside.write_text("never copied")
    inspect = checking.inspect_submission

    def swapped(path):
        result = inspect(path)
        data.unlink()
        if replacement == "symlink":
            data.symlink_to(outside)
        else:
            data.write_text("replacement")
        return result

    monkeypatch.setattr(checking, "inspect_submission", swapped)
    assert main(["check", str(submission)]) == 1
    error = capsys.readouterr().err
    assert ("Too many levels of symbolic links" if replacement == "symlink" else "source_changed") in error


def test_shared_static_rejection_precedes_execution(submission, monkeypatch, capsys):
    from conveyorbench.cli import checking

    (submission / "a.txt").touch()
    (submission / "A.txt").touch()
    monkeypatch.setattr(
        checking, "run_episode", lambda *a, **kw: pytest.fail("static rejection executed code")
    )
    assert main(["check", str(submission)]) == 1
    assert "name_collision" in capsys.readouterr().err


def test_manifest_optional_fields_follow_shared_policy(submission, capsys):
    path = submission / "SUBMISSION.toml"
    path.write_text(path.read_text() + 'extra = "permitted by importer"\n')
    validate_submission(submission)
    assert main(["check", str(submission)]) == 0
