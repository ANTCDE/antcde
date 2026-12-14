"""No usable OS keyring (e.g. a fresh WSL without a Secret Service): a clear code and a hint per OS."""

import json

import keyring
import keyring.backends.fail
import keyring.errors
import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.auth import profiles
from antcde.core.context import RunContext


def invoke(*args):
    result = CliRunner().invoke(cli.app, [*args, "--json"])
    return result.exit_code, json.loads(result.stdout)


@pytest.fixture
def no_backend(monkeypatch, fake_keyring):
    """keyring as it is without any backend: the fail.Keyring, which raises NoKeyringError."""
    failing = keyring.backends.fail.Keyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: failing)
    for name in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, name, getattr(failing, name))
    monkeypatch.setattr(profiles.sys, "platform", "linux")
    monkeypatch.setattr(profiles, "_is_wsl", lambda: True)
    return failing


class TestNoBackend:
    @pytest.mark.parametrize("args", [("auth", "token", "ls"), ("env", "show"), ("auth", "whoami")])
    def test_commands_say_what_to_do(self, no_backend, args):
        code, error = invoke(*args)
        assert code == 4 and error["code"] == "keyring_unavailable"
        assert error["error"] == "No usable OS keyring for antcde's tokens"
        hint = error["hint"]
        assert "WSL" in hint and "Secret Service" in hint and "gnome-keyring" in hint and "KeePassXC" in hint
        assert "ANTCDE_TOKEN" in hint
        assert "unencrypted" in hint and "conscious" in hint  # keyrings.alt only as a deliberate choice
        assert "choose the environment explicitly" not in hint
        assert error["details"]["backend"].endswith("fail.Keyring")

    def test_token_add_fails_with_the_same_explanation(self, no_backend):
        result = CliRunner().invoke(cli.app, ["auth", "token", "add", "--env", "alpha", "--no-validate", "--json"],
                                    input="tok-SECRET\n")
        error = json.loads(result.stdout)
        assert result.exit_code == 4 and "Secret Service" in error["hint"]
        assert "tok-SECRET" not in result.stdout + result.stderr

    def test_env_token_still_works(self, no_backend, monkeypatch):
        monkeypatch.setenv("ANTCDE_TOKEN", "tok-env")
        assert profiles.resolve(RunContext(env="alpha")).token() == "tok-env"

    def test_auth_keyring_check(self, no_backend):
        code, error = invoke("auth", "keyring")
        assert code == 4 and error["code"] == "keyring_unavailable" and "Secret Service" in error["hint"]


class TestHintPerOs:
    def test_plain_linux(self, monkeypatch):
        monkeypatch.setattr(profiles.sys, "platform", "linux")
        monkeypatch.setattr(profiles, "_is_wsl", lambda: False)
        assert profiles.keyring_hint().startswith("antcde keeps tokens in a Secret Service keyring on Linux.")

    def test_macos(self, monkeypatch):
        monkeypatch.setattr(profiles.sys, "platform", "darwin")
        hint = profiles.keyring_hint()
        assert "Keychain" in hint and "ANTCDE_TOKEN" in hint and "Secret Service" not in hint

    def test_windows(self, monkeypatch):
        monkeypatch.setattr(profiles.sys, "platform", "win32")
        assert "Credential Manager" in profiles.keyring_hint()

    def test_backend_present_but_failing(self, fake_keyring, monkeypatch):
        monkeypatch.setattr(profiles.sys, "platform", "linux")
        fake_keyring.broken = True
        code, error = invoke("auth", "token", "ls")
        assert code == 4 and error["code"] == "keyring_unavailable"
        assert error["error"].startswith("Could not read the keyring (")
        assert "Start the Secret Service" in error["hint"]


class TestAuthKeyring:
    def test_usable_and_encrypted(self, fake_keyring):
        code, status = invoke("auth", "keyring")
        assert code == 0 and status["usable"] and status["encrypted"] and status["hint"] is None

    def test_plaintext_is_usable_with_a_warning(self, fake_keyring, monkeypatch):
        monkeypatch.setattr(profiles, "keyring_backend", lambda: "keyrings.alt.file.PlaintextKeyring")
        code, status = invoke("auth", "keyring")
        assert code == 0 and status["usable"] and not status["encrypted"] and "unencrypted" in status["hint"]

    def test_reads_no_entries(self, fake_keyring, monkeypatch):
        def no_reads(*args):
            raise AssertionError("auth keyring must not read entries")

        monkeypatch.setattr(keyring, "get_password", no_reads)
        assert invoke("auth", "keyring")[0] == 0
