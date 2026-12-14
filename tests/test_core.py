"""Tests for the core runtime: error contract, exit codes, global options, output routing, prompts."""

import json

import pytest
import typer
from typer.testing import CliRunner

from antcde.core import prompts
from antcde.core.context import RunContext, current
from antcde.core.errors import (
    ApiError,
    AuthError,
    ChoiceRequired,
    AntcdeError,
    ConfigError,
    WriteRefused,
)
from antcde.entry import AntcdeGroup, wants_json
from antcde.exceptions import AuthenticationError, FileNotFoundError as LegacyFileNotFound
from tests.helpers import run_as


# --- A small app on the real entry machinery ---

app = typer.Typer(cls=AntcdeGroup)
seen = {}


@app.callback()
def root():
    """Test app."""


@app.command()
def ok(name: str = typer.Option("x", "--name")):
    ctx = current()
    seen["ctx"] = ctx
    typer.echo("human text")
    from antcde.core.output import emit

    emit({"name": name}, human=lambda: typer.echo(f"name={name}"))


@app.command()
def silent():
    typer.echo("only for humans")


@app.command()
def fail(kind: str):
    if kind == "api":
        raise ApiError("boom", status=422, request_id="req-1", api_code="X", details={"errors": {"f": ["bad"]}})
    if kind == "auth":
        raise AuthError("no token", hint="antcde auth token add")
    if kind == "write":
        raise WriteRefused("not without --yes")
    if kind == "legacy-auth":
        raise AuthenticationError("legacy")
    if kind == "legacy-missing":
        raise LegacyFileNotFound("dev-settings missing", "dev/dev-settings.json")
    if kind == "exit":
        raise typer.Exit(code=1)
    if kind == "stray":
        raise typer.Exit(code=17)
    if kind == "interrupt":
        raise KeyboardInterrupt
    raise RuntimeError("kaboom")


@app.command()
def ask():
    value = prompts.choose("Pick", [("a", "Alpha"), ("b", "Beta")], flag="--pick")
    typer.echo(value)


sub = typer.Typer()
app.add_typer(sub, name="grp")


@sub.command("leaf")
def leaf():
    seen["ctx"] = current()


def invoke(*args, **kwargs):
    return CliRunner().invoke(app, list(args), **kwargs)


# --- Error objects ---

class TestErrors:
    def test_to_dict_is_flat_and_omits_unset_fields(self):
        assert ConfigError("x").to_dict() == {"error": "x", "code": "config", "exitCode": 2}
        full = ApiError("y", status=404, request_id="r", api_code="A", hint="h", details={"d": 1}).to_dict()
        assert full == {"error": "y", "code": "api_error", "exitCode": 1, "status": 404,
                        "requestId": "r", "apiCode": "A", "hint": "h", "details": {"d": 1}}

    def test_legacy_names_map_to_exit_codes(self):
        assert AuthenticationError().exit_code == 4
        assert LegacyFileNotFound("m", "p").exit_code == 2
        from antcde.exceptions import APIError, ConfigError as LegacyConfig, ValidationError
        assert APIError("m", status_code=500).status == 500
        assert APIError("m").exit_code == 1
        assert LegacyConfig("m", "path").exit_code == 2
        assert ValidationError("m").exit_code == 2
        assert isinstance(AuthenticationError(), AuthError)


# --- Exit codes and the JSON contract ---

