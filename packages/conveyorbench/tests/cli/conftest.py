from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def submission(tmp_path):
    directory = tmp_path / "submission"
    directory.mkdir()
    (directory / "SUBMISSION.toml").write_text(
        'api = "cb-ctrl/0.1"\ntask = "sorthub"\nlanguage = "python"\n'
        'entry = "controller:Sorter"\nname = "cli-test"\n'
    )
    (directory / "controller.py").write_text(
        "class Sorter:\n    def reset(self, info): pass\n    def step(self, obs): return []\n"
    )
    return directory


@pytest.fixture(autouse=True)
def devlog(tmp_path, monkeypatch):
    path = tmp_path / "devlog.jsonl"
    monkeypatch.setenv("CB_DEVLOG", str(path))
    return path
