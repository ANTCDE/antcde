"""antcde's environment variables and its own name towards the API and MCP clients."""

import anyio

from antcde.api import client
from antcde.auth import profiles
from antcde.core import envvars
from antcde.core.context import RunContext
from antcde.mcp import server


class TestEnvVars:
    def test_value_and_source(self, monkeypatch):
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        assert envvars.get("ANTCDE_ENV") == "alpha" and envvars.source("ANTCDE_ENV") == "ANTCDE_ENV"

    def test_unset(self):
        assert envvars.get("ANTCDE_ENV") == "" and envvars.source("ANTCDE_ENV") is None

    def test_profile_resolution_reports_the_variable_used(self, monkeypatch):
        monkeypatch.setenv("ANTCDE_ENV", "production")
        assert profiles.resolve_env(RunContext()) == ("production", "ANTCDE_ENV")

    def test_token_variable(self, monkeypatch):
        monkeypatch.setenv("ANTCDE_TOKEN", "tok-from-env")
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        profile = profiles.resolve(RunContext())
        assert profile.from_env_token and profile.label_source == "ANTCDE_TOKEN"

    def test_apps_root(self, monkeypatch, tmp_path):
        from antcde.commands import app_finder

        monkeypatch.setenv("ANTCDE_APPS_ROOT", str(tmp_path))
        assert app_finder.find_platform_root() == tmp_path.resolve()


def test_user_agent_and_server_name():
    assert client.user_agent().startswith("antcde/")

    async def name():
        from mcp.shared.memory import create_connected_server_and_client_session

        async with create_connected_server_and_client_session(server.create_server()) as session:
            return (await session.initialize()).serverInfo.name

    assert anyio.run(name) == "antcde"
