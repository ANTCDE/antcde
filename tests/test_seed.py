"""Tests for `antcde table seed` and records/import (CSV, chunks, 201/202/400)."""

import base64
import csv
import io
import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.api import tables as api_tables
from antcde.core.context import RunContext
from antcde.core.errors import ApiError
from tests.helpers import FakeHttp, FakeResponse, make_client

LICENSE_ID = "lic-aaa"
PROJECT_ID = "proj-bbb"
TABLE_ID = "tbl-ccc"

DEV_SETTINGS_PROJECT = {
    "environments": {"alpha": {"license": LICENSE_ID, "project": PROJECT_ID, "store": {"app-id": ""}}},
    "project-required": True,
}
DEV_SETTINGS_LICENSE = {"license": LICENSE_ID, "project-required": False}

APP_CONFIG = {
    "version": "1.0.0",
    "tables": [
        {"name": "my_table", "columns": [
            {"name": "col_text", "type": "text", "required": True},
            {"name": "col_flag", "type": "boolean", "required": True},
            {"name": "col_when", "type": "date", "required": True},
            {"name": "col_pick", "type": "dropdown", "required": True},
            {"name": "col_missing", "type": "text", "required": True},
        ]},
        {"name": "not_in_ant", "columns": [{"name": "x", "type": "text", "required": True}]},
    ],
}

ANT_COLUMNS = [
    {"id": "c1", "name": "col_text", "type": "text"},
    {"id": "c2", "name": "col_flag", "type": "boolean"},
    {"id": "c3", "name": "col_when", "type": "date"},
    {"id": "c4", "name": "col_pick", "type": "dropdown", "options_value": '["Low", "High"]'},
    {"id": "c5", "name": "ant_only", "type": "text"},
]


def decode(call):
    text = base64.b64decode(call["json"]["records"]).decode("utf-8")
    return text, list(csv.reader(io.StringIO(text)))


# --- CSV and chunks ---

class TestCsv:
    def test_header_quoting_and_no_blank_lines(self):
        text = api_tables.to_csv(
            [{"id": "x", "a": 'say "hi", ok', "b": True, "c": None}, {"a": "two\nlines", "b": False, "c": [1, 2]}],
            ["id", "a", "b", "c"])
        assert text == 'a,b,c\n"say ""hi"", ok",true,\n"two\nlines",false,"[1, 2]"\n'
        assert "\r" not in text and "\n\n" not in text

    def test_chunks_by_bytes_each_with_header(self):
        rows = [{"a": "x" * 40} for _ in range(10)]
        chunks = api_tables.csv_chunks(rows, ["a"], max_bytes=150)
        assert sum(len(r) for r, _ in chunks) == 10 and len(chunks) > 1
        assert all(text.startswith("a\n") and len(text.encode()) <= 150 for _, text in chunks)


# --- import_csv responses ---

def importer(routes, run=None):
    http = FakeHttp(routes)
    return make_client(http, run=run or RunContext(yes=True)), http


