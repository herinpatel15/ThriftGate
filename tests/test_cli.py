"""Tests for the `thriftgate` command."""

import tomllib
from pathlib import Path

import pytest

from thriftgate import __version__, cli
from thriftgate.resources import data_path

ROOT = Path(__file__).parent.parent


def test_version_matches_the_package_settings(capsys):
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out == f"thriftgate {project['version']}\n"
    assert __version__ == project["version"]


def test_help_and_unknown_command(capsys):
    assert cli.main([]) == 0
    assert "serve" in capsys.readouterr().out
    assert cli.main(["dance"]) == 2
    assert "Unknown command: dance" in capsys.readouterr().err


def test_init_writes_the_files_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("HOSTED_API_KEY=mine\n")
    assert cli.main(["init"]) == 0
    assert (tmp_path / ".env").read_text() == "HOSTED_API_KEY=mine\n"
    assert (tmp_path / "compose.yaml").read_bytes() == (ROOT / "compose.yaml").read_bytes()


@pytest.mark.parametrize("name", [".env.example", "compose.yaml", "tasks/tasks.json"])
def test_data_files_are_found(name):
    assert data_path(name).is_file()


def test_serve_only_listens_on_this_computer(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **options: seen.update(options))
    assert cli.main(["serve", "--port", "9000"]) == 0
    assert (seen["host"], seen["port"], seen["factory"]) == ("127.0.0.1", 9000, True)


@pytest.mark.parametrize("command", ["keys", "replay", "serve", "init"])
def test_every_command_has_help(command, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main([command, "--help"])
    assert stop.value.code == 0
    assert f"thriftgate {command}" in capsys.readouterr().out
