from typer.testing import CliRunner

from wie import __version__
from wie.cli import app

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_command_lists_commands():
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    assert "help" in result.output
