"""Tests for `antcde app sync tables` — table/column sync at project and license level."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from tests.helpers import FakeResponse

LICENSE_ID = "lic-aaa"
PROJECT_ID = "proj-bbb"
TABLE_ID = "tbl-ccc"

DEV_SETTINGS_PROJECT = {
    "environments": {"alpha": {"license": LICENSE_ID, "project": PROJECT_ID, "store": {"app-id": ""}}},
    "project-required": True,
    "title": "Test App",
}
DEV_SETTINGS_LICENSE = {"license": LICENSE_ID, "project-required": False, "title": "Test App"}

APP_CONFIG = {
    "version": "1.0.0",
    "tables": [{
        "name": "my_table",
        "columns": [
            {"name": "col_a", "type": "text", "required": True},
            {"name": "col_b", "type": "int", "required": False, "hint": "B hint"},
        ],
    }],
}


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    def setup(dev_settings, app_config=APP_CONFIG):
        (tmp_path / "dev").mkdir(exist_ok=True)
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps(dev_settings), encoding="utf-8")
        (tmp_path / "app-config.json").write_text(json.dumps(app_config), encoding="utf-8")
        monkeypatch.chdir(tmp_path)
    return setup


def invoke(*args):
    return CliRunner().invoke(cli.app, ["app", "sync", "tables", *args])


def writes(http):
    return [(c["method"], c["path"].split("/api/2.0/")[1]) for c in http.calls if c["method"] != "GET"]


class TestProjectLevel:
    def test_adds_missing_and_deletes_extra_columns(self, api, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, [{"id": TABLE_ID, "name": "my_table"}])
        api.routes[f"GET tables/{TABLE_ID}/columns"] = FakeResponse(200, [
            {"id": "c-a", "name": "col_a", "type": "text"}, {"id": "c-x", "name": "col_extra", "type": "text"}])
        api.routes["POST columns"] = FakeResponse(201, {"id": "c-b"})
        api.routes["DELETE columns/c-x"] = FakeResponse(200, {"message": "deleted"})

        result = invoke("--yes", "--json")

        assert result.exit_code == 0, result.output
        assert writes(api) == [("POST", "columns"), ("DELETE", "columns/c-x")]
        post = next(c for c in api.calls if c["method"] == "POST")
        assert post["json"] == {"name": "col_b", "type": "integer", "table": TABLE_ID, "required": False,
                                "hint": "B hint"}
        assert all(c["headers"]["X-License-ID"] == LICENSE_ID for c in api.calls)
        doc = json.loads(result.stdout)
        assert doc["applied"] is True and doc["level"] == "project"

    def test_no_changes(self, api, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, [{"id": TABLE_ID, "name": "my_table"}])
        api.routes[f"GET tables/{TABLE_ID}/columns"] = FakeResponse(200, [
            {"id": "c-a", "name": "col_a"}, {"id": "c-b", "name": "col_b"}])
        result = invoke("--json")
        assert result.exit_code == 0, result.output
        assert writes(api) == []
        assert json.loads(result.stdout)["changes"] == []

    def test_without_yes_is_refused(self, api, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, [])
        result = invoke("--json")
        assert result.exit_code == 3
        assert writes(api) == []

    def test_dry_run_plans_without_sending(self, api, app_dir):
        app_dir(DEV_SETTINGS_PROJECT)
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, [])
        result = invoke("--dry-run", "--json")
        assert result.exit_code == 0, result.output
        assert writes(api) == []
        planned = json.loads(result.stdout)["planned"]
        assert [(p["method"], p["url"].split("/api/2.0/")[1]) for p in planned] == [
            ("POST", "tables"), ("POST", "columns"), ("POST", "columns")]
        assert planned[0]["headers"]["Authorization"] == "Bearer ***"
        assert planned[1]["body"]["table"] == "<new table my_table>"
        assert "tok-alpha" not in result.stdout


class TestLicenseLevel:
    def test_creates_table_at_license_level(self, api, app_dir):
        app_dir(DEV_SETTINGS_LICENSE)
        api.routes[f"GET licenses/{LICENSE_ID}/tables"] = FakeResponse(200, [])
        api.routes["POST tables"] = FakeResponse(201, {"id": "new-t", "name": "my_table"})
        api.routes["POST columns"] = FakeResponse(201, {"id": "c"})

        result = invoke("--yes")

        assert result.exit_code == 0, result.output
        assert writes(api) == [("POST", "tables"), ("POST", "columns"), ("POST", "columns")]
        create = next(c for c in api.calls if c["path"].endswith("/tables") and c["method"] == "POST")
        assert create["json"] == {"license": LICENSE_ID, "name": "my_table",
                                  "propagate": {"enabled": False, "with_data": False}}
        assert all(c["json"]["table"] == "new-t" for c in api.calls if c["path"].endswith("/columns"))


class TestFailures:
    def test_unknown_type_and_api_error_are_a_partial_failure(self, api, app_dir):
        config = {"tables": [{"name": "my_table", "columns": [
            {"name": "weird", "type": "hologram"}, {"name": "ok", "type": "text"}]}]}
        app_dir(DEV_SETTINGS_PROJECT, config)
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, [{"id": TABLE_ID, "name": "my_table"}])
        api.routes[f"GET tables/{TABLE_ID}/columns"] = FakeResponse(200, [])
        api.routes["POST columns"] = FakeResponse(422, {"message": "The name has already been taken.",
                                                        "errors": {"name": ["taken"]}})
        result = invoke("--yes", "--json")
        assert result.exit_code == 1
        doc = json.loads(result.stdout)
        assert doc["code"] == "partial_failure" and len(doc["details"]["failures"]) == 2

    def test_missing_dev_settings(self, api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = invoke("--json")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["code"] == "file_not_found"

    def test_missing_license(self, api, app_dir):
        app_dir({"environments": {"alpha": {"license": "", "project": "p"}}})
        result = invoke("--json")
        assert result.exit_code == 2
