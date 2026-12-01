from typer.testing import CliRunner

from tripagent import __version__
from tripagent.cli import app

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("plan", "extract", "config", "version"):
        assert command in result.output


def test_config_never_prints_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "sk-test-secret" not in result.output
    assert "set" in result.output
