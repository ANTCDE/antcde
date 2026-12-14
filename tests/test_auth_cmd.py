"""Tests for `antcde auth token|profile` and the hidden `antcde token` aliases."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.auth import profiles
from antcde.auth.profiles import CURRENT_PROFILE_USERNAME, INDEX_USERNAME, SERVICE_NAME
from antcde.commands import auth_cmd
from antcde.core.errors import AuthError
from tests.test_profiles import make_jwt

SENTINEL = make_jwt(jti="tok-SENTINEL-1")


@pytest.fixture
def users(monkeypatch):
    calls = []

    def fetch_user(env, token, label="default"):
        calls.append((env, token))
        if token == "bad":
            raise AuthError(f"Token rejected by {env} (expired or revoked)", code="auth_invalid", status=401)
        return {"id": "u1", "name": "Dev User", "email": "dev@example.com"}

    monkeypatch.setattr(auth_cmd, "fetch_user", fetch_user)
    return calls


def invoke(*args, input=None, env=None):
    return CliRunner().invoke(cli.app, list(args), input=input, env=env or {})


def stored(fake, username):
    return fake.store.get((SERVICE_NAME, username))


def no_leak(result):
    assert SENTINEL not in result.stdout and SENTINEL not in result.stderr


class TestTokenAdd:
    def test_default_label_from_stdin(self, fake_keyring, users):
        result = invoke("auth", "token", "add", "--env", "alpha", input=SENTINEL + "\n")
        assert result.exit_code == 0, result.output
        assert stored(fake_keyring, "token:alpha/default") == SENTINEL
        assert users == [("alpha", SENTINEL)]
        no_leak(result)

    def test_label_and_writes(self, fake_keyring, users):
        result = invoke("auth", "token", "add", "--env", "alpha", "--as", "demo", "--writes", "allow",
                        "--json", input=SENTINEL + "\n")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["profile"] == "alpha/demo" and doc["writes"] == "allow" and doc["user"] == "Dev User"
        assert doc["expires"].startswith("2100")
        assert stored(fake_keyring, "token:alpha/demo") == SENTINEL
        assert stored(fake_keyring, "token:alpha/default") is None
        no_leak(result)

    def test_profile_flag_gives_env_and_label(self, fake_keyring, users):
        assert invoke("auth", "token", "add", "--profile", "accept/ci", input="t\n").exit_code == 0
        assert stored(fake_keyring, "token:accept/ci") == "t"

    def test_rejected_token_is_not_stored(self, fake_keyring, users):
        result = invoke("auth", "token", "add", "--env", "alpha", "--json", input="bad\n")
        assert result.exit_code == 4
        assert json.loads(result.stdout)["code"] == "auth_invalid"
        assert stored(fake_keyring, "token:alpha/default") is None

    def test_no_validate(self, fake_keyring, users):
        assert invoke("auth", "token", "add", "--env", "alpha", "--no-validate", input="t\n").exit_code == 0
        assert users == [] and stored(fake_keyring, "token:alpha/default") == "t"

    def test_empty_token(self, users):
        result = invoke("auth", "token", "add", "--env", "alpha", "--json", input="\n")
        assert result.exit_code == 2
        assert "--stdin" in json.loads(result.stdout)["hint"]

    def test_env_needed(self, users):
        result = invoke("auth", "token", "add", input="t\n")
        assert result.exit_code == 2

    def test_store_alias(self, fake_keyring, users):
        result = invoke("token", "store", "--env", "accept", input="secret\n")
        assert result.exit_code == 0, result.output
        assert stored(fake_keyring, "token:accept/default") == "secret"
        assert "antcde auth token add" in result.stderr

    def test_store_unknown_env_stores_nothing(self, fake_keyring, users):
        result = invoke("token", "store", "--env", "demo", input="secret\n")
        assert result.exit_code == 2
        assert not any(k[1].startswith("token:") for k in fake_keyring.store)


class TestTokenLs:
    def test_lists_without_tokens(self, fake_keyring, monkeypatch):
        profiles.store_token("alpha", "default", SENTINEL, user="Dev User")
        profiles.store_token("alpha", "demo", "tok-demo", writes="allow")
        fake_keyring.set_active("alpha")
        monkeypatch.setattr(profiles, "keyring_backend", lambda: "keyrings.alt.file.PlaintextKeyring")

        result = invoke("auth", "token", "ls", "--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        rows = {r["profile"]: r for r in doc["profiles"]}
        assert rows["alpha/default"]["active"] and rows["alpha/default"]["user"] == "Dev User"
        assert rows["alpha/default"]["expires"].startswith("2100")
        assert rows["alpha/demo"]["writes"] == "allow" and rows["alpha/demo"]["expires"] is None
        assert "unencrypted" in doc["warning"]
        assert "tok-demo" not in result.stdout
        no_leak(result)

        human = invoke("auth", "token", "ls")
        assert "alpha/demo" in human.stdout and "unencrypted" in human.stdout
        no_leak(human)


class TestTokenRm:
    def test_requires_yes(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        result = invoke("auth", "token", "rm", "alpha/demo", "--json")
        assert result.exit_code == 3
        assert stored(fake_keyring, "token:alpha/demo") == "t"

    def test_removes(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        result = invoke("auth", "token", "rm", "alpha/demo", "--yes")
        assert result.exit_code == 0, result.output
        assert stored(fake_keyring, "token:alpha/demo") is None
        assert "alpha/demo" not in json.loads(stored(fake_keyring, INDEX_USERNAME))["profiles"]

    def test_unknown(self):
        assert invoke("auth", "token", "rm", "alpha/nope", "--yes").exit_code == 2


class TestTokenValidate:
    def test_active_profile(self, fake_keyring, users):
        profiles.store_token("alpha", "default", SENTINEL)
        fake_keyring.set_active("alpha")
        result = invoke("auth", "token", "validate", "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["user"] == "Dev User"
        no_leak(result)

    def test_named_profile_and_legacy_alias(self, fake_keyring, users):
        profiles.store_token("accept", "demo", "tok-d")
        assert invoke("auth", "token", "validate", "accept/demo").exit_code == 0
        assert users[-1] == ("accept", "tok-d")
        profiles.store_token("accept", "default", "tok-acc")
        result = invoke("token", "validate", "--env", "accept")
        assert result.exit_code == 0, result.output
        assert users[-1] == ("accept", "tok-acc")

    def test_invalid(self, users):
        profiles.store_token("alpha", "default", "bad")
        assert invoke("auth", "token", "validate", "alpha/default").exit_code == 4

    def test_missing(self, users):
        result = invoke("auth", "token", "validate", "alpha/default", "--json")
        assert result.exit_code == 4
        assert json.loads(result.stdout)["hint"] == "antcde auth token add --env alpha"


class TestProfile:
    def test_use_requires_yes_and_sets_both_keys(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        assert invoke("auth", "profile", "use", "alpha/demo").exit_code == 3
        result = invoke("auth", "profile", "use", "alpha/demo", "-y")
        assert result.exit_code == 0, result.output
        assert stored(fake_keyring, CURRENT_PROFILE_USERNAME) == "alpha/demo"
        assert json.loads(invoke("env", "--json").stdout)["profile"] == "alpha/demo"

    def test_use_unknown_profile(self):
        assert invoke("auth", "profile", "use", "alpha/nope", "--yes").exit_code == 4

    def test_set_writes(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        assert invoke("auth", "profile", "set", "alpha/demo", "--writes", "allow").exit_code == 3
        assert invoke("auth", "profile", "set", "alpha/demo", "--writes", "allow", "--yes").exit_code == 0
        rows = json.loads(invoke("auth", "profile", "ls", "--json").stdout)["profiles"]
        assert rows == [{**rows[0], "profile": "alpha/demo", "writes": "allow"}]
        assert invoke("auth", "profile", "set", "alpha/demo", "--writes", "maybe", "--yes").exit_code == 2
