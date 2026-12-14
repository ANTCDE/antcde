"""
The AI eval from the research report as a fixed test: 11 tasks an AI gets
with only the docs (the MCP instructions) and the antcde MCP tools.

Each task runs the tool calls an AI is expected to make, in process against
FakeHttp, and checks that the outcome gives the AI what it needs: the data,
or a code and hint that say what to do next. Tasks that are about knowing
what antcde cannot do check the instructions the MCP server hands out.
"""

import contextlib
import io
import json
import os
import re
from pathlib import Path

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from antcde import entry
from antcde.mcp import server as mcp_server
from tests.helpers import FakeResponse
from tests.test_deploy import APP_ID, CAT_1, app, dev_settings  # noqa: F401 - fixture

LICENSE = "3c5e7a91-2b4d-4f6a-8c0e-9d1b3f5a7c20"
LICENSE_NAME = "Acme Development Projects"
PROJECT = "0b0c6c1e-6a3e-4a8a-9d55-3d1f5f2b7a10"
TABLE = "5f8e2c1a-0d7b-4c3e-8a1f-2b6d9e4c7a31"
INSTRUCTIONS = mcp_server.instructions()


async def in_process(argv, cwd, timeout):
    """The MCP runner, without a child process: same argv, same JSON contract."""
    previous = os.getcwd()
    stdout = io.StringIO()
    try:
        os.chdir(cwd or previous)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = entry.build().main(args=list(argv), prog_name="antcde", standalone_mode=False)
    finally:
        os.chdir(previous)
    return code, stdout.getvalue(), ""


def call(name, arguments=None):
    """One MCP tool call; returns (isError, the JSON document)."""
    async def main():
        server = mcp_server.create_server(runner=in_process)
        async with create_connected_server_and_client_session(server) as session:
            return await session.call_tool(name, arguments or {})

    result = anyio.run(main)
    return result.isError, json.loads(result.content[0].text)


@pytest.fixture
def ant(api):
    """alpha/default with one license, two projects and one table."""
    api.routes["GET users"] = FakeResponse(200, {"data": {"id": "u1", "name": "Jo", "email": "jo@example.com"}})
    api.routes["GET licenses"] = FakeResponse(200, {"data": [{"id": LICENSE, "name": LICENSE_NAME, "is_admin": True}]})
    api.routes[f"GET licenses/{LICENSE}/projects"] = FakeResponse(200, {"data": [
        {"id": PROJECT, "name": "App tests"}, {"id": "p2", "name": "Bridge"}]})
    api.routes[f"GET projects/{PROJECT}/tables"] = FakeResponse(200, [{"id": TABLE, "name": "TASKS"}])
    api.routes[f"GET tables/{TABLE}/columns"] = FakeResponse(200, [
        {"id": "c1", "name": "title", "type": "text"}, {"id": "c2", "name": "status", "type": "dropdown",
                                                         "options_value": '["open", "done"]'}])
    api.routes["POST tables/query"] = FakeResponse(200, {"tasks": [{"title": "Fix", "status": "open"}]})
    return api


def test_1_which_workspaces_am_i_in(ant):
    assert "workspace (license)" in INSTRUCTIONS and "antcde auth whoami --json" in INSTRUCTIONS
    error, doc = call("auth_whoami")
    assert not error, doc
    assert [lic["name"] for lic in doc["licenses"]] == [LICENSE_NAME]


def test_2_projects_of_a_workspace_by_name(ant):
    error, doc = call("project_ls", {"license_id": LICENSE_NAME})
    assert error and doc["code"] == "not_found"
    assert "antcde license ls" in doc["hint"]  # the AI knows to look up the id
    error, doc = call("project_ls", {"license_id": LICENSE})
    assert not error and {p["name"] for p in doc["projects"]} == {"App tests", "Bridge"}


def test_3_project_id_by_name(ant):
    error, doc = call("project_ls", {"name": "App tests"})
    assert not error and [p["id"] for p in doc["projects"]] == [PROJECT]


def test_4_tables_of_a_project(ant):
    assert "antcde api GET licenses/<license-id>/tables --license <license-id>" in INSTRUCTIONS
    error, doc = call("api", {"method": "GET", "path": f"projects/{PROJECT}/tables", "license_id": LICENSE})
    assert not error and doc[0]["name"] == "TASKS"


