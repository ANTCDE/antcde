"""`antcde mcp desktop-config`: merge antcde into claude_desktop_config.json without losing anything."""

import json
import os

from typer.testing import CliRunner

from antcde import cli
from antcde.commands import mcp_cmd

# Absolute on every OS (on Windows a path needs a drive to be absolute, as Python 3.13 enforces).
EXE = os.path.abspath(os.path.join(os.sep, "home", "jo", ".local", "bin", "antcde"))


def run(config, *args):
    result = CliRunner().invoke(cli.app, ["mcp", "desktop-config", "--config", str(config), "--command", EXE,
                                          *args, "--json"])
    return result.exit_code, json.loads(result.stdout)


def test_without_write_changes_nothing(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    code, doc = run(config)
    assert code == 0 and doc["changed"] and not doc["written"] and not config.exists()
    assert doc["entry"] == {"command": EXE, "args": ["mcp", "serve"]}


def test_merge_keeps_other_servers_and_settings(tmp_path):
    config = tmp_path / "claude_desktop_config.json"
    other = {"mcpServers": {"files": {"command": "npx", "args": ["fs"]}}, "theme": "dark"}
    config.write_text(json.dumps(other), encoding="utf-8")
    code, doc = run(config, "--write")
    assert code == 0 and doc["written"]
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["theme"] == "dark" and data["mcpServers"]["files"] == other["mcpServers"]["files"]
    assert data["mcpServers"]["antcde"] == {"command": EXE, "args": ["mcp", "serve"]}
    assert json.loads((tmp_path / "claude_desktop_config.json.bak").read_text(encoding="utf-8")) == other
    code, doc = run(config, "--write")  # second run: nothing to do
    assert not doc["changed"] and not doc["written"]


def test_second_identity_with_a_fixed_profile(tmp_path):
    config = tmp_path / "c.json"
    run(config, "--write")
    code, doc = run(config, "--name", "antcde-demo", "--serve-profile", "production/demo", "--write")
    data = json.loads(config.read_text(encoding="utf-8"))
    assert set(data["mcpServers"]) == {"antcde", "antcde-demo"}
    assert data["mcpServers"]["antcde-demo"]["args"] == ["mcp", "serve", "--profile", "production/demo"]


def test_invalid_json_is_left_alone(tmp_path):
    config = tmp_path / "c.json"
    config.write_text("{broken", encoding="utf-8")
    code, doc = run(config, "--write")
    assert code == 2 and doc["code"] == "bad_config"
    assert config.read_text(encoding="utf-8") == "{broken"


def test_relative_command_is_refused(tmp_path):
    result = CliRunner().invoke(cli.app, ["mcp", "desktop-config", "--config", str(tmp_path / "c.json"),
                                          "--command", "antcde", "--json"])
    assert result.exit_code == 2


def test_default_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_cmd.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert mcp_cmd.desktop_config_path() == tmp_path / "Claude" / "claude_desktop_config.json"
    monkeypatch.setattr(mcp_cmd.sys, "platform", "darwin")
    assert mcp_cmd.desktop_config_path().parts[-4:] == ("Library", "Application Support", "Claude",
                                                       "claude_desktop_config.json")


def test_frozen_build_uses_itself(monkeypatch):
    monkeypatch.setattr(mcp_cmd.sys, "frozen", True, raising=False)
    exe = os.path.abspath(os.path.join(os.sep, "opt", "antcde", "0.2.0", "antcde", "antcde"))
    monkeypatch.setattr(mcp_cmd.sys, "executable", exe)
    assert mcp_cmd.own_command() == exe
