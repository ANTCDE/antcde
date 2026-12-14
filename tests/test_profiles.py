"""Tests for profiles: keyring layout, resolution precedence, ANTCDE_TOKEN."""

import base64
import json

import pytest

from antcde.auth import jwt, profiles
from antcde.auth.profiles import (
    CURRENT_PROFILE_USERNAME,
    INDEX_USERNAME,
    SERVICE_NAME,
    Profile,
)
from antcde.core.context import RunContext
from antcde.core.errors import AuthError, ConfigError


def make_jwt(exp=4102444800, jti="tok-id-1"):
    def b64(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'RS256'})}.{b64({'exp': exp, 'jti': jti})}.c2ln"


def put(fake, username, value):
    fake.store[(SERVICE_NAME, username)] = value


def get(fake, username):
    return fake.store.get((SERVICE_NAME, username))


def index(fake):
    return json.loads(get(fake, INDEX_USERNAME))["profiles"]


class TestNames:
    def test_one_entry_per_profile(self):
        assert SERVICE_NAME == "antcde"
        assert profiles.token_username("alpha", "default") == "token:alpha/default"
        assert profiles.token_username("alpha", "demo-planner") == "token:alpha/demo-planner"

    @pytest.mark.parametrize("value, expected", [
        ("demo", (None, "demo")),
        ("alpha/demo-1", ("alpha", "demo-1")),
    ])
    def test_parse(self, value, expected):
        assert profiles.parse_profile(value) == expected

    @pytest.mark.parametrize("value", ["Demo", "-x", "a" * 33, "a_b", "", "alpha/"])
    def test_invalid_labels(self, value):
        with pytest.raises(ConfigError):
            profiles.parse_profile(value)

    def test_unknown_env_in_profile(self):
        with pytest.raises(ConfigError, match="Unknown environment"):
            profiles.parse_profile("staging/x")


class TestIndex:
    def test_empty_keyring(self, fake_keyring, capsys):
        assert profiles.load_index() == {}
        assert capsys.readouterr().err == ""

    def test_env_token_needs_no_keyring(self, fake_keyring, monkeypatch):
        fake_keyring.broken = True
        monkeypatch.setenv("ANTCDE_TOKEN", "tok-env")
        profile = profiles.resolve(RunContext(env="alpha"))
        assert profile.from_env_token and profile.token() == "tok-env"

    def test_read_only_keyring_still_resolves(self, fake_keyring, monkeypatch):
        fake_keyring.add_profile("alpha", active=True)
        del fake_keyring.store[(SERVICE_NAME, INDEX_USERNAME)]

        def refuse(*args):
            raise RuntimeError("read only")

        import keyring
        monkeypatch.setattr(keyring, "set_password", refuse)
        assert profiles.resolve(RunContext()).name == "alpha/default"

    def test_index_holds_no_tokens(self, fake_keyring):
        profiles.store_token("alpha", "demo", "tok-SECRET", user="Demo User")
        raw = get(fake_keyring, INDEX_USERNAME)
        assert "tok-SECRET" not in raw
        assert index(fake_keyring)["alpha/demo"]["user"] == "Demo User"

    def test_profiles_come_from_the_index(self, fake_keyring):
        profiles.load_index()
        put(fake_keyring, "token:accept/default", "stray")  # a token without an index entry is not a profile
        fake_keyring.add_profile("alpha")
        assert [p.name for p in profiles.list_profiles()] == ["alpha/default"]


