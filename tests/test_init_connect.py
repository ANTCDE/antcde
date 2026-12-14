"""Tests for `antcde init` and `antcde app connect` on the API client."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from tests.helpers import FakeResponse


@pytest.fixture
def licenses(api):
    api.routes["GET licenses"] = FakeResponse(200, [{"id": "lic-1", "name": "Sandbox"}, {"id": "lic-2", "name": "Other"}])
    api.routes["GET licenses/lic-1/projects"] = FakeResponse(200, [{"id": "p-1", "name": "Demo", "description": None}])
    api.routes["GET projects/p-1"] = FakeResponse(200, {"id": "p-1", "name": "Demo"})
    return api


def invoke(*args):
    return CliRunner().invoke(cli.app, list(args))


class TestInit:
    def test_with_flags_needs_no_prompt(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = invoke("init", "--license", "lic-1", "--project", "p-1", "--title", "My App",
                        "--no-project-required", "--json")
        assert result.exit_code == 0, result.output
        settings = json.loads((tmp_path / "dev" / "dev-settings.json").read_text())
        assert settings["environments"]["alpha"] == {"license": "lic-1", "project": "p-1", "store": {"app-id": ""}}
        assert settings["title"] == "My App" and settings["project-required"] is False
        assert settings["categories"] == []
        assert json.loads(result.stdout)["settings"] == settings

    def test_missing_license_lists_choices(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = invoke("init", "--json")
        assert result.exit_code == 2
        doc = json.loads(result.stdout)
        assert doc["hint"] == "pass --license"
        assert doc["details"]["choices"] == [{"value": "lic-1", "label": "Sandbox"}, {"value": "lic-2", "label": "Other"}]

    def test_missing_project_lists_projects_of_the_license(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        doc = json.loads(invoke("init", "--license", "lic-1", "--json").stdout)
        assert doc["details"]["choices"] == [{"value": "p-1", "label": "Demo"}]

    def test_existing_file_needs_yes(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text("{}")
        args = ["init", "--license", "lic-1", "--project", "p-1", "--title", "T"]
        assert invoke(*args).exit_code == 2
        assert invoke(*args, "--yes").exit_code == 0


class TestReconnect:
    def test_with_flags(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        path = tmp_path / "dev" / "dev-settings.json"
        path.write_text(json.dumps({"environments": {"alpha": {"license": "old", "project": "old",
                                                               "store": {"app-id": "a1"}}}, "title": "T"}))
        result = invoke("app", "connect", "--license", "lic-1", "--project", "p-1", "--yes", "--json")
        assert result.exit_code == 0, result.output
        settings = json.loads(path.read_text())
        assert settings["environments"]["alpha"] == {"license": "lic-1", "project": "p-1", "store": {"app-id": "a1"}}
        doc = json.loads(result.stdout)
        assert doc["validated"] is True and doc["project"] == {"id": "p-1", "name": "Demo"}

    def test_hidden_alias(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text("{}")
        assert invoke("app", "sync", "reconnect", "--license", "lic-1", "--project", "p-1", "--yes").exit_code == 0

    def test_unknown_project(self, licenses, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text("{}")
        result = invoke("app", "sync", "reconnect", "--license", "lic-1", "--project", "nope", "--yes", "--json")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["hint"] == "antcde project ls --license lic-1"
