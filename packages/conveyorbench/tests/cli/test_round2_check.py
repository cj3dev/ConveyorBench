"""Local check must accept Python namespace packages and disclose caller access."""

import pytest
from conveyorbench.cli.main import main
from conveyorbench.sdk.host import _ImageImports


@pytest.mark.parametrize("kind", ["module", "package", "namespace"])
def test_submission_top_level_import_names(kind, submission, capsys):
    if kind == "module":
        (submission / "helpers.py").write_text("def plan(): return []\n")
        module = "helpers"
    else:
        helpers = submission / "helpers"
        helpers.mkdir()
        (helpers / "routing.py").write_text("def plan(): return []\n")
        if kind == "package":
            (helpers / "__init__.py").write_text("")
        module = "helpers.routing"
    (submission / "controller.py").write_text(
        f"from {module} import plan\nclass Sorter:\n"
        " def reset(self, info): pass\n def step(self, obs): return plan()\n"
    )
    assert "helpers" in _ImageImports(submission).allowed
    assert main(["check", str(submission)]) == 0
    assert "Determinism: PASS" in capsys.readouterr().out


@pytest.mark.parametrize("help_only", [True, False])
def test_check_discloses_caller_file_access(help_only, submission, capsys):
    assert main(["check", "--help"] if help_only else ["check", str(submission)]) == 0
    output = " ".join(capsys.readouterr().out.split())
    assert "executes the submission" in output
    assert "caller's file access" in output
    assert "must not be used on untrusted code" in output


def test_check_private_tmp_discards_hardcoded_state(submission, capsys):
    from conveyorbench.runner.local import _tmpfs_namespace

    if not _tmpfs_namespace():
        pytest.skip("unprivileged user/mount/network namespace with tmpfs mount unavailable")
    (submission / "controller.py").write_text(
        "from pathlib import Path\nclass Sorter:\n"
        " def reset(self, info):\n"
        "  counter = Path('/tmp/cb-check-round2-counter')\n"
        "  assert not counter.exists(), 'state leaked across smoke episodes'\n"
        "  counter.write_text('once')\n"
        " def step(self, obs): return []\n"
    )
    assert main(["check", str(submission)]) == 0
    assert "Determinism: PASS" in capsys.readouterr().out


def test_eval_private_tmp_is_fresh_per_scenario(submission, tmp_path, capsys):
    import json

    from conveyorbench.runner.local import _tmpfs_namespace
    from test_review_commands import GOLDEN

    if not _tmpfs_namespace():
        pytest.skip("unprivileged user/mount/network namespace with tmpfs mount unavailable")
    (submission / "controller.py").write_text(
        "from pathlib import Path\nclass Sorter:\n"
        " def reset(self, info):\n"
        "  counter = Path('/tmp/cb-eval-round2-counter')\n"
        "  assert not counter.exists(), 'state leaked across scenarios'\n"
        "  counter.write_text('once')\n"
        " def step(self, obs): return []\n"
    )
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    for index in range(2):
        scenario = json.loads(GOLDEN.read_text())
        scenario["id"] = f"fresh-{index}"
        (scenarios / f"{index}.json").write_text(json.dumps(scenario))
    assert (
        main(
            [
                "eval-dev",
                "--controller",
                str(submission),
                "--scenarios",
                str(scenarios),
                "--jobs",
                "1",
                "--repeat",
                "2",
            ]
        )
        == 1
    )
    output = capsys.readouterr().out
    assert "fresh-0\tOK\tFAIL" in output and "fresh-1\tOK\tFAIL" in output
    assert "nondeterministic" not in output and "Success rate: 0/2" in output
