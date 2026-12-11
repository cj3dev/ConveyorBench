import pytest
from conveyorbench.cli.main import parser


@pytest.mark.parametrize("command", ["run", "eval-dev", "check"])
def test_local_execution_help_is_explicit(command, capsys):
    with pytest.raises(SystemExit):
        parser().parse_args([command, "--help"])
    assert "not a sandbox" in " ".join(capsys.readouterr().out.split())