class TestImport:
    def test_sync_201_counts(self):
        client, http = importer({f"POST tables/{TABLE_ID}/records/import": FakeResponse(201, {
            "message": "Successfully processed 2 records (2 created) in 0.1 seconds.", "warnings": ["No 'id' column"]})})
        result = api_tables.import_csv(client, TABLE_ID, [{"a": "1"}, {"a": "2"}], ["a"],
                                       license_id=LICENSE_ID, project_id=PROJECT_ID)
        assert result["rows"] == 2 and result["created"] == 2
        assert result["chunks"][0]["warnings"] == ["No 'id' column"]
        call = http.calls[0]
        assert call["headers"]["X-License-ID"] == LICENSE_ID and call["headers"]["X-Project-ID"] == PROJECT_ID
        assert decode(call)[1] == [["a"], ["1"], ["2"]]

    def test_async_202_polls_the_job(self):
        client, http = importer({
            f"POST tables/{TABLE_ID}/records/import": FakeResponse(202, {"async": True, "job_status_id": "job-1"}),
            "GET jobs/job-1": [FakeResponse(200, {"status": "queued"}), FakeResponse(200, {"status": "processing"}),
                               FakeResponse(200, {"status": "completed",
                                                  "message": "Successfully processed 150 records (150 created)"})],
        })
        result = api_tables.import_csv(client, TABLE_ID, [{"a": str(i)} for i in range(150)], ["a"])
        assert result["created"] == 150 and result["chunks"][0]["jobId"] == "job-1"
        assert [c["path"].rsplit("/", 1)[-1] for c in http.calls].count("job-1") == 3

    def test_async_no_wait_returns_the_job(self):
        client, http = importer({f"POST tables/{TABLE_ID}/records/import": FakeResponse(
            202, {"job_status_id": "job-9"})})
        result = api_tables.import_csv(client, TABLE_ID, [{"a": "1"}], ["a"], wait=False)
        assert result["chunks"][0] == {"rows": 1, "async": True, "jobId": "job-9"}
        assert len(http.calls) == 1

    def test_failed_job(self):
        client, _ = importer({
            f"POST tables/{TABLE_ID}/records/import": FakeResponse(202, {"job_status_id": "job-1"}),
            "GET jobs/job-1": FakeResponse(200, {"status": "failed", "message": "Row 3: invalid date"}),
        })
        with pytest.raises(ApiError) as exc:
            api_tables.import_csv(client, TABLE_ID, [{"a": "1"}], ["a"])
        assert exc.value.code == "import_failed" and "invalid date" in exc.value.message

    def test_job_timeout(self, monkeypatch):
        monkeypatch.setattr(api_tables, "JOB_TIMEOUT_SECONDS", 4)
        client, _ = importer({
            f"POST tables/{TABLE_ID}/records/import": FakeResponse(202, {"job_status_id": "job-1"}),
            "GET jobs/job-1": FakeResponse(200, {"status": "processing"}),
        })
        with pytest.raises(ApiError) as exc:
            api_tables.import_csv(client, TABLE_ID, [{"a": "1"}], ["a"])
        assert exc.value.code == "import_timeout" and "jobs/job-1" in exc.value.hint

    def test_400_nothing_imported_with_errors(self):
        client, _ = importer({f"POST tables/{TABLE_ID}/records/import": FakeResponse(400, {
            "message": "Row 2: 'x' is not a valid date (and 1 more error)",
            "errors": ["Row 2: 'x' is not a valid date", "Row 3: 'y' is not a valid date"], "warnings": []})})
        with pytest.raises(ApiError) as exc:
            api_tables.import_csv(client, TABLE_ID, [{"a": "1"}], ["a"])
        assert exc.value.status == 400 and len(exc.value.details["errors"]) == 2

    def test_chunks_are_separate_requests(self, monkeypatch):
        client, http = importer({f"POST tables/{TABLE_ID}/records/import": FakeResponse(201, {
            "message": "Successfully processed 1 records (1 created)"})})
        result = api_tables.import_csv(client, TABLE_ID, [{"a": "x" * 50} for _ in range(4)], ["a"], max_bytes=120)
        assert len(http.calls) == 2 and result["rows"] == 4
        assert [decode(c)[1][0] for c in http.calls] == [["a"], ["a"]]

    def test_dry_run_describes_without_payload(self):
        client, http = importer({}, run=RunContext(dry_run=True))
        result = api_tables.import_csv(client, TABLE_ID, [{"a": "1"}], ["a"])
        assert http.calls == [] and result["chunks"][0]["dryRun"]
        assert client.planned[0]["body"]["records"]["rows"] == 1


# --- the command ---

@pytest.fixture
def seeded(tmp_path, monkeypatch, api):
    def setup(dev_settings):
        (tmp_path / "dev").mkdir(exist_ok=True)
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps(dev_settings))
        (tmp_path / "app-config.json").write_text(json.dumps(APP_CONFIG))
        monkeypatch.chdir(tmp_path)
    tables = [{"id": TABLE_ID, "name": "my_table"}]
    api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, tables)
    api.routes[f"GET licenses/{LICENSE_ID}/tables"] = FakeResponse(200, tables)
    api.routes[f"GET tables/{TABLE_ID}/columns"] = FakeResponse(200, ANT_COLUMNS)
    api.routes[f"POST tables/{TABLE_ID}/records/import"] = FakeResponse(201, {
        "message": "Successfully processed 3 records (3 created) in 0.2 seconds."})
    return setup


def seed(*args):
    return CliRunner().invoke(cli.app, ["table", "seed", *args])


