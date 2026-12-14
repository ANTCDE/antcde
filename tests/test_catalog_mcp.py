"""Tests for the command catalog, `antcde help --json` and the MCP server."""

import json

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from typer.testing import CliRunner

from antcde import catalog, cli, entry
from antcde.mcp import server as mcp_server

CATALOG = catalog.build()
COMMANDS = {c["path"]: c for c in CATALOG["commands"]}


class TestCatalog:
    def test_top_level(self):
        assert CATALOG["version"]
        assert set(CATALOG["exitCodes"]) == {"0", "1", "2", "3", "4", "130"}
        assert {"error", "code", "exitCode", "requestId", "hint", "details"} <= set(CATALOG["errorContract"]["fields"])
        assert CATALOG["profilePrecedence"]["environment"][0].startswith("--profile")
        assert [o["flags"][0] for o in CATALOG["globalOptions"]][:5] == ["--json", "--yes", "--dry-run", "--as", "--profile"]

    def test_visible_commands_only_with_aliases(self):
        assert "app sync tables" not in COMMANDS and "token store" not in COMMANDS
        assert COMMANDS["table sync"]["aliases"] == ["app sync tables"]
        assert COMMANDS["auth token add"]["aliases"] == ["token store"]
        assert COMMANDS["env use"]["aliases"] == ["token switch"]
        assert list(COMMANDS) == sorted(COMMANDS)

    def test_params_and_meta(self):
        deploy = COMMANDS["app deploy"]
        assert deploy["writes"] and deploy["long_running"] and deploy["mcp"]
        params = {p["name"]: p for p in deploy["params"]}
        assert params["category"]["multiple"] and params["category"]["flags"] == ["--category"]
        assert params["query"]["kind"] == "argument" and not params["query"]["required"]
        assert params["increase_version"]["type"] == "boolean"
        assert not {"antcde_json", "antcde_yes", "antcde_profile"} & set(params)
        api = {p["name"]: p for p in COMMANDS["api"]["params"]}
        assert api["method"]["required"] and api["query"]["multiple"]
        assert COMMANDS["table sync"]["destructive"]
        init = {p["name"]: p for p in COMMANDS["init"]["params"]}
        assert init["project_required"]["negation"] == ["--no-project-required"]

    def test_mcp_flags(self):
        assert not COMMANDS["auth token add"]["mcp"] and not COMMANDS["app serve"]["mcp"]
        assert not COMMANDS["mcp serve"]["mcp"] and COMMANDS["auth whoami"]["mcp"]

    def test_help_json_is_the_catalog(self):
        result = CliRunner().invoke(cli.app, ["help", "--json"])
        assert result.exit_code == 0
        assert [c["path"] for c in json.loads(result.stdout)["commands"]] == list(COMMANDS)
        human = CliRunner().invoke(cli.app, ["help"])
        assert "antcde app deploy" in human.stdout and "(writes)" in human.stdout

    def test_markdown_section(self):
        section = catalog.render_markdown(CATALOG)
        assert section.startswith(catalog.MD_START) and section.endswith(catalog.MD_END)
        assert "`antcde api METHOD PATH [options]`" in section
        text = "intro\n\n" + section + "\n\noutro\n"
        assert catalog.splice(text, section) == text
        assert catalog.splice("intro\n", section) == "intro\n\n" + section + "\n"
        assert "outro" in catalog.splice(text.replace("antcde api", "antcde old"), section)


# --- MCP ---

def with_session(fn, runner=None, profile=None):
    async def main():
        server = mcp_server.create_server(profile=profile, runner=runner, data=CATALOG)
        async with create_connected_server_and_client_session(server) as session:
            return await fn(session)
    return anyio.run(main)


class Recorder:
    def __init__(self, code=0, stdout='{"ok": true}'):
        self.calls = []
        self.code, self.stdout = code, stdout

    async def __call__(self, argv, cwd, timeout):
        self.calls.append((argv, cwd, timeout))
        return self.code, self.stdout, ""


