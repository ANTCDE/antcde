"""Tests for environment resolution and the `antcde env` commands."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.auth import profiles
from antcde.auth.environments import ENVIRONMENTS, RETIRED_ENVIRONMENTS
from antcde.auth.profiles import CURRENT_PROFILE_USERNAME, SERVICE_NAME
from antcde.commands import auth_cmd
from antcde.commands.auth import get_current_environment, get_environment_config, resolve_environment
from antcde.core.context import RunContext
from antcde.core.errors import AuthError, ConfigError
from antcde.exceptions import ConfigError as LegacyConfigError
from tests.helpers import run_as


class Keys:
    """Convenience accessors on the fake keyring."""

    def __init__(self, fake):
        self.fake = fake

    def set_active(self, env):
        self.fake.set_active(env)

    def active(self):
        return (self.fake.active_profile() or "").partition("/")[0] or None

    def set_token(self, env, token="tok", label="default"):
        self.fake.add_profile(env, label, token)


@pytest.fixture
def keys(fake_keyring):
    return Keys(fake_keyring)


@pytest.fixture
def users(monkeypatch):
    """Token validation without the network: token -> user name; returns the calls."""
    calls = []

    def fetch_user(env, token, label="default"):
        calls.append((env, token))
        return {"id": "u1", "name": "Dev", "email": "dev@example.com"}

    monkeypatch.setattr(auth_cmd, "fetch_user", fetch_user)
    return calls


def invoke(*args, env=None):
    return CliRunner().invoke(cli.app, list(args), env=env or {})


# --- resolve_environment ---

class TestResolveEnvironment:
    def test_stored_value(self, keys):
        keys.set_active("alpha")
        assert resolve_environment() == ("alpha", "stored")
        assert get_current_environment() == "alpha"

    def test_precedence(self, keys, monkeypatch):
        keys.set_active("alpha")
        monkeypatch.setenv("ANTCDE_ENV", "accept")
        assert resolve_environment() == ("accept", "ANTCDE_ENV")
        monkeypatch.setenv("ANTCDE_PROFILE", "production/x")
        assert resolve_environment() == ("production", "ANTCDE_PROFILE")
        with run_as(env="alpha"):
            assert resolve_environment() == ("alpha", "--env")
        with run_as(env="alpha", profile="alpha/demo"):
            assert resolve_environment() == ("alpha", "--profile")
        with run_as(profile="accept/demo"):
            assert resolve_environment() == ("accept", "--profile")

    def test_profile_conflicting_with_env_is_a_usage_error(self, keys):
        with run_as(env="alpha", profile="production/demo"):
            with pytest.raises(ConfigError) as exc:
                resolve_environment()
        assert exc.value.code == "usage"

    def test_bare_label_does_not_choose_an_env(self, keys):
        keys.set_active("alpha")
        with run_as(profile="demo"):
            assert resolve_environment() == ("alpha", "stored")

    def test_empty_env_var_counts_as_unset(self, keys, monkeypatch):
        keys.set_active("alpha")
        monkeypatch.setenv("ANTCDE_ENV", "")
        assert resolve_environment() == ("alpha", "stored")

    def test_nothing_selected_is_a_config_error_not_production(self):
        with pytest.raises(ConfigError) as exc:
            resolve_environment()
        assert exc.value.exit_code == 2 and exc.value.code == "no_environment"
        assert "antcde env use" in exc.value.hint

    def test_unknown_stored_value_is_an_error(self, keys):
        keys.set_active("staging")
        with pytest.raises(ConfigError, match="Stored environment 'staging' is unknown"):
            resolve_environment()

    def test_broken_keyring_is_an_auth_error_not_production(self, fake_keyring):
        fake_keyring.broken = True
        with pytest.raises(AuthError) as exc:
            resolve_environment()
        assert exc.value.exit_code == 4
        assert "ANTCDE_ENV" in exc.value.hint

    def test_broken_keyring_bypassed_by_env_var(self, fake_keyring, monkeypatch):
        fake_keyring.broken = True
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        assert resolve_environment() == ("alpha", "ANTCDE_ENV")

    def test_unknown_env_var_is_an_error(self, monkeypatch):
        monkeypatch.setenv("ANTCDE_ENV", "staging")
        with pytest.raises(ConfigError, match="ANTCDE_ENV"):
            resolve_environment()


class TestNoProductionFallback:
    def test_get_environment_config_unknown(self):
        with pytest.raises(LegacyConfigError):
            get_environment_config("staging")


# --- antcde env / env show / env ls ---

class TestEnvShow:
    def test_bare_env_shows_active(self, keys):
        keys.set_active("alpha")
        keys.set_token("alpha")
        result = invoke("env")
        assert result.exit_code == 0, result.output
        assert "alpha" in result.stdout and "(stored)" in result.stdout
        assert "https://api.alpha.antcde.io" in result.stdout and "✓" in result.stdout

    def test_show_subcommand(self, keys):
        keys.set_active("accept")
        result = invoke("env", "show")
        assert result.exit_code == 0, result.output
        assert "accept" in result.stdout and "✗" in result.stdout

    def test_json(self, keys):
        keys.set_active("alpha")
        keys.set_token("alpha", label="demo")
        result = invoke("env", "--json", "--as", "demo")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["env"] == "alpha" and doc["profile"] == "alpha/demo" and doc["token"] is True
        assert doc["labelSource"] == "--profile"

    def test_label_shown(self, keys):
        keys.set_active("alpha")
        result = invoke("--as", "demo", "env")
        assert "profile alpha/demo" in result.stdout

    def test_global_env_flag(self, keys):
        keys.set_active("alpha")
        result = invoke("--env", "production", "env")
        assert result.exit_code == 0, result.output
        assert "production" in result.stdout and "(from --env)" in result.stdout

    def test_global_env_flag_unknown_is_usage_error(self):
        result = invoke("--env", "staging", "env", env={"COLUMNS": "200"})
        assert result.exit_code == 2
        assert "unknown environment 'staging'" in result.output

    def test_antcde_env_var(self, keys):
        keys.set_active("alpha")
        result = invoke("env", env={"ANTCDE_ENV": "accept"})
        assert result.exit_code == 0, result.output
        assert "accept" in result.stdout and "(from ANTCDE_ENV)" in result.stdout

    def test_override_does_not_leak_into_next_invocation(self, keys):
        keys.set_active("alpha")
        assert "(from --env)" in invoke("--env", "production", "env").stdout
        result = invoke("env")
        assert "alpha" in result.stdout and "(stored)" in result.stdout

    def test_nothing_selected_exits_2(self):
        result = invoke("env")
        assert result.exit_code == 2
        assert "No environment selected" in result.stderr

    def test_broken_keyring_exits_4(self, fake_keyring):
        fake_keyring.broken = True
        result = invoke("env")
        assert result.exit_code == 4
        assert "Could not read the keyring" in result.stderr


class TestEnvLs:
    def test_marks_active_and_token_status(self, keys):
        keys.set_active("alpha")
        keys.set_token("alpha")
        result = invoke("env", "ls")
        assert result.exit_code == 0, result.output
        lines = [line.strip() for line in result.stdout.splitlines()]
        rows = {line.split()[1] if line.startswith("*") else line.split()[0]: line
                for line in lines if any(name in line for name in ENVIRONMENTS)}
        assert rows["alpha"].startswith("*") and "✓" in rows["alpha"]
        assert not rows["production"].startswith("*") and "✗" in rows["production"]
        assert set(rows) == set(ENVIRONMENTS)

    def test_list_is_a_hidden_alias(self, keys):
        keys.set_active("alpha")
        assert invoke("env", "list").exit_code == 0
        assert " list " not in invoke("env", "--help").stdout

    def test_notes_override_source(self, keys):
        keys.set_active("alpha")
        result = invoke("env", "ls", env={"ANTCDE_ENV": "accept"})
        assert "Active: accept (from ANTCDE_ENV" in result.stdout

    def test_still_lists_when_keyring_broken(self, fake_keyring):
        fake_keyring.broken = True
        result = invoke("env", "ls")
        assert result.exit_code == 0, result.output
        assert "production" in result.stdout and "?" in result.stdout
        assert "Could not read the keyring" in result.stderr

    def test_json(self, keys):
        keys.set_active("accept")
        doc = json.loads(invoke("env", "ls", "--json").stdout)
        assert doc["active"] == "accept" and [r["env"] for r in doc["environments"]] == list(ENVIRONMENTS)


# --- antcde env use / token switch ---

class TestEnvUse:
    def test_stores_and_validates(self, keys, users):
        keys.set_token("alpha", "tok-a")
        result = invoke("env", "use", "alpha")
        assert result.exit_code == 0, result.output
        assert keys.active() == "alpha"
        assert users == [("alpha", "tok-a")]
        assert "Token validation successful - user: Dev" in result.output

    def test_without_token_still_switches(self, keys, users):
        result = invoke("env", "use", "accept")
        assert result.exit_code == 0, result.output
        assert keys.active() == "accept"
        assert users == []
        assert "No API token found for accept" in result.output

    def test_unknown_env_writes_nothing(self, keys, users):
        keys.set_active("alpha")
        result = invoke("env", "use", "staging")
        assert result.exit_code == 2
        assert keys.active() == "alpha"
        assert "Unknown environment 'staging'" in result.stderr

    def test_warns_when_env_var_overrides(self, keys, users):
        result = invoke("env", "use", "alpha", env={"ANTCDE_ENV": "accept"})
        assert result.exit_code == 0, result.output
        assert keys.active() == "alpha"
        assert "accept (from ANTCDE_ENV) overrides the stored environment" in result.stderr

    def test_label_of_another_env_is_dropped(self, keys, fake_keyring, users):
        fake_keyring.set_active("alpha", "demo")
        invoke("env", "use", "production")
        assert fake_keyring.active_profile() == "production/default"
        fake_keyring.set_active("production", "demo")
        invoke("env", "use", "production")
        assert fake_keyring.active_profile() == "production/demo"


class TestTokenSwitchAlias:
    def test_behaves_like_env_use_with_deprecation_hint(self, keys, users):
        keys.set_token("alpha")
        result = invoke("token", "switch", "alpha")
        assert result.exit_code == 0, result.output
        assert keys.active() == "alpha"
        assert users
        assert "antcde env use alpha" in result.stderr

    def test_token_group_hidden_from_help(self):
        result = invoke("--help")
        assert " token " not in result.stdout and " auth " in result.stdout


# --- retired environments ---

class TestRetiredDemo:
    def test_demo_is_gone(self):
        assert "demo" not in ENVIRONMENTS
        assert "demo" in RETIRED_ENVIRONMENTS

    def test_stored_demo_says_retired_and_how_to_switch(self, keys):
        keys.set_active("demo")
        with pytest.raises(ConfigError) as exc:
            resolve_environment()
        assert "'demo' has been retired" in exc.value.message
        assert "antcde env use <env>" in exc.value.hint
        assert "production, alpha, accept" in exc.value.hint

    def test_stored_demo_token_is_left_alone(self, keys, fake_keyring):
        keys.set_active("demo")
        keys.set_token("demo", "tok-demo")
        result = invoke("env")
        assert result.exit_code == 2
        assert "has been retired" in result.stderr
        assert fake_keyring.store[(SERVICE_NAME, profiles.token_username("demo", "default"))] == "tok-demo"
        assert keys.active() == "demo"

    def test_stored_demo_can_switch_away(self, keys, users):
        keys.set_active("demo")
        result = invoke("env", "use", "alpha")
        assert result.exit_code == 0, result.output
        assert keys.active() == "alpha"

    def test_env_ls_omits_demo_and_reports_retired(self, keys):
        keys.set_active("demo")
        keys.set_token("demo")
        result = invoke("env", "ls")
        assert result.exit_code == 0, result.output
        assert "demo" not in result.stdout
        assert "has been retired" in result.stderr

    def test_env_use_demo(self, keys, users):
        result = invoke("env", "use", "demo")
        assert result.exit_code == 2
        assert "Unknown environment 'demo' ('demo' has been retired)" in result.stderr
        assert keys.active() is None

    def test_antcde_env_var_demo(self, monkeypatch):
        monkeypatch.setenv("ANTCDE_ENV", "demo")
        with pytest.raises(ConfigError, match="has been retired"):
            resolve_environment()

    def test_global_env_flag_demo(self):
        result = invoke("--env", "demo", "env", env={"COLUMNS": "200"})
        assert result.exit_code == 2
        assert "unknown environment 'demo' ('demo' has been retired)" in result.output


def test_run_context_default_has_no_overrides():
    assert RunContext().env is None and RunContext().profile is None