def imports(http):
    return [c for c in http.calls if c["path"].endswith("/records/import")]


class TestSeedCommand:
    def test_generates_valid_csv_for_ant_columns(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        result = seed("--count", "3", "--yes", "--json")
        assert result.exit_code == 0, result.output
        [call] = imports(api)
        text, rows = decode(call)
        assert rows[0] == ["col_text", "col_flag", "col_when", "col_pick"]
        assert len(rows) == 4
        for row in rows[1:]:
            assert row[1] in ("true", "false") and len(row[2]) == 10 and row[3] in ("Low", "High")
        doc = json.loads(result.stdout)
        assert doc["tables"][0]["created"] == 3 and doc["skipped"] == ["not_in_ant"]
        assert rows[1][0] not in result.stderr  # generated values are never printed

    def test_license_level(self, seeded, api):
        seeded(DEV_SETTINGS_LICENSE)
        assert seed("--count", "2", "--yes").exit_code == 0
        assert any(c["path"].endswith(f"licenses/{LICENSE_ID}/tables") for c in api.calls)
        assert "X-Project-ID" not in imports(api)[0]["headers"]

    def test_without_yes_is_refused(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        assert seed("--json").exit_code == 3
        assert imports(api) == []

    def test_dry_run(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        result = seed("--count", "2", "--dry-run", "--json")
        assert result.exit_code == 0, result.output
        assert imports(api) == []
        assert json.loads(result.stdout)["planned"][0]["body"]["records"]["rows"] == 2

    def test_import_error_exits_1(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        api.routes[f"POST tables/{TABLE_ID}/records/import"] = FakeResponse(400, {
            "message": "Row 2 invalid", "errors": ["Row 2 invalid"]})
        result = seed("--yes", "--json")
        assert result.exit_code == 1
        assert json.loads(result.stdout)["details"]["errors"] == ["Row 2 invalid"]

    def test_hidden_alias(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        result = CliRunner().invoke(cli.app, ["app", "sync", "seed", "--count", "1", "--yes"])
        assert result.exit_code == 0, result.output
        assert " sync " not in CliRunner().invoke(cli.app, ["app", "--help"]).stdout


class TestSeedScope:
    """`--table`, `--license` and `--project`: seeding without building an app directory first."""

    def test_table_filters_app_config(self, seeded, api):
        seeded(DEV_SETTINGS_PROJECT)
        result = seed("--table", "my_table", "--count", "2", "--yes", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["skipped"] == []  # not_in_ant was not asked for
        assert len(imports(api)) == 1

    def test_outside_an_app_directory_uses_ant_columns(self, isolated, tmp_path, api):
        tables = [{"id": TABLE_ID, "name": "my_table"}]
        api.routes[f"GET projects/{PROJECT_ID}/tables"] = FakeResponse(200, tables)
        api.routes[f"GET tables/{TABLE_ID}/columns"] = FakeResponse(200, ANT_COLUMNS)
        api.routes[f"POST tables/{TABLE_ID}/records/import"] = FakeResponse(201, {"message": "ok"})
        result = seed("--table", "my_table", "--license", LICENSE_ID, "--project", PROJECT_ID,
                      "--count", "2", "--dry-run", "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["level"] == "project" and doc["dryRun"] is True
        assert doc["planned"][0]["body"]["records"]["rows"] == 2
        assert imports(api) == []

    def test_unknown_table_is_skipped(self, isolated, api):
        api.routes[f"GET licenses/{LICENSE_ID}/tables"] = FakeResponse(200, [])
        result = seed("--table", "nope", "--license", LICENSE_ID, "--dry-run", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["skipped"] == ["nope"]

    def test_project_needs_license(self, isolated, api):
        result = seed("--table", "x", "--project", PROJECT_ID, "--json")
        assert result.exit_code == 2
        assert "--license" in json.loads(result.stdout)["error"]

    def test_no_app_config_without_table_hints_at_table(self, isolated, api):
        result = seed("--license", LICENSE_ID, "--json")
        assert result.exit_code == 2
        assert "--table" in json.loads(result.stdout)["hint"]


def test_faker_is_imported_lazily():
    import subprocess
    import sys

    code = "import sys, antcde.cli; print('faker' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "False"