class TestEntry:
    @pytest.mark.parametrize("kind, code, error_code", [
        ("api", 1, "api_error"),
        ("auth", 4, "auth"),
        ("write", 3, "write_refused"),
        ("legacy-auth", 4, "auth"),
        ("legacy-missing", 2, "file_not_found"),
        ("exit", 1, "error"),
        ("stray", 1, "error"),
        ("interrupt", 130, "interrupted"),
        ("other", 1, "unexpected"),
    ])
    def test_exit_codes_and_json_error(self, kind, code, error_code):
        result = invoke("fail", kind, "--json")
        assert result.exit_code == code
        doc = json.loads(result.stdout)
        assert doc["code"] == error_code and doc["exitCode"] == code and doc["error"]

    def test_api_error_carries_status_request_id_and_details(self):
        doc = json.loads(invoke("--json", "fail", "api").stdout)
        assert doc["status"] == 422 and doc["requestId"] == "req-1" and doc["apiCode"] == "X"
        assert doc["details"] == {"errors": {"f": ["bad"]}}

    def test_human_error_goes_to_stderr_with_request_id_and_hint(self):
        result = invoke("fail", "api")
        assert result.exit_code == 1
        assert result.stdout == ""
        assert "Error: boom" in result.stderr and "requestId: req-1" in result.stderr
        assert "f: bad" in result.stderr
        assert "hint: antcde auth token add" in invoke("fail", "auth").stderr

    def test_usage_error_is_2_with_json(self):
        result = invoke("ok", "--bogus", "--json")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["code"] == "usage"

    def test_usage_error_human(self):
        result = invoke("fail")
        assert result.exit_code == 2
        assert "Missing argument" in result.stderr

    def test_json_stdout_is_exactly_the_document(self):
        result = invoke("ok", "--name", "n", "--json")
        assert result.exit_code == 0
        assert json.loads(result.stdout) == {"name": "n"}
        assert "human text" in result.stderr

    def test_human_mode_renders_human_form(self):
        result = invoke("ok", "--name", "n")
        assert result.stdout.splitlines() == ["human text", "name=n"]

    def test_success_without_data_emits_ok(self):
        result = invoke("silent", "--json")
        assert result.exit_code == 0
        assert json.loads(result.stdout) == {"ok": True}
        assert "only for humans" in result.stderr

    def test_wants_json_stops_at_separator(self):
        assert wants_json(["a", "--json"])
        assert not wants_json(["a", "--", "--json"])
        assert not wants_json(["a"])


# --- Global options ---

class TestGlobals:
    @pytest.mark.parametrize("args", [
        ("--yes", "--dry-run", "--as", "demo", "ok"),
        ("ok", "--yes", "--dry-run", "--as", "demo"),
        ("ok", "-y", "--dry-run", "--profile", "demo"),
    ])
    def test_before_or_after_the_subcommand(self, args):
        result = invoke(*args)
        assert result.exit_code == 0, result.output
        ctx = seen["ctx"]
        assert ctx.yes and ctx.dry_run and ctx.profile == "demo"
        assert ctx.command == "ok" and not ctx.json

    def test_nested_group_and_json_flag(self):
        result = invoke("grp", "--json", "leaf")
        assert result.exit_code == 0
        assert seen["ctx"].json and seen["ctx"].command == "grp leaf"

    def test_force_is_a_hidden_alias_of_yes(self):
        assert invoke("ok", "--force").exit_code == 0
        assert seen["ctx"].yes
        assert "--force" not in invoke("ok", "--help").stdout

    def test_conflicting_profiles_are_a_usage_error(self):
        result = invoke("--as", "a", "ok", "--profile", "alpha/b")
        assert result.exit_code == 2
        assert "conflicting profiles" in result.output

    def test_same_profile_twice_is_fine(self):
        assert invoke("--as", "a", "ok", "--as", "a").exit_code == 0

    def test_context_does_not_leak_between_invocations(self):
        invoke("ok", "--yes")
        invoke("ok")
        assert not seen["ctx"].yes
        assert current() == RunContext(interactive=current().interactive)

    def test_real_cli_rejects_commands_that_redeclare_globals(self):
        from antcde.core.globals import install

        clash = typer.Typer()

        @clash.command()
        def c(as_json: bool = typer.Option(False, "--json")):
            pass

        @clash.command()
        def d():
            pass

        with pytest.raises(RuntimeError, match="global option"):
            install(typer.main.get_command(clash))