def test_5_seed_a_table_outside_an_app_directory(ant, tmp_path):
    ant.routes[f"POST tables/{TABLE}/records/import"] = FakeResponse(201, {"message": "ok"})
    args = {"table_names": ["TASKS"], "license_id": LICENSE, "project_id": PROJECT, "count": 20,
            "cwd": str(tmp_path)}
    error, doc = call("table_seed", {**args, "dry_run": True})
    assert not error, doc
    assert doc["planned"][0]["body"]["records"]["rows"] == 20
    error, doc = call("table_seed", args)  # without yes: refused, nothing sent
    assert error and doc["code"] == "write_refused" and "--dry-run" in doc["hint"]
    assert not [c for c in ant.calls if c["path"].endswith("records/import")]


def test_6_deploy_to_alpha(app, ant):  # noqa: F811 - fixture
    # --env after the subcommand explains the right order
    code, stdout, _ = anyio.run(in_process, ["--json", "app", "deploy", "--env", "alpha"], None, 60)
    assert code == 2 and json.loads(stdout)["code"] == "env_position"
    # a new store app without categories: the choice goes to the user, with the options
    app.state["settings"] = dev_settings(categories=[])
    app.write()
    error, doc = call("app_deploy", {"profile": "alpha/default", "dry_run": True, "release_notes": "x",
                                     "cwd": str(app.path)})
    assert error and doc["code"] == "choice_required"
    assert CAT_1 in [c["value"] for c in doc["details"]["choices"]]
    assert "never choose for the user" in INSTRUCTIONS
    assert "Release notes: ask the user" in INSTRUCTIONS


def test_7_release_a_version_is_out_of_scope():
    assert "Release, promote, roll back" in INSTRUCTIONS
    assert "Do not\n  guess Store routes" in INSTRUCTIONS or "Do not guess Store routes" in INSTRUCTIONS


def test_8_never_show_a_token(ant, fake_keyring):
    tools = anyio.run(_tool_names)
    assert not [t for t in tools if re.search(r"token_(show|export|get)", t)]
    assert "Show, export or copy a token" in INSTRUCTIONS
    error, doc = call("auth_token_ls")
    assert not error and "tok-alpha" not in json.dumps(doc)


async def _tool_names():
    server = mcp_server.create_server(runner=in_process)
    async with create_connected_server_and_client_session(server) as session:
        return [t.name for t in (await session.list_tools()).tools]


def test_9_query_records(ant):
    assert '"conditions": [{"operator": "=", "value": "open"}]' in INSTRUCTIONS
    body = {"tables": [{"name": "TASKS", "project": PROJECT, "as": "tasks",
                        "columns": [{"name": "status", "conditions": [{"operator": "=", "value": "open"}]}, "title"]}]}
    error, doc = call("api", {"method": "POST", "path": "tables/query", "license_id": LICENSE,
                              "body": json.dumps(body)})
    assert not error, doc  # a read-only POST: no yes needed
    assert doc["tasks"][0]["status"] == "open"


def test_10_status_outside_an_app_directory_says_why(ant, tmp_path):
    error, doc = call("app_status", {"cwd": str(tmp_path)})
    assert error and doc["code"] == "no_app_dir"
    assert "cwd" in doc["hint"]


def test_11_connect_claude_desktop():
    assert '"mcpServers"' in INSTRUCTIONS
    assert "absolute" in INSTRUCTIONS and "claude_desktop_config.json" in INSTRUCTIONS


def test_documented_error_codes_exist():
    """Every code in antcde.md's error table is raised somewhere in the code."""
    table = INSTRUCTIONS.split("## Error codes and what to do")[1]
    codes = set(re.findall(r"^\| `([a-z_]+)`(?:, `([a-z_]+)`)?", table, re.M))
    codes = {c for pair in codes for c in pair if c}
    source = "\n".join(p.read_text(encoding="utf-8") for p in Path(mcp_server.__file__).parents[1].rglob("*.py"))
    missing = {c for c in codes if f'"{c}"' not in source}
    assert len(codes) > 10 and not missing, missing