class TestMcpTools:
    def tools(self):
        return {t.name: t for t in with_session(lambda s: s.list_tools()).tools}

    def test_one_tool_per_mcp_command_with_exclusions(self):
        tools = self.tools()
        assert {"app_deploy", "app_create", "table_seed_custom", "auth_whoami", "api", "help",
                "project_show"} <= set(tools)
        for excluded in ("auth_token_add", "auth_token_rm", "auth_profile_use", "auth_profile_set", "env_use",
                         "app_serve", "mcp_serve", "token_store", "app_sync_tables"):
            assert excluded not in tools

    def test_schema_and_annotations(self):
        tools = self.tools()
        deploy = tools["app_deploy"]
        props = deploy.inputSchema["properties"]
        assert props["category"] == {"type": "array", "items": {"type": "string"},
                                     "description": "Store category uuid for a new app (repeatable, 1-2)"}
        assert {"profile", "dry_run", "yes", "cwd"} <= set(props)
        assert deploy.annotations.readOnlyHint is False
        status = tools["app_status"]
        assert status.annotations.readOnlyHint is True and "yes" not in status.inputSchema["properties"]
        assert tools["table_sync"].annotations.destructiveHint is True
        assert tools["api"].inputSchema["required"] == ["method", "path"]

    def test_instructions(self):
        result = anyio.run(self._init_result)
        assert "antcde" in result.instructions

    async def _init_result(self):
        server = mcp_server.create_server(data=CATALOG)
        from mcp.shared.memory import create_client_server_memory_streams
        from mcp.client.session import ClientSession
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tg:
                tg.start_soon(lambda: server.run(server_streams[0], server_streams[1],
                                                 server.create_initialization_options(), raise_exceptions=True))
                async with ClientSession(client_streams[0], client_streams[1]) as session:
                    result = await session.initialize()
                tg.cancel_scope.cancel()
        return result


class TestMcpCalls:
    def call(self, name, arguments, runner, profile=None):
        return with_session(lambda s: s.call_tool(name, arguments), runner=runner, profile=profile)

    def test_argv_and_structured_result(self):
        runner = Recorder(stdout='{"version": "1"}')
        result = self.call("app_deploy", {"query": "widget", "category": ["c1", "c2"], "yes": True,
                                          "dry_run": True, "increase_version": True, "profile": "alpha/demo"},
                           runner)
        argv, cwd, timeout = runner.calls[0]
        assert argv == ["--json", "--profile", "alpha/demo", "--yes", "--dry-run", "app", "deploy",
                        "--iv", "--category", "c1", "--category", "c2", "--", "widget"]
        assert timeout == mcp_server.LONG_TIMEOUT and cwd is None
        assert result.isError is False and result.structuredContent == {"version": "1"}

    def test_server_profile_label_and_negated_flag(self):
        runner = Recorder()
        self.call("init", {"project_required": False, "title": "T"}, runner, profile="demo")
        argv = runner.calls[0][0]
        assert argv[:3] == ["--json", "--as", "demo"] and "--no-project-required" in argv
        assert argv[argv.index("--title") + 1] == "T"

    def test_read_tools_have_no_yes(self):
        runner = Recorder()
        result = self.call("app_status", {"yes": True}, runner)
        assert result.isError and runner.calls == []
        assert "--yes" not in mcp_server.argv_for(COMMANDS["app status"], {"yes": True}, None)

    def test_error_result(self):
        error = {"error": "needs --yes", "code": "write_refused", "exitCode": 3}
        result = self.call("api", {"method": "POST", "path": "tables"}, Recorder(3, json.dumps(error)))
        assert result.isError is True and result.structuredContent == error

    def test_list_output_is_wrapped(self):
        result = self.call("license_ls", {}, Recorder(0, "[1, 2]"))
        assert result.structuredContent == {"result": [1, 2]}

    def test_bad_cwd(self, tmp_path):
        runner = Recorder()
        result = self.call("app_status", {"cwd": str(tmp_path / "nope")}, runner)
        assert result.isError and runner.calls == []
        self.call("app_status", {"cwd": str(tmp_path)}, runner)
        assert runner.calls[0][1] == str(tmp_path)

    def test_invalid_arguments_are_rejected(self):
        runner = Recorder()
        result = self.call("api", {"method": "GET"}, runner)
        assert result.isError and runner.calls == []


def test_real_subprocess_call(tmp_path):
    code, stdout, _ = anyio.run(mcp_server.run_antcde, ["--json", "version"], str(tmp_path), 60)
    assert code == 0 and "version" in json.loads(stdout)
    code, stdout, _ = anyio.run(mcp_server.run_antcde, ["--json", "help"], str(tmp_path), 60)
    assert code == 0 and json.loads(stdout)["commands"]


def test_mcp_serve_refuses_json():
    result = CliRunner().invoke(cli.app, ["mcp", "serve", "--json"])
    assert result.exit_code == 2


# --- ai_instructions ---