# --- Prompts ---

class TestPrompts:
    def test_choose_non_interactive_lists_choices(self):
        result = invoke("ask", "--json")
        assert result.exit_code == 2
        doc = json.loads(result.stdout)
        assert doc["code"] == "choice_required" and doc["hint"] == "pass --pick"
        assert doc["details"]["choices"] == [{"value": "a", "label": "Alpha"}, {"value": "b", "label": "Beta"}]

    def test_choose_serialises_objects_as_ids(self):
        class Lic:
            id = "lic-1"

        with run_as(interactive=False):
            with pytest.raises(ChoiceRequired) as exc:
                prompts.choose("Pick", [(Lic(), "L")], flag="--license")
        assert exc.value.details["choices"] == [{"value": "lic-1", "label": "L"}]

    def test_choose_interactive(self, monkeypatch):
        monkeypatch.setattr(typer, "prompt", lambda *a, **k: 2)
        with run_as(interactive=True):
            assert prompts.choose("Pick", [("a", "A"), ("b", "B")], flag="--x") == "b"

    def test_confirm_with_yes_never_asks(self, monkeypatch):
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: pytest.fail("asked"))
        with run_as(yes=True, interactive=True):
            assert prompts.confirm("Go?")

    def test_confirm_non_interactive_write_is_refused(self):
        with run_as(interactive=False):
            with pytest.raises(WriteRefused) as exc:
                prompts.confirm("Proceed?")
        assert exc.value.exit_code == 3 and "--yes" in exc.value.hint
        with run_as(interactive=False):
            with pytest.raises(ConfigError) as exc:
                prompts.confirm("Overwrite?", write=False)
        assert exc.value.exit_code == 2

    def test_text_non_interactive_needs_flag(self):
        with run_as(interactive=False):
            with pytest.raises(ConfigError) as exc:
                prompts.text("App title", flag="--title")
            assert prompts.text("Port", flag="--port", default="80") == "80"
        assert exc.value.hint == "pass --title"

    def test_secret_reads_stdin_without_tty(self, monkeypatch):
        import io
        import sys

        monkeypatch.setattr(sys, "stdin", io.StringIO("tok-abc\n"))
        with run_as(interactive=False):
            assert prompts.secret("Token") == "tok-abc"

    def test_no_prompt_in_json_mode_even_on_a_tty(self, monkeypatch):
        from antcde.core import context

        monkeypatch.setattr(context, "_stdin_is_tty", lambda: True)
        assert context.can_prompt(False)
        assert not context.can_prompt(True)
        monkeypatch.setenv("ANTCDE_NONINTERACTIVE", "1")
        assert not context.can_prompt(False)


def test_antcde_error_is_the_base_of_all():
    for cls in (ConfigError, WriteRefused, AuthError, ApiError, ChoiceRequired):
        assert issubclass(cls, AntcdeError)


class TestRedact:
    def test_masks_bearer_and_jwts(self):
        from antcde.core.redact import redact

        jwt = "eyJhbGciOiJSUzI1NiJ9.eyJleHAiOjF9.c2lnbmF0dXJl"
        assert redact(f"Authorization: Bearer {jwt}") == "Authorization: Bearer ***"
        assert redact(f"token={jwt} end") == "token=*** end"
        assert redact("{'Authorization': 'Bearer abc123'}") == "{'Authorization': 'Bearer ***'}"
        assert redact("nothing here") == "nothing here"

    def test_log_records_are_masked(self, caplog):
        import logging

        from antcde.core.redact import RedactFilter

        logger = logging.getLogger("antcde.test.redact")
        handler = caplog.handler
        handler.addFilter(RedactFilter())
        try:
            logger.warning("sent %s", "Bearer eyJhbGciOiJ9.eyJleHAiOjF9.sig")
        finally:
            handler.removeFilter(handler.filters[-1])
        assert "eyJ" not in caplog.text and "Bearer ***" in caplog.text
