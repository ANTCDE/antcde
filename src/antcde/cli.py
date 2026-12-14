import typer
from pathlib import Path
from typing import Optional

from antcde.commands.syncapptables import app_tables
from antcde.commands.app_tables_get import app_tables_get
from antcde.commands.seed import app_seed
from antcde.commands.seed_custom import app_seed_custom
from antcde.auth.environments import ENVIRONMENTS, retired_note
from antcde.commands.auth import store_token, validate_token
from antcde.commands.auth_cmd import (
    keyring_check,
    profile_ls,
    profile_set,
    profile_use,
    token_add,
    token_ls,
    token_rm,
    token_validate,
)
from antcde.commands.env import env_add, env_default, env_ls, env_rm, env_show, env_use, token_switch_alias
from antcde.commands.api_cmd import api
from antcde.commands.context_cmd import license_ls, project_ls, project_show, whoami
from antcde.commands.help_cmd import help_command
from antcde.commands.mcp_cmd import desktop_config, mcp_serve
from antcde.commands.init import init
from antcde.commands.create import create_app
from antcde.commands.connect import app_connect
from antcde.commands.serve import serve
from antcde.commands.deploy import deploy
from antcde.commands.build import build
from antcde.commands.status import status
from antcde.commands.link import link
from antcde.logging_config import configure_logging
from antcde.core import globals as cli_globals
from antcde.core.clicompat import get_current_context
from antcde.core.meta import antcde_command
from antcde.core.output import emit
from antcde.entry import AntcdeGroup
from antcde.version import __version__

app = typer.Typer(cls=AntcdeGroup)

@app.callback()
def callback(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose output"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress non-error output"),
    log_file: Optional[Path] = typer.Option(None, "--log-file", help="Path to log file for persistent logging"),
    env: Optional[str] = typer.Option(None, "--env", help="Environment for this invocation only (overrides ANTCDE_PROFILE/ANTCDE_ENV and the stored one)"),
):
    """
    antcde — command line for the ANT platform
    """
    # Configure logging based on flags
    configure_logging(verbose=verbose, quiet=quiet, log_file=log_file)

    if env is not None and env not in ENVIRONMENTS:
        raise typer.BadParameter(
            f"unknown environment '{env}'{retired_note(env)}. Available: {', '.join(ENVIRONMENTS)}; "
            "add one with 'antcde env add NAME --url URL'",
            param_hint="'--env'",
        )
    cli_globals.set_global(get_current_context(), "env", env)


@app.command()
@antcde_command(examples=["antcde version --json"])
def version():
    """Show version and exit."""
    emit({"version": __version__}, human=lambda: typer.echo(f"antcde {__version__}"))

# Sub-app for app commands
app_app = typer.Typer(help="Manage ANT applications")
app.add_typer(app_app, name="app")

# Deprecated: `antcde app sync ...` (one release); see `antcde table` and `antcde app connect`
sync_app = typer.Typer(help="Deprecated: use 'antcde table' and 'antcde app connect'")
app_app.add_typer(sync_app, name="sync", hidden=True)

sync_app.command("tables", deprecated=True, hidden=True)(app_tables)
sync_app.command("pull", deprecated=True, hidden=True)(app_tables_get)
sync_app.command("seed", deprecated=True, hidden=True)(app_seed)
sync_app.command("seed-custom", deprecated=True, hidden=True)(app_seed_custom)
sync_app.command("reconnect", deprecated=True, hidden=True)(app_connect)

app_app.command("deploy")(deploy)
app_app.command("build")(build)
app_app.command("status")(status)
app_app.command("link")(link)
app_app.command("connect")(app_connect)
app_app.command("create")(create_app)
app_app.command("serve")(serve)

# Sub-app for app tables: schema sync/pull (phase 2: schema apply/export) and seeding
table_app = typer.Typer(help="Tables of the app: sync the schema, pull it, seed test data")
app.add_typer(table_app, name="table")

table_app.command("sync")(app_tables)
table_app.command("pull")(app_tables_get)
table_app.command("seed")(app_seed)
table_app.command("seed-custom")(app_seed_custom)

# Sub-app for environment commands; bare `antcde env` shows the active one
env_app = typer.Typer(
    help="Show and switch the active ANT environment",
    invoke_without_command=True,
    callback=env_default,
)
app.add_typer(env_app, name="env")

env_app.command("show")(env_show)
env_app.command("ls")(env_ls)
env_app.command("use")(env_use)
env_app.command("add")(env_add)
env_app.command("rm")(env_rm)
env_app.command("list", deprecated=True, hidden=True)(env_ls)

# Sub-app for credentials: tokens and profiles (env/label)
auth_app = typer.Typer(help="API tokens and profiles (env/label)")
app.add_typer(auth_app, name="auth")

auth_app.command("whoami")(whoami)
auth_app.command("keyring")(keyring_check)

auth_token_app = typer.Typer(help="Store, list, remove and validate API tokens")
auth_app.add_typer(auth_token_app, name="token")
auth_token_app.command("add")(token_add)
auth_token_app.command("ls")(token_ls)
auth_token_app.command("rm")(token_rm)
auth_token_app.command("validate")(token_validate)

auth_profile_app = typer.Typer(help="List, activate and configure profiles")
auth_app.add_typer(auth_profile_app, name="profile")
auth_profile_app.command("ls")(profile_ls)
auth_profile_app.command("use")(profile_use)
auth_profile_app.command("set")(profile_set)

# Deprecated: `antcde token ...` (one release)
token_app = typer.Typer(help="Deprecated: use 'antcde auth token'")
app.add_typer(token_app, name="token", hidden=True)

token_app.command("store", deprecated=True, hidden=True)(store_token)
token_app.command("validate", deprecated=True, hidden=True)(validate_token)
token_app.command("switch", deprecated=True, hidden=True)(token_switch_alias)

# Context: licenses and projects of the active profile
license_app = typer.Typer(help="Licenses of the active profile")
app.add_typer(license_app, name="license")
license_app.command("ls")(license_ls)

project_app = typer.Typer(help="Projects of the active profile")
app.add_typer(project_app, name="project")
project_app.command("ls")(project_ls)
project_app.command("show")(project_show)

# Generic authenticated API access
app.command("api")(api)

# For AI: the command catalog and an MCP server
app.command("help")(help_command)
mcp_app = typer.Typer(help="antcde as an MCP server for AI clients")
app.add_typer(mcp_app, name="mcp")
mcp_app.command("serve")(mcp_serve)
mcp_app.command("desktop-config")(desktop_config)

app.command("init")(init)

if __name__ == "__main__":
    app()
