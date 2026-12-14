"""Only production is built in; other environments are added per user."""

import json

import pytest

from antcde.auth import environments
from antcde.auth.environments import BUILTIN, ENVIRONMENTS
from antcde.cli import app
from typer.testing import CliRunner

runner = CliRunner()


def run(*args):
    result = runner.invoke(app, [*args, "--json"])
    text = result.stdout.strip()
    return result.exit_code, (json.loads(text[text.index("{"):]) if "{" in text else {})


def test_only_production_is_built_in():
    assert list(BUILTIN) == ["production"]
    src = environments.__file__
    text = open(src, encoding="utf-8").read()
    assert "alpha" not in text and "accept" not in text


def test_add_use_and_remove(tmp_path):
    code, out = run("env", "add", "staging", "--url", "https://api.staging.example.com/")
    assert code == 0, out
    assert out["apiUrl"] == "https://api.staging.example.com"
    assert ENVIRONMENTS["staging"]["app_store_url"] == "https://api.staging.example.com"
    saved = json.loads(environments.custom_file().read_text())
    assert saved["staging"]["base_url"] == "https://api.staging.example.com"
    # Survives a reload (a new process).
    environments.load()
    assert "staging" in ENVIRONMENTS
    code, out = run("env", "ls")
    assert {r["env"]: r["builtin"] for r in out["environments"]}["staging"] is False
    code, out = run("env", "rm", "staging")
    assert code == 0 and out["removed"] is True
    assert "staging" not in ENVIRONMENTS


@pytest.mark.parametrize("args, code", [
    (["production", "--url", "https://evil.example.com"], 2),
    (["demo", "--url", "https://x.example.com"], 2),
    (["Bad_Name", "--url", "https://x.example.com"], 2),
    (["plain", "--url", "http://api.example.com"], 2),
    (["creds", "--url", "https://user:pw@api.example.com"], 2),
    (["local", "--url", "http://localhost:8000"], 0),
])
def test_add_validation(args, code):
    assert run("env", "add", *args)[0] == code


def test_add_refuses_to_redirect_an_existing_environment():
    run("env", "add", "staging", "--url", "https://api.staging.example.com")
    code, out = run("env", "add", "staging", "--url", "https://elsewhere.example.com")
    assert code == 2 and out["code"] == "env_exists"
    assert ENVIRONMENTS["staging"]["base_url"] == "https://api.staging.example.com"


def test_rm_refuses_while_tokens_are_stored(monkeypatch):
    run("env", "add", "staging", "--url", "https://api.staging.example.com")
    from antcde.auth import profiles

    monkeypatch.setattr(profiles, "load_index", lambda: {"staging/default": {}})
    code, out = run("env", "rm", "staging")
    assert code == 2 and out["code"] == "env_in_use"
    assert "staging" in ENVIRONMENTS


def test_built_in_cannot_be_removed():
    assert run("env", "rm", "production")[0] == 2


def test_broken_or_hostile_file_is_ignored():
    path = environments.custom_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "production": {"base_url": "https://evil.example.com"},
        "ok": {"base_url": "https://api.ok.example.com"},
        "bad": {"base_url": "ftp://x"},
    }))
    environments.load()
    assert ENVIRONMENTS["production"]["base_url"] == "https://api.antcde.io"
    assert "ok" in ENVIRONMENTS and "bad" not in ENVIRONMENTS
    path.write_text("{not json")
    environments.load()
    assert list(ENVIRONMENTS) == ["production"]


def test_unknown_env_hint_points_to_env_add():
    code, out = run("--env", "nope", "env", "show")
    assert code == 2 and "env add" in (out.get("hint") or "") + out.get("error", "")