class TestResolution:
    def test_label_precedence(self, fake_keyring, monkeypatch, tmp_path):
        put(fake_keyring, CURRENT_PROFILE_USERNAME, "alpha/default")
        run = RunContext()
        assert profiles.resolve(run).name == "alpha/default"

        put(fake_keyring, CURRENT_PROFILE_USERNAME, "alpha/stored")
        assert profiles.resolve(run).name == "alpha/stored"

        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps({"profile": "fromfile"}))
        assert profiles.resolve(run).name == "alpha/fromfile"

        monkeypatch.setenv("ANTCDE_PROFILE", "envvar")
        assert profiles.resolve(run).name == "alpha/envvar"

        assert profiles.resolve(RunContext(profile="flag")).name == "alpha/flag"

    def test_stored_label_only_for_its_env(self, fake_keyring):
        put(fake_keyring, CURRENT_PROFILE_USERNAME, "production/demo")
        assert profiles.resolve(RunContext()).name == "production/demo"
        assert profiles.resolve(RunContext(env="alpha")).name == "alpha/default"

    def test_profile_var_label_only_for_its_env(self, fake_keyring, monkeypatch):
        monkeypatch.setenv("ANTCDE_PROFILE", "production/demo")
        assert profiles.resolve(RunContext()).name == "production/demo"
        assert profiles.resolve(RunContext(env="alpha")).name == "alpha/default"

    def test_explicit_profile_for_another_env_does_not_apply(self):
        assert profiles.resolve(RunContext(profile="alpha/demo"), env="accept").name == "accept/default"

    def test_dev_settings_profile_must_be_a_label(self, fake_keyring, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev" / "dev-settings.json").write_text(json.dumps({"profile": "alpha/x"}))
        with pytest.raises(ConfigError, match="must be a label"):
            profiles.resolve(RunContext(env="alpha"))

    def test_writes_policy_from_index(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t", writes="allow")
        assert profiles.resolve(RunContext(profile="alpha/demo")).writes_allowed
        assert not profiles.resolve(RunContext(profile="alpha/default")).writes_allowed

    def test_missing_token_is_an_auth_error_with_hint(self):
        with pytest.raises(AuthError) as exc:
            Profile(env="alpha", label="demo").token()
        assert exc.value.exit_code == 4 and exc.value.code == "auth_missing"
        assert exc.value.hint == "antcde auth token add --env alpha --as demo"


class TestEnvToken:
    def test_replaces_the_keyring_and_is_always_guarded(self, fake_keyring, monkeypatch):
        profiles.store_token("alpha", "default", "tok-keyring", writes="allow")
        monkeypatch.setenv("ANTCDE_TOKEN", "tok-env")
        profile = profiles.resolve(RunContext(env="alpha"))
        assert profile.name == "alpha/$ANTCDE_TOKEN"
        assert profile.token() == "tok-env"
        assert not profile.writes_allowed

    def test_needs_an_explicit_env(self, fake_keyring, monkeypatch):
        put(fake_keyring, CURRENT_PROFILE_USERNAME, "production/default")
        monkeypatch.setenv("ANTCDE_TOKEN", "tok-env")
        with pytest.raises(ConfigError, match="No environment selected"):
            profiles.resolve(RunContext())
        monkeypatch.setenv("ANTCDE_ENV", "alpha")
        assert profiles.resolve(RunContext()).env == "alpha"


class TestActive:
    def test_one_current_profile(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        profiles.set_active("alpha", "demo")
        assert get(fake_keyring, CURRENT_PROFILE_USERNAME) == "alpha/demo"
        profiles.set_active("alpha")
        assert get(fake_keyring, CURRENT_PROFILE_USERNAME) == "alpha/default"

    def test_switching_env_keeps_a_label_only_within_its_env(self, fake_keyring):
        profiles.set_active("alpha", "demo")
        profiles.set_active_env("alpha")
        assert get(fake_keyring, CURRENT_PROFILE_USERNAME) == "alpha/demo"
        profiles.set_active_env("production")
        assert get(fake_keyring, CURRENT_PROFILE_USERNAME) == "production/default"

    def test_remove_falls_back_to_the_default_label(self, fake_keyring):
        profiles.store_token("alpha", "demo", "t")
        profiles.set_active("alpha", "demo")
        profiles.remove_token("alpha", "demo")
        assert get(fake_keyring, CURRENT_PROFILE_USERNAME) == "alpha/default"
        assert "alpha/demo" not in index(fake_keyring)
        assert get(fake_keyring, "token:alpha/demo") is None


class TestJwt:
    def test_expiry_and_id(self):
        token = make_jwt(exp=4102444800, jti="abc")
        assert jwt.expiry(token).year == 2100
        assert jwt.token_id(token) == "abc"

    @pytest.mark.parametrize("token", ["", "opaque-token", "a.b.c", "a.!!!.c"])
    def test_not_a_jwt(self, token):
        assert jwt.expiry(token) is None and jwt.token_id(token) is None


def test_plaintext_warning(monkeypatch):
    monkeypatch.setattr(profiles, "keyring_backend", lambda: "keyrings.alt.file.PlaintextKeyring")
    assert "unencrypted" in profiles.plaintext_warning()
    monkeypatch.setattr(profiles, "keyring_backend", lambda: "keyring.backends.SecretService.Keyring")
    assert profiles.plaintext_warning() is None
