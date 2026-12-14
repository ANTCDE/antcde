"""Every failure an AI can hit names its reason and next step in the --json error."""

import json

import pytest
from typer.testing import CliRunner

from antcde import cli
from antcde.api.client import not_found_hint
from antcde.core.errors import WriteRefused
from antcde.core.prompts import confirm
from tests.helpers import run_as


def invoke(*args, **kwargs):
    return CliRunner().invoke(cli.app, [*args, "--json"], **kwargs)


def error_of(result, exit_code=2):
    assert result.exit_code == exit_code, result.output
    return json.loads(result.stdout)


class TestOutsideAnAppDirectory:
    @pytest.mark.parametrize("args", [
        ("app", "build"),
        ("app", "build", "--list"),
        ("app", "build", "some-app"),
        ("app", "serve", "--list"),
        ("app", "serve", "some-app"),
        ("app", "status", "--env", "alpha"),
        ("app", "link", "--env", "alpha"),
        ("app", "deploy", "--list"),
        ("app", "deploy", "some-app"),
    ], ids=" ".join)
    def test_names_the_directory_problem_and_cwd(self, args, isolated):
        error = error_of(invoke(*args))
        assert error["code"] == "no_app_dir"
        assert "cwd" in error["hint"]

    def test_bad_apps_root(self, isolated, monkeypatch, tmp_path):
        monkeypatch.setenv("ANTCDE_APPS_ROOT", str(tmp_path / "nope"))
        error = error_of(invoke("app", "build", "--list"))
        assert error["code"] == "bad_apps_root"


@pytest.fixture
def checkout(isolated, tmp_path):
    app = tmp_path / "ant-os" / "packages" / "ant-apps" / "planner"
    (app / "node_modules").mkdir(parents=True)
    (app / "package.json").write_text("{}", encoding="utf-8")
    return app


class TestInACheckout:
    def test_no_match(self, checkout):
        error = error_of(invoke("app", "build", "zzz"))
        assert error["code"] == "app_not_found"
        assert "antcde app build --list" in error["hint"]

    def test_pnpm_missing(self, checkout):
        error = error_of(invoke("app", "build", "planner"))
        assert error["code"] == "missing_tool"
        assert "pnpm" in error["hint"]

    def test_pnpm_build_fails(self, checkout, monkeypatch):
        import subprocess

        def fail(*args, **kwargs):
            raise subprocess.CalledProcessError(3, args[0])

        monkeypatch.setattr(subprocess, "run", fail)
        error = error_of(invoke("app", "build", "planner"), exit_code=1)
        assert error["code"] == "build_failed"
        assert error["details"]["exitCode"] == 3

    def test_install_fails(self, checkout, monkeypatch):
        import subprocess

        def fail(*args, **kwargs):
            raise subprocess.CalledProcessError(1, args[0])

        monkeypatch.setattr(subprocess, "run", fail)
        error = error_of(invoke("app", "build", "planner", "--install"), exit_code=1)
        assert error["code"] == "install_failed"


class TestEnvPosition:
    def test_env_after_the_subcommand(self, isolated):
        error = error_of(invoke("table", "seed", "--env", "alpha"))
        assert error["code"] == "env_position"
        assert "antcde --env alpha table seed" in error["hint"]
        assert "--profile alpha/default" in error["hint"]

    def test_human_mode_says_the_same(self, isolated):
        result = CliRunner().invoke(cli.app, ["table", "seed", "--env", "alpha"])
        assert result.exit_code == 2
        assert "--env goes before the subcommand" in result.output

    def test_commands_with_their_own_env_option_are_unaffected(self, isolated):
        error = error_of(invoke("app", "status", "--env", "nope"))
        assert error["code"] == "unknown_env"


class TestNotFoundHint:
    def test_license_name_instead_of_id(self):
        hint = not_found_hint("licenses/Acme Development Projects/projects")
        assert "is not a license id" in hint and "antcde license ls" in hint

    def test_header_value(self):
        assert "is not a project id" in not_found_hint("tables", project_id="App tests")

    def test_ids_get_the_generic_hint(self):
        hint = not_found_hint("licenses/3c5e7a91-2b4d-4f6a-8c0e-9d1b3f5a7c20/projects")
        assert hint.startswith("check the ids")

    def test_project_ls_with_a_license_name(self, api):
        result = CliRunner().invoke(cli.app, ["project", "ls", "--license", "Acme Development Projects",
                                              "--json"])
        error = error_of(result, exit_code=1)
        assert error["code"] == "not_found"
        assert "antcde license ls" in error["hint"]


def test_refused_write_prompt_mentions_dry_run():
    with run_as(interactive=False):
        with pytest.raises(WriteRefused) as caught:
            confirm("Seed 20 rows?")
    assert "--dry-run" in caught.value.hint
