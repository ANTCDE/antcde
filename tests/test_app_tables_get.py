"""Tests for `antcde app sync pull` — table definitions from ANT into app-config.json."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from tests.helpers import FakeResponse

LICENSE_ID = "lic-aaa"
PROJECT_ID = "proj-bbb"

DEV_SETTINGS_PROJECT = {
    "environments": {"alpha": {"license": LICENSE_ID, "project": PROJECT_ID, "store": {"app-id": ""}}},
    "project-required": True,
}
DEV_SETTINGS_LICENSE = {"license": LICENSE_ID, "project-required": False}


@pytest.fixture
def app_dir(tmp_path, monkeypatch, api):
    def setup(dev_settings, app_config=None):
        (tmp_path / "dev").mkdir(exist_ok=True)
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps(dev_settings), encoding="utf-8")
        if app_config is not None:
            (tmp_path / "app-config.json").write_text(json.dumps(app_config), encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        return tmp_path
    tables = [{"id": "t1", "name": "orders"}, {"id": "t2", "name": "customers"}]
    api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, tables)
    api.routes[f"GET licenses/{LICENSE_ID}/tables"] = FakeResponse(200, tables)
    api.routes["GET tables/t1/columns"] = FakeResponse(200, [
        {"id": "c1", "name": "amount", "type": "float", "required": True, "hint": "EUR", "order": 2},
        {"id": "c2", "name": "note", "type": "text-field", "required": False, "field_name": "Note"},
    ])
    api.routes["GET tables/t2/columns"] = FakeResponse(200, [{"id": "c3", "name": "name", "type": "text"}])
    return setup


def invoke(*args):
    return CliRunner().invoke(cli.app, ["app", "sync", "pull", *args])


def config(root):
    return json.loads((root / "app-config.json").read_text(encoding="utf-8"))


class TestPull:
    def test_named_table_with_column_details(self, app_dir, api):
        root = app_dir(DEV_SETTINGS_PROJECT)
        result = invoke("--table", "orders", "--yes", "--json")
        assert result.exit_code == 0, result.output
        [table] = config(root)["tables"]
        assert table == {"name": "orders", "columns": [
            {"name": "amount", "type": "float", "required": True, "hint": "EUR", "order": 2},
            {"name": "note", "type": "text-field", "required": False, "field_name": "Note"},
        ]}
        assert json.loads(result.stdout)["added"] == ["orders"]
        assert "tables/t2/columns" not in " ".join(c["path"] for c in api.calls)

    def test_license_level(self, app_dir, api):
        root = app_dir(DEV_SETTINGS_LICENSE)
        assert invoke("--yes").exit_code == 0
        assert [t["name"] for t in config(root)["tables"]] == ["orders", "customers"]
        assert any(c["path"].endswith(f"licenses/{LICENSE_ID}/tables") for c in api.calls)

    def test_non_interactive_without_selection_lists_choices(self, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        result = invoke("--json")
        assert result.exit_code == 2
        doc = json.loads(result.stdout)
        assert doc["code"] == "choice_required"
        assert [c["value"] for c in doc["details"]["choices"]] == ["orders", "customers"]

    def test_unknown_table(self, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        assert invoke("--table", "nope", "--yes").exit_code == 2

    def test_does_not_duplicate_existing_tables(self, app_dir):
        root = app_dir(DEV_SETTINGS_PROJECT, {"version": "1.0.0", "tables": [{"name": "orders", "columns": []}]})
        result = invoke("--yes", "--json")
        assert result.exit_code == 0, result.output
        assert [t["name"] for t in config(root)["tables"]] == ["orders", "customers"]
        assert config(root)["tables"][0]["columns"] == []

    def test_dry_run_writes_nothing(self, app_dir):
        root = app_dir(DEV_SETTINGS_PROJECT)
        assert invoke("--table", "orders", "--dry-run").exit_code == 0
        assert not (root / "app-config.json").exists()

    def test_write_needs_confirmation(self, app_dir):
        root = app_dir(DEV_SETTINGS_PROJECT)
        assert invoke("--table", "orders").exit_code == 2
        assert not (root / "app-config.json").exists()
