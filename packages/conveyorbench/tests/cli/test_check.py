import os

import pytest
from conveyorbench.cli.main import main


def test_check_passes_protocol_and_determinism(submission, capsys):
    before = sorted(str(p.relative_to(submission)) for p in submission.rglob("*"))
    assert main(["check", str(submission)]) == 0
    output = capsys.readouterr().out
    assert "Protocol: PASS" in output and "Determinism: PASS" in output
    assert "fingerprint" in output
    assert sorted(str(p.relative_to(submission)) for p in submission.rglob("*")) == before


@pytest.mark.parametrize(
    "key,value",
    [
        ("api", '"wrong"'),
        ("task", '"other"'),
        ("language", '"rust"'),
        ("entry", '"controller.Sorter"'),
        ("entry", '"../controller:Sorter"'),
        ("name", "4"),
        ("entry", "42"),
    ],
)
def test_bad_manifest_value(submission, key, value, capsys):
    path = submission / "SUBMISSION.toml"
    lines = [line for line in path.read_text().splitlines() if not line.startswith(key + " ")]
    path.write_text("\n".join([*lines, f"{key} = {value}", ""]))
    assert main(["check", str(submission)]) == 1
    assert key in capsys.readouterr().err


@pytest.mark.parametrize("key", ["api", "task", "language", "entry", "name"])
def test_manifest_requires_every_key(submission, key, capsys):
    path = submission / "SUBMISSION.toml"
    path.write_text(
        "\n".join(line for line in path.read_text().splitlines() if not line.startswith(key + " "))
    )
    assert main(["check", str(submission)]) == 1
    assert key in capsys.readouterr().err


@pytest.mark.parametrize(
    "shape,reason",
    [
        ("missing-manifest", "SUBMISSION.toml"),
        ("malformed-manifest", "TOML"),
        ("too-large", "5 MiB"),
        ("too-many", "2000"),
        ("binary", "extension"),
        ("symlink", "symlink"),
        ("directory-symlink", "symlink"),
        ("hardlink", "hardlink"),
        ("fifo", "fifo"),
        ("socket", "socket"),
        ("bad-import", "ImportError: missing controller dependency"),
        ("not-class", "TypeError: entry must be a class"),
        ("missing-step", "step"),
    ],
)
def test_forbidden_shapes(submission, shape, reason, capsys, tmp_path):
    manifest = submission / "SUBMISSION.toml"
    if shape == "missing-manifest":
        manifest.unlink()
    elif shape == "malformed-manifest":
        manifest.write_text("not valid TOML = [")
    elif shape == "too-large":
        with (submission / "big.txt").open("wb") as stream:
            stream.truncate(5 * 1024 * 1024 + 1)
    elif shape == "too-many":
        for i in range(2001):
            (submission / f"{i}.txt").touch()
    elif shape == "binary":
        (submission / "bad.so").touch()
    elif shape in {"symlink", "directory-symlink"}:
        (submission / "linked.py").symlink_to(tmp_path if shape == "directory-symlink" else manifest)
    elif shape == "hardlink":
        os.link(manifest, submission / "linked.toml")
    elif shape == "fifo":
        os.mkfifo(submission / "pipe.txt")
    elif shape == "socket":
        import socket

        with socket.socket(socket.AF_UNIX) as sock:
            try:
                sock.bind(str(submission / "sock.txt"))
            except PermissionError:
                pytest.skip(
                    "sandbox prohibits binding AF_UNIX sockets; FIFO special-file rejection is tested"
                )
    elif shape == "bad-import":
        (submission / "controller.py").write_text("raise ImportError('missing controller dependency')\n")
    elif shape == "not-class":
        (submission / "controller.py").write_text("def Sorter(): pass\n")
    elif shape == "missing-step":
        (submission / "controller.py").write_text("class Sorter:\n    def reset(self, info): pass\n")
    assert main(["check", str(submission)]) == 1
    assert reason in capsys.readouterr().err


def test_root_symlink_rejected(submission, tmp_path, capsys):
    link = tmp_path / "alias"
    link.symlink_to(submission, target_is_directory=True)
    assert main(["check", str(link)]) == 1
    assert "symlink" in capsys.readouterr().err


def test_check_protocol_failure(submission, capsys):
    (submission / "controller.py").write_text(
        "class Sorter:\n    def reset(self, info): pass\n    def step(self, obs): raise RuntimeError('boom')\n"
    )
    assert main(["check", str(submission)]) == 1
    error = capsys.readouterr().err
    assert "protocol smoke test: CONTROLLER_" in error and "boom" in error


def test_check_rejects_nondeterminism(submission, capsys):
    # PIDs vary between child processes even when HOME is the fixed /tmp.
    (submission / "controller.py").write_text(
        "import os\nclass Sorter:\n"
        "    def reset(self, info): self.n = str(os.getpid())\n"
        "    def step(self, obs): return [{'op': 'note', 'text': self.n}]\n"
    )
    assert main(["check", str(submission)]) == 1
    assert "fingerprints differ" in capsys.readouterr().err


def test_static_failure_never_imports_user_code(submission, tmp_path, capsys):
    marker = tmp_path / "imported"
    (submission / "controller.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    (submission / "bad.exe").touch()
    assert main(["check", str(submission)]) == 1
    assert not marker.exists()


def test_import_allowlist_checks_unused_modules(submission, capsys):
    (submission / "unused.py").write_text("import pytest\n")
    assert main(["check", str(submission)]) == 1
    assert "import allowlist" in capsys.readouterr().err


def test_local_package_imports_and_sdk_allowed(submission, capsys):
    helper = submission / "helper"
    helper.mkdir()
    (helper / "__init__.py").write_text("from .actions import actions\n")
    (helper / "actions.py").write_text("def actions(): return []\n")
    (submission / "controller.py").write_text(
        "from conveyorbench.sdk import Controller\nfrom helper import actions\n"
        "class Sorter(Controller):\n    def reset(self, info): pass\n"
        "    def step(self, obs): return actions()\n"
    )
    assert main(["check", str(submission)]) == 0