class TestAiInstructions:
    def test_antcde_md_commands_are_current(self):
        text = catalog.antcde_md_path().read_text(encoding="utf-8")
        assert catalog.splice(text, catalog.render_markdown(CATALOG)) == text, \
            "ai_instructions/antcde.md is stale: run `python -m antcde.catalog --write-md`"

    def test_antcde_md_rules(self):
        text = catalog.antcde_md_path().read_text(encoding="utf-8")
        for rule in ("never call the API with `curl`", "--dry-run", "--yes", "--as LABEL", "exits 3"):
            assert rule.lower() in text.lower()

    def test_mcp_instructions_are_the_rules_without_the_table(self):
        text = mcp_server.instructions()
        assert text.startswith("# antcde: how AI talks to ANT") and "| Command |" not in text
        assert not text.endswith("## Commands")

    def test_context_md_points_to_antcde_md(self):
        context = catalog.antcde_md_path().with_name("context.md").read_text(encoding="utf-8")
        assert "antcde.md" in context

    def test_help_claude_md(self):
        result = CliRunner().invoke(cli.app, ["help", "--claude-md"])
        assert result.exit_code == 0 and result.stdout.startswith("## ANT access (antcde)")
        assert "antcde mcp serve" in result.stdout and "--dry-run" in result.stdout
        doc = json.loads(CliRunner().invoke(cli.app, ["help", "--claude-md", "--json"]).stdout)
        assert doc["claudeMd"] == result.stdout


class TestCreateClaudeMd:
    def fake_clone(self, monkeypatch, with_claude_md=False):
        import os

        from antcde.commands import create as create_mod

        def clone(argv, **kwargs):
            os.makedirs(argv[-1])
            if with_claude_md:
                with open(os.path.join(argv[-1], "CLAUDE.md"), "w") as f:
                    f.write("template's own\n")

        monkeypatch.setattr(create_mod.subprocess, "run", clone)

    def test_writes_claude_md(self, tmp_path, monkeypatch, fake_keyring):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        self.fake_clone(monkeypatch)
        result = CliRunner().invoke(cli.app, ["app", "create", "My App", "--json"])
        assert result.exit_code == 0, result.output
        text = (tmp_path / "ca_my-app" / "CLAUDE.md").read_text()
        assert text.startswith("# My App\n\n## ANT access (antcde)")
        assert (tmp_path / "ca_my-app" / "dev" / "ai-instructions" / "antcde.md").exists()
        settings = json.loads((tmp_path / "ca_my-app" / "dev" / "dev-settings.json").read_text())
        assert settings["categories"] == [] and settings["environments"]["alpha"]["license"] == ""

    def test_keeps_an_existing_claude_md(self, tmp_path, monkeypatch, fake_keyring):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        self.fake_clone(monkeypatch, with_claude_md=True)
        assert CliRunner().invoke(cli.app, ["app", "create", "My App"]).exit_code == 0
        assert (tmp_path / "ca_my-app" / "CLAUDE.md").read_text() == "template's own\n"


# --- examples ---

def _resolve(example):
    """The command an example runs and the options it uses; fails on unknown commands or flags."""
    import shlex

    from antcde.core.clicompat import is_group
    from antcde.core.globals import GLOBAL_FLAGS

    words = shlex.split(example.split(">>")[0])
    assert words[0] == "antcde", example
    words = words[1:]
    if words[:1] == ["--env"]:
        words = words[2:]
    cmd = entry.build()
    path = []
    while is_group(cmd):
        assert words and words[0] in cmd.commands, f"{example}: no command {words[:1]}"
        path.append(words[0])
        cmd = cmd.commands[words.pop(0)]
    known = {opt for p in cmd.params for opt in getattr(p, "opts", []) + getattr(p, "secondary_opts", [])}
    for word in words:
        if word.startswith("-"):
            assert word in known or word in GLOBAL_FLAGS, f"{example}: unknown option {word}"
    return " ".join(path)


def test_every_visible_command_has_valid_examples():
    data = catalog.build()
    for command in data["commands"]:
        assert command["examples"], f"{command['path']} has no examples"
        for example in command["examples"]:
            assert _resolve(example) == command["path"], example


def test_examples_reach_help_mcp_and_markdown():
    from typer.testing import CliRunner

    from antcde import cli
    from antcde.mcp import server

    help_text = CliRunner().invoke(cli.app, ["app", "status", "--help"], env={"COLUMNS": "200"}).stdout
    assert "Examples:" in help_text and "antcde app status --json" in help_text
    status = next(c for c in catalog.build()["commands"] if c["path"] == "app status")
    assert "antcde app status --json" in server.tool_for(status).description
    assert "`antcde app status --json`" in catalog.render_markdown()


def test_param_types_on_every_click_implementation():
    """typer >= 0.27 names its vendored int type "int", click "integer": both are integers."""
    seed = next(c for c in catalog.build()["commands"] if c["path"] == "table seed")
    types = {p["name"]: p["type"] for p in seed["params"]}
    assert types["count"] == "integer" and types["no_wait"] == "boolean" and types["file"] == "string"
